"""Mutation testing (P1): prove the feature tests reject *wrong* implementations.

Contract: docs/architecture.md §7, docs/IMPLEMENTATION.md §4.4, TASK_INTERFACE.md §3.

1. **Generate** up to ``MAX_CANDIDATES`` mutants by editing ONLY AST nodes on lines that
   ``solution/solution.patch`` *added*, with the six frozen operators (``MutantSpec.operator``).
   Base sources come from the click mirror (``git show <base_commit>:<path>``); the patched
   sources come from ``git apply`` in a temporary directory. Mutated text is checked with
   ``ast.parse`` only — candidate or mutant code is never imported or executed on the host.
   Each mutant is a complete ``git apply``-able diff against ``base_commit`` (LF).
2. **Stage A — sandbox screening** (``--network none`` container, same ``tests/test.sh`` as
   Harbor, fast mode): broken mutants (syntax/import/collection failure, verifier error) are
   discarded; killed mutants are ranked meaningful-first (regressions still green).
3. **Stage B — Harbor confirmation** of up to ``max_mutants`` mutants (``m01``…): the package
   is copied to ``.cache/mutants/<task_id>/<mutant_id>/<task_id>/`` with the mutant patch as
   ``solution/solution.patch`` and run with ``harbor_runner.run_single_harbor(mode="mutant")``.
   The original package is never modified.
4. **Evidence**: ``artifacts/validation_evidence/<task_id>/mutants.json``.

A mutant is *killed* only if ``ValidationOutcome.accepted`` (``status == "ok"`` and
``reward < 1.0``, ``harbor_runner.is_accepted``): crashed runs never count as kills.
"""

from __future__ import annotations

import ast
import difflib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import tomllib
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from task_factory import harbor_runner, sandbox_precheck
from task_factory.config import get_settings
from task_factory.errors import ConfigError, SandboxError
from task_factory.harbor_writer import render_verifier_files, validate_package, write_text_lf
from task_factory.schemas import MutantSpec, ValidationOutcome, VerifierSummary

logger = logging.getLogger("task_factory.mutation_tester")

OPERATORS: tuple[str, ...] = (
    "negate_condition",
    "drop_raise",
    "early_return",
    "off_by_one",
    "swap_comparison",
    "drop_call",
)
MAX_CANDIDATES = 6
GIT_TIMEOUT_SEC = 60
MUTANTS_DIRNAME = "mutants"
_SWAP: dict[type[ast.cmpop], str] = {
    ast.Eq: "!=",
    ast.NotEq: "==",
    ast.Lt: "<=",
    ast.LtE: "<",
    ast.Gt: ">=",
    ast.GtE: ">",
    ast.In: "not in",
    ast.NotIn: "in",
    ast.Is: "is not",
    ast.IsNot: "is",
}
_ATOMIC = (ast.Name, ast.Attribute, ast.Constant, ast.Call, ast.Subscript, ast.List, ast.Tuple,
           ast.Dict, ast.Set, ast.JoinedStr)

BaseReader = Callable[[str], str | None]
Verdict = Literal["killed", "survived", "broken"]


@dataclass(frozen=True)
class ScreenResult:
    """Stage A verdict for one candidate mutant."""

    verdict: Verdict
    meaningful: bool = False  # killed while every regression test still passed
    reward: float | None = None
    detail: str = ""


Screener = Callable[[MutantSpec], ScreenResult]
HarborFn = Callable[..., ValidationOutcome]


# --------------------------------------------------------------------------------------
# Patch helpers (text only)
# --------------------------------------------------------------------------------------


def patch_files(patch: str) -> list[str]:
    """Paths touched by a git diff, in order (``b/`` side of ``diff --git`` headers)."""
    files: list[str] = []
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4 and parts[3].startswith("b/") and parts[3][2:] not in files:
                files.append(parts[3][2:])
    return files


def added_lines(patch: str) -> dict[str, set[int]]:
    """New-file line numbers of ``+`` lines per path."""
    result: dict[str, set[int]] = {}
    current: str | None = None
    new_line = 0
    in_hunk = False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            current, in_hunk = None, False
            continue
        if not in_hunk and line.startswith("+++ "):
            target = line[4:].strip()
            current = target[2:] if target.startswith("b/") else None
            continue
        if line.startswith("@@"):
            header = line.split("@@")[1].split()
            plus = next((h for h in header if h.startswith("+")), "+0")
            new_line = int(plus[1:].split(",")[0])
            in_hunk = True
            continue
        if not in_hunk or current is None:
            continue
        if line.startswith("+"):
            result.setdefault(current, set()).add(new_line)
            new_line += 1
        elif line.startswith(("-", "\\")):
            continue
        else:
            new_line += 1
    return result


def changed_lines(old: str | None, new: str) -> set[int]:
    """1-based line numbers of ``new`` that are inserted or replaced relative to ``old``."""
    matcher = difflib.SequenceMatcher(None, (old or "").splitlines(), new.splitlines(),
                                      autojunk=False)
    lines: set[int] = set()
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if tag in ("insert", "replace"):
            lines.update(range(j1 + 1, j2 + 1))
    return lines


def unified_diff(path: str, old: str | None, new: str) -> str:
    """Git-style unified diff ``a/path`` -> ``b/path`` (``old=None`` for a new file)."""
    if old == new:
        return ""
    old_lines = (old or "").splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    body = []
    for line in difflib.unified_diff(old_lines, new_lines,
                                     fromfile=f"a/{path}" if old is not None else "/dev/null",
                                     tofile=f"b/{path}", n=3):
        if line.endswith("\n"):
            body.append(line)
        else:  # last line without a trailing newline
            body.append(line + "\n\\ No newline at end of file\n")
    header = f"diff --git a/{path} b/{path}\n"
    if old is None:
        header += "new file mode 100644\n"
    return header + "".join(body)


# A global ``core.autocrlf=true`` (Windows) would make ``git apply`` write CRLF files even
# outside a repository, turning every mutant into a whole-file rewrite (architecture §13).
_GIT_LF = ("-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "core.safecrlf=false")


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["git", *_GIT_LF, *args], cwd=str(cwd), capture_output=True,
                              text=True,
                              timeout=GIT_TIMEOUT_SEC, shell=False, check=False,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxError(f"git {args[0]} failed to run: {exc}") from None


def apply_patch(base_files: dict[str, str | None], patch: str) -> dict[str, str] | None:
    """Apply ``patch`` to ``base_files`` with ``git apply`` in a temp dir; ``None`` if it fails.

    Returns the full new content of every file the patch touches (text only, never run).
    """
    with tempfile.TemporaryDirectory(prefix="tf-mutant-apply-") as tmp:
        root = Path(tmp)
        for rel, content in base_files.items():
            if content is not None:
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content.encode("utf-8"))
        (root / ".mutant.patch").write_bytes(patch.encode("utf-8"))
        proc = _run_git(["apply", "--whitespace=nowarn", ".mutant.patch"], root)
        if proc.returncode != 0:
            logger.debug("git apply failed: %s", proc.stderr.strip()[:300])
            return None
        result = {}
        for rel in patch_files(patch):
            path = root / rel
            if path.is_file():
                result[rel] = path.read_bytes().decode("utf-8")
        return result


# --------------------------------------------------------------------------------------
# Mutant generation (AST positions on the patched source; never executed)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Site:
    operator: str
    line: int
    start: int  # byte offsets into the UTF-8 source
    end: int
    replacement: str
    description: str


@dataclass
class _Source:
    text: str
    data: bytes = field(init=False)
    starts: list[int] = field(init=False)

    def __post_init__(self) -> None:
        self.data = self.text.encode("utf-8")
        self.starts = [0]
        for i, byte in enumerate(self.data):
            if byte == 0x0A:
                self.starts.append(i + 1)

    def offset(self, lineno: int, col: int) -> int:
        return self.starts[lineno - 1] + col

    def span(self, node: ast.AST) -> tuple[int, int]:
        return (self.offset(node.lineno, node.col_offset),  # type: ignore[attr-defined]
                self.offset(node.end_lineno, node.end_col_offset))  # type: ignore[attr-defined]

    def segment(self, node: ast.AST) -> str:
        start, end = self.span(node)
        return self.data[start:end].decode("utf-8")

    def replace(self, start: int, end: int, text: str) -> str:
        return (self.data[:start] + text.encode("utf-8") + self.data[end:]).decode("utf-8")


def _within(node: ast.AST, added: set[int]) -> bool:
    first = getattr(node, "lineno", None)
    last = getattr(node, "end_lineno", None) or first
    return first is not None and all(n in added for n in range(first, last + 1))


def _short(text: str, limit: int = 60) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _paren(src: _Source, node: ast.AST) -> str:
    text = src.segment(node)
    return text if isinstance(node, _ATOMIC) else f"({text})"


def _is_docstring(node: ast.Expr, parents: dict[int, ast.AST]) -> bool:
    if not (isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
        return False
    parent = parents.get(id(node))
    body = getattr(parent, "body", None)
    return isinstance(body, list) and bool(body) and body[0] is node


def find_sites(source: str, added: set[int]) -> dict[str, list[_Site]]:
    """Mutation sites per operator on fully-added nodes, in source order."""
    tree = ast.parse(source)
    src = _Source(source)
    parents: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    sites: dict[str, list[_Site]] = {op: [] for op in OPERATORS}

    def add(op: str, node: ast.AST, replacement: str, description: str) -> None:
        start, end = src.span(node)
        sites[op].append(_Site(op, node.lineno, start, end, replacement, description))  # type: ignore[attr-defined]

    nodes = sorted((n for n in ast.walk(tree) if hasattr(n, "lineno")),
                   key=lambda n: (n.lineno, n.col_offset))  # type: ignore[attr-defined]
    for node in nodes:
        if isinstance(node, (ast.If, ast.While, ast.IfExp)) and _within(node.test, added):
            test = node.test
            if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
                add("negate_condition", test, src.segment(test.operand),
                    f"drop `not` from condition `{_short(src.segment(test))}`")
            else:
                add("negate_condition", test, f"not ({src.segment(test)})",
                    f"negate condition `{_short(src.segment(test))}`")
        elif isinstance(node, ast.Raise) and _within(node, added):
            add("drop_raise", node, "pass", f"replace `{_short(src.segment(node))}` with `pass`")
        elif (isinstance(node, ast.Return) and node.value is not None and _within(node, added)
              and not (isinstance(node.value, ast.Constant) and node.value.value is None)):
            add("early_return", node.value, "None",
                f"return None instead of `{_short(src.segment(node.value))}`")
        elif (isinstance(node, ast.Constant) and type(node.value) is int
              and _within(node, added)):
            add("off_by_one", node, str(node.value + 1),
                f"change constant {node.value} to {node.value + 1}")
        elif (isinstance(node, ast.Compare) and len(node.ops) == 1
              and type(node.ops[0]) in _SWAP and _within(node, added)):
            new_op = _SWAP[type(node.ops[0])]
            replacement = f"{_paren(src, node.left)} {new_op} {_paren(src, node.comparators[0])}"
            add("swap_comparison", node, replacement,
                f"`{_short(src.segment(node))}` -> `{_short(replacement)}`")
        elif (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
              and _within(node, added) and not _is_docstring(node, parents)):
            add("drop_call", node, "pass", f"remove call `{_short(src.segment(node))}`")
    return sites


def _round_robin(
    per_file: list[tuple[str, dict[str, list[_Site]]]],
) -> Iterator[tuple[str, _Site]]:
    """Operator-major round robin so the first candidates cover as many operators as possible."""
    queues = {op: [(path, s) for path, sites in per_file for s in sites[op]] for op in OPERATORS}
    while any(queues.values()):
        for op in OPERATORS:
            if queues[op]:
                yield queues[op].pop(0)


def generate_mutants(base_files: dict[str, str | None], patched_files: dict[str, str],
                     patch: str, *, limit: int = MAX_CANDIDATES) -> list[MutantSpec]:
    """Up to ``limit`` distinct, appliable mutants of the added code (ids ``c01``…).

    Added lines are computed from the actual base -> patched text (not hunk headers), so they
    stay correct even when ``git apply`` placed a hunk at an offset.
    """
    order = [p for p in patch_files(patch) if p in patched_files]
    per_file: list[tuple[str, dict[str, list[_Site]]]] = []
    for path in order:
        if not (path.startswith("src/click/") and path.endswith(".py")):
            continue
        added = changed_lines(base_files.get(path), patched_files[path])
        if not added:
            continue
        try:
            per_file.append((path, find_sites(patched_files[path], added)))
        except SyntaxError:
            logger.warning("cannot parse patched %s; no mutants from it", path)
    mutants: list[MutantSpec] = []
    seen = {patch}
    for path, site in _round_robin(per_file):
        if len(mutants) >= limit:
            break
        mutated = _Source(patched_files[path]).replace(site.start, site.end, site.replacement)
        try:
            ast.parse(mutated)  # syntax check only; never executed
        except SyntaxError:
            continue
        finals = {p: (mutated if p == path else patched_files[p]) for p in order}
        mutant_patch = "".join(unified_diff(p, base_files.get(p), finals[p]) for p in order)
        if not mutant_patch or mutant_patch in seen:
            continue
        if apply_patch(base_files, mutant_patch) != finals:
            logger.warning("skipping %s mutant at %s:%d (diff did not round-trip)",
                           site.operator, path, site.line)
            continue
        seen.add(mutant_patch)
        mutants.append(MutantSpec(mutant_id=f"c{len(mutants) + 1:02d}",
                                  operator=site.operator,  # type: ignore[arg-type]
                                  file=path, line=site.line, description=site.description,
                                  patch=mutant_patch))
    return mutants


# --------------------------------------------------------------------------------------
# Stage A — sandbox screening
# --------------------------------------------------------------------------------------


def classify_screen(summary: VerifierSummary | None, collection_error: bool,
                    detail: str = "") -> ScreenResult:
    """Broken (crash/collection error) / survived (reward 1.0) / killed (meaningful if p2p ok)."""
    if summary is None or summary.status != "ok" or collection_error:
        reason = detail or ("collection error (import broken)" if collection_error
                            else "verifier error or no summary")
        return ScreenResult("broken", reward=summary.reward if summary else None, detail=reason)
    if summary.reward >= 1.0:
        return ScreenResult("survived", reward=summary.reward)
    meaningful = summary.p2p_passed == summary.p2p_total
    return ScreenResult("killed", meaningful=meaningful, reward=summary.reward)


class SandboxScreener:
    """Default Stage A: apply the mutant in a scratch worktree and run test.sh in the sandbox."""

    def __init__(self, *, task_id: str, base_commit: str, feature_name: str, feature_code: str,
                 fail_to_pass: list[str], pass_to_pass: list[str]) -> None:
        self.task_id = task_id
        self.base_commit = base_commit
        self.feature_name = feature_name
        self.feature_code = feature_code
        self.fail_to_pass = fail_to_pass
        self.pass_to_pass = pass_to_pass
        self.mirror = sandbox_precheck.require_mirror(sandbox_precheck.default_mirror(),
                                                      base_commit)
        self.image = sandbox_precheck.ensure_sandbox_image(base_commit)

    def __call__(self, mutant: MutantSpec) -> ScreenResult:
        root = (Path(get_settings().cache_dir) / MUTANTS_DIRNAME / self.task_id / "screen"
                / mutant.mutant_id)
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
        worktree, payload, logs = root / "worktree", root / "payload", root / "logs"
        sandbox_precheck.add_worktree(self.mirror, worktree, self.base_commit)
        try:
            patch_file = root / "mutant.patch"
            write_text_lf(patch_file, mutant.patch)
            proc = _run_git(["apply", "--whitespace=nowarn", str(patch_file.resolve())],
                            worktree)
            if proc.returncode != 0:
                return ScreenResult("broken", detail=f"git apply failed: {proc.stderr[:300]}")
            for rel, content in render_verifier_files().items():
                write_text_lf(payload / rel, content)
            write_text_lf(payload / self.feature_name, self.feature_code)
            write_text_lf(payload / "fail_to_pass.json", json.dumps(self.fail_to_pass, indent=2))
            write_text_lf(payload / "pass_to_pass.json", json.dumps(self.pass_to_pass, indent=2))
            logs.mkdir(parents=True, exist_ok=True)
            targets = sandbox_precheck.fast_mode_targets(f"tests/{self.feature_name}",
                                                         [mutant.file], worktree)
            spec = sandbox_precheck.ContainerSpec(
                image=self.image,
                command=("bash", "/tests/test.sh"),
                mounts=(
                    sandbox_precheck.Mount(worktree, "/app"),
                    sandbox_precheck.Mount(payload, "/tests", readonly=True),
                    sandbox_precheck.Mount(logs, "/logs/verifier"),
                ),
                env={"FAST_MODE": "1", "PYTEST_TARGETS": " ".join(targets)},
                timeout_sec=get_settings().sandbox_timeout_sec,
                name=f"tf-mut-{self.task_id}-{mutant.mutant_id}-{uuid.uuid4().hex[:8]}",
            )
            result = sandbox_precheck.run_container(spec)
            if result.timed_out:
                return ScreenResult("broken", detail="sandbox container timed out")
            return classify_screen(_read_summary(logs), _has_collection_error(logs))
        finally:
            sandbox_precheck.remove_worktree(self.mirror, worktree)
            shutil.rmtree(root, ignore_errors=True)


def _read_summary(log_dir: Path) -> VerifierSummary | None:
    try:
        return VerifierSummary.model_validate_json(
            (log_dir / "verifier_summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError):
        return None


def _has_collection_error(log_dir: Path) -> bool:
    try:
        data = json.loads((log_dir / "test_results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    results = data.get("results", {}) if isinstance(data, dict) else {}
    return any(str(k).startswith("<collection-error>::") for k in results)


# --------------------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------------------


def mirror_reader(base_commit: str) -> BaseReader:
    """Read base files from the click mirror at ``base_commit`` (``None`` if absent)."""
    mirror = sandbox_precheck.require_mirror(sandbox_precheck.default_mirror(), base_commit)

    def read(path: str) -> str | None:
        proc = subprocess.run(["git", *_GIT_LF, "-C", str(mirror), "show",
                               f"{base_commit}:{path}"],
                              capture_output=True, timeout=GIT_TIMEOUT_SEC, shell=False,
                              check=False, stdin=subprocess.DEVNULL)
        return proc.stdout.decode("utf-8") if proc.returncode == 0 else None

    return read


@dataclass(frozen=True)
class _Package:
    task_id: str
    base_commit: str
    patch: str
    feature_name: str
    feature_code: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]


def _load_package(task_dir: Path) -> _Package:
    validate_package(task_dir)  # raises LeakageDetected / ScopeViolation on a bad package
    try:
        meta = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))["metadata"]
        features = sorted((task_dir / "tests").glob("test_feature_*.py"))
        return _Package(
            task_id=task_dir.name,
            base_commit=str(meta["base_commit"]),
            patch=(task_dir / "solution" / "solution.patch").read_text(encoding="utf-8"),
            feature_name=features[0].name,
            feature_code=features[0].read_text(encoding="utf-8"),
            fail_to_pass=json.loads((task_dir / "tests" / "fail_to_pass.json")
                                    .read_text(encoding="utf-8")),
            pass_to_pass=json.loads((task_dir / "tests" / "pass_to_pass.json")
                                    .read_text(encoding="utf-8")),
        )
    except (OSError, ValueError, KeyError, IndexError) as exc:
        raise ConfigError(f"unreadable task package {task_dir}: {exc}") from None


# --------------------------------------------------------------------------------------
# Stage B helpers and evidence
# --------------------------------------------------------------------------------------


def _copy_package(src: Path, dest: Path, patch: str) -> None:
    """Copy a package as UTF-8 LF text and replace its solution.patch with ``patch``."""
    for path in sorted(p for p in src.rglob("*") if p.is_file() and not p.is_symlink()):
        rel = path.relative_to(src)
        target = dest / rel
        write_text_lf(target, path.read_bytes().decode("utf-8"))
        if target.suffix == ".sh" and os.name != "nt":
            target.chmod(0o755)
    write_text_lf(dest / "solution" / "solution.patch", patch)


def _clear_mutant_evidence(evidence_dir: Path) -> None:
    """Drop stale ``mutant_*`` evidence from earlier runs so counts reflect this run only."""
    if evidence_dir.is_dir():
        for child in evidence_dir.iterdir():
            if child.is_dir() and child.name.startswith("mutant_"):
                shutil.rmtree(child, ignore_errors=True)


def _is_meaningful(outcome: ValidationOutcome) -> bool:
    return outcome.accepted and outcome.passed_regression == outcome.total_regression


def _write_report(evidence_dir: Path, *, task_id: str, run_id: str,
                  candidates: list[MutantSpec], screened: list[tuple[MutantSpec, ScreenResult]],
                  confirmed: list[tuple[MutantSpec, ScreenResult, ValidationOutcome]],
                  selected_ids: set[str]) -> Path:
    killed = sum(1 for _m, _s, o in confirmed if o.accepted)
    meaningful = sum(1 for _m, _s, o in confirmed if _is_meaningful(o))
    total = len(confirmed)

    def screen_view(result: ScreenResult) -> dict:
        return {"verdict": result.verdict, "meaningful": result.meaningful,
                "reward": result.reward, "detail": result.detail}

    report = {
        "schema_version": 1,
        "task_id": task_id,
        "run_id": run_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "killed": killed,
        "meaningful_kills": meaningful,
        "total": total,
        "kill_rate": round(killed / total, 4) if total else None,
        "screening": {
            "candidates": len(candidates),
            "screened": len(screened),
            "killed": sum(1 for _c, r in screened if r.verdict == "killed"),
            "survived": sum(1 for _c, r in screened if r.verdict == "survived"),
            "broken": sum(1 for _c, r in screened if r.verdict == "broken"),
        },
        "mutants": [
            {
                **m.model_dump(mode="json"),
                "screen": screen_view(s),
                "outcome": {
                    "reward": o.reward, "status": o.status, "accepted": o.accepted,
                    "meaningful_kill": _is_meaningful(o),
                    "passed_feature": o.passed_feature, "total_feature": o.total_feature,
                    "passed_regression": o.passed_regression,
                    "total_regression": o.total_regression, "log_path": o.log_path,
                },
            }
            for m, s, o in confirmed
        ],
        "not_confirmed": [
            {"candidate_id": c.mutant_id, "operator": c.operator, "file": c.file,
             "line": c.line, "description": c.description, "screen": screen_view(r)}
            for c, r in screened
            if c.mutant_id not in selected_ids
        ],
    }
    path = evidence_dir / "mutants.json"
    write_text_lf(path, json.dumps(report, indent=2, ensure_ascii=False))
    return path


# --------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------


def run_mutations(task_dir: Path, run_id: str, max_mutants: int = 3, *,
                  read_base: BaseReader | None = None, screen: Screener | None = None,
                  harbor: HarborFn | None = None) -> list[ValidationOutcome]:
    """Generate, screen and Harbor-confirm up to ``max_mutants`` mutants of one package.

    ``read_base``/``screen``/``harbor`` are injection points for tests; by default the click
    mirror, the sandbox (``SandboxScreener``) and ``harbor_runner.run_single_harbor`` are used.
    Returns ``[]`` when the patch adds nothing mutable or every candidate is broken.
    Raises ``ConfigError`` for invalid arguments, ``GuardViolation`` for an invalid package,
    ``SandboxError``/``RepoStateError``/``HarborError`` for infrastructure problems.
    """
    task_dir = Path(task_dir)
    task_id = harbor_runner._require_task_id(task_dir.name)
    harbor_runner._require_run_id(run_id)
    if isinstance(max_mutants, bool) or not isinstance(max_mutants, int) or max_mutants < 1:
        raise ConfigError(f"max_mutants must be an integer >= 1, got {max_mutants!r}")
    if not task_dir.is_dir():
        raise ConfigError(f"task package not found: {task_dir}")
    pkg = _load_package(task_dir)

    settings = get_settings()
    evidence_parent = Path(settings.artifacts_dir) / "validation_evidence"
    evidence_dir = evidence_parent / task_id
    runs_root = Path(settings.artifacts_dir) / "harbor_runs"

    reader = read_base or mirror_reader(pkg.base_commit)
    base_files = {p: reader(p) for p in patch_files(pkg.patch)}
    patched = apply_patch(base_files, pkg.patch)
    if patched is None:
        raise ConfigError(f"{task_id}: solution.patch does not apply to base "
                          f"{pkg.base_commit[:12]}")
    candidates = generate_mutants(base_files, patched, pkg.patch)
    logger.info("%s: %d mutant candidate(s) from added lines", task_id, len(candidates))

    screened: list[tuple[MutantSpec, ScreenResult]] = []
    if candidates:
        screener = screen or SandboxScreener(
            task_id=task_id, base_commit=pkg.base_commit, feature_name=pkg.feature_name,
            feature_code=pkg.feature_code, fail_to_pass=pkg.fail_to_pass,
            pass_to_pass=pkg.pass_to_pass)
        for candidate in candidates:
            result = screener(candidate)
            screened.append((candidate, result))
            logger.info("%s %s (%s): %s %s", task_id, candidate.mutant_id, candidate.operator,
                        result.verdict, result.detail)
            if sum(1 for _c, r in screened if r.verdict == "killed" and r.meaningful) \
                    >= max_mutants:
                break  # enough meaningful kills; save sandbox time

    rank = {("killed", True): 0, ("killed", False): 1, ("survived", False): 2}
    viable = [(c, r) for c, r in screened if (r.verdict, r.meaningful) in rank]
    viable.sort(key=lambda cr: rank[(cr[1].verdict, cr[1].meaningful)])  # stable
    selection = viable[:max_mutants]

    confirmed: list[tuple[MutantSpec, ScreenResult, ValidationOutcome]] = []
    if selection:
        runner = harbor or harbor_runner.run_single_harbor
        if harbor is None:
            harbor_runner.check_harbor()
        _clear_mutant_evidence(evidence_dir)
        for index, (candidate, result) in enumerate(selection, start=1):
            mutant = candidate.model_copy(update={"mutant_id": f"m{index:02d}"})
            folder = f"mutant_{mutant.mutant_id}"
            copy_root = Path(settings.cache_dir) / MUTANTS_DIRNAME / task_id / mutant.mutant_id
            if copy_root.exists():
                shutil.rmtree(copy_root)
            copy_dir = copy_root / task_id
            try:
                _copy_package(task_dir, copy_dir, mutant.patch)
                out_dir = harbor_runner._reset_dir(runs_root / run_id / task_id / folder,
                                                   root=runs_root)
                mutant_evidence = harbor_runner._reset_dir(evidence_dir / folder,
                                                           root=evidence_parent)
                outcome = runner(copy_dir, mode="mutant", out_dir=out_dir,
                                 evidence_dir=mutant_evidence, mutant_id=mutant.mutant_id,
                                 task_id=task_id)
                write_text_lf(mutant_evidence / "mutant.patch", mutant.patch)
            finally:
                shutil.rmtree(copy_root, ignore_errors=True)
            confirmed.append((mutant, result, outcome))

    report = _write_report(evidence_dir, task_id=task_id, run_id=run_id, candidates=candidates,
                           screened=screened, confirmed=confirmed,
                           selected_ids={c.mutant_id for c, _r in selection})
    killed = sum(1 for _m, _s, o in confirmed if o.accepted)
    logger.info("%s: %d/%d mutants killed (evidence %s)", task_id, killed, len(confirmed), report)
    return [o for _m, _s, o in confirmed]


__all__ = [
    "MAX_CANDIDATES",
    "OPERATORS",
    "SandboxScreener",
    "ScreenResult",
    "added_lines",
    "apply_patch",
    "changed_lines",
    "classify_screen",
    "find_sites",
    "generate_mutants",
    "mirror_reader",
    "patch_files",
    "run_mutations",
    "unified_diff",
]
