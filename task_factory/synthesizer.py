"""Task synthesis: instruction.md + whole-file edits + feature tests, with Stage 1 self-repair.

Owner: Alok Tiwari. Contract: ``docs/IMPLEMENTATION.md`` §4.4, ``docs/architecture.md`` §4, §5,
§11 (T3 leak, T4 spec-test consistency, T5 patch scope, T6 anti-weakening), ADR-04.

:func:`synthesize_task` loops up to ``1 + MAX_REPAIR_ATTEMPTS`` generations:

1. ask the LLM (``prompts/synthesize_v1.md``) for ``instruction_md``, the COMPLETE new content
   of each edited ``src/click`` file (grounded on the exact base files), and one feature test
   module;
2. host-side guards - parsing only, generated code is never imported or executed here: file
   scope, test structure, network/sleep ban, patch deny-list, instruction sections and leak
   tokens, spec-test consistency, anti-weakening;
3. Stage 1 in the sandbox via ``sandbox_precheck.verify_in_worktree`` (Mrityunjay): fast mode
   first, then the full suite for the accepted candidate;
4. package gate: ``harbor_writer.write_task_package`` (Abhishek) into a throwaway directory, so
   exactly the packaging leak/scope rules apply before the task is returned.

Any failure is fed back to the next generation. ``solution_patch`` and ``fail_to_pass`` always
come from the sandbox's :class:`PrecheckResult`, never from the LLM. When generations are
exhausted, :class:`PrecheckFailed` is raised (task-level: the pipeline rejects the task).
"""

from __future__ import annotations

import ast
import difflib
import json
import logging
import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from task_factory import harbor_writer, sandbox_precheck
from task_factory.config import get_settings
from task_factory.errors import (
    GuardViolation,
    LLMResponseInvalid,
    PrecheckFailed,
    ScopeViolation,
)
from task_factory.llm_client import LLMClient, load_prompt, render_template
from task_factory.schemas import (
    BaselineResult,
    CandidateFiles,
    FeatureBlueprint,
    PrecheckResult,
    RepoSnapshot,
    SynthesizedTask,
)
from task_factory.variation_engine import feature_test_filename

logger = logging.getLogger("task_factory.synthesizer")

PROMPT_NAME = "synthesize_v1"
PURPOSE = "synthesize"
MAX_SOURCE_FILES = 3
MIN_TESTS, MAX_TESTS = harbor_writer.F2P_MIN, harbor_writer.F2P_MAX
MAX_FEEDBACK_CHARS = 6000
MAX_PREVIOUS_DIFF_CHARS = 12000
_MIN_LITERAL_LEN = 3
_DATA_TAGS = ("repository_data", "previous_attempt")
_TEST_DENY = tuple(
    (label, re.compile(rx)) for label, rx in (
        ("socket", r"\bsocket\b"), ("requests", r"\brequests\b"), ("urllib", r"\burllib\b"),
        ("http.client", r"\bhttp\.client\b"), ("subprocess", r"\bsubprocess\b"),
        ("os.system", r"\bos\.system\b"), ("time.sleep", r"\bsleep\s*\("),
        ("conftest", r"conftest"), ("/logs", r"/logs"),
    )
)

Emit = Callable[[str, str], None]


class FileEdit(BaseModel):
    path: str
    content: str


class SynthesisResponse(BaseModel):
    """Structured output of one synthesis generation (internal)."""

    instruction_md: str
    source_files: list[FileEdit] = Field(min_length=1)
    feature_test_code: str


@dataclass(frozen=True)
class FeatureTestStrength:
    tests: int
    asserts: int


# ---------------------------------------------------------------------- public API
def synthesize_task(blueprint: FeatureBlueprint, snapshot: RepoSnapshot,
                    baseline: BaselineResult, llm: LLMClient, emit: Emit) -> SynthesizedTask:
    """Synthesize one task and prove it in the Stage 1 sandbox.

    ``emit(level, message)``: level is ``info`` | ``warn`` | ``error`` (pipeline wraps it into
    a ``RunEvent``). Raises :class:`PrecheckFailed` when all generations fail,
    :class:`ScopeViolation` for a blueprint whose target files are not in the snapshot, and
    propagates run-level errors (``LLMError`` from the provider, ``SandboxError``).
    """
    task_id = blueprint.task_id
    test_filename = feature_test_filename(task_id)
    max_generations = 1 + int(get_settings().max_repair_attempts)
    originals = load_originals(snapshot, blueprint)
    base_names = defined_names(originals.values())
    importable = _importable_names(snapshot)
    system, user_template = load_prompt(PROMPT_NAME)
    blueprint_text = _neutralize(json.dumps(blueprint.model_dump(mode="json"), indent=2))
    sources_text = _render_sources(originals)

    attempts: list[PrecheckResult] = []
    feedback = ""
    previous: SynthesisResponse | None = None
    floor: FeatureTestStrength | None = None
    f2p_floor = 0
    stage1_no = 0
    problems: list[str] = []

    for generation in range(1, max_generations + 1):
        emit("info", f"generation {generation}/{max_generations}")
        user = render_template(user_template, {
            "blueprint": blueprint_text,
            "feature_test_filename": test_filename,
            "source_files": sources_text,
            "feedback": _feedback_block(previous, originals, feedback),
        })
        try:
            response = llm.complete_json(system=system, user=user, schema=SynthesisResponse,
                                         purpose=PURPOSE)
        except LLMResponseInvalid as exc:
            problems = [f"the reply was not valid JSON for the schema: {exc}"]
            feedback = _join(problems)
            emit("warn", "LLM reply invalid; regenerating")
            continue

        candidate, problems = check_candidate(response, snapshot, originals, test_filename,
                                              base_names, importable, floor)
        if candidate is None:
            emit("warn", f"host guards rejected generation {generation}: {problems[0][:200]}")
            feedback, previous = _join(problems), response
            continue

        strength = measure_strength(response.feature_test_code)
        result: PrecheckResult | None = None
        for full_suite in (False, True):
            stage1_no += 1
            emit("info", f"Stage 1 attempt {stage1_no} ({'full' if full_suite else 'fast'})")
            result = run_stage1(task_id, stage1_no, candidate, baseline, full_suite=full_suite)
            attempts.append(result)
            if not stage1_passed(result):
                break
        assert result is not None
        floor = strength if floor is None else FeatureTestStrength(max(floor.tests, strength.tests),
                                                            max(floor.asserts, strength.asserts))
        if result.fail_to_pass and len(result.fail_to_pass) < f2p_floor:
            problems = [f"weakened tests: {len(result.fail_to_pass)} collected feature tests "
                        f"< {f2p_floor} in an earlier attempt; restore the removed tests"]
            feedback, previous = _join(problems), response
            emit("warn", problems[0])
            continue
        f2p_floor = max(f2p_floor, len(result.fail_to_pass))
        if not stage1_passed(result):
            problems = [result.error_summary or "Stage 1 failed without an error summary"]
            feedback, previous = _join(problems), response
            emit("warn", f"Stage 1 failed on attempt {result.attempt}; repairing")
            continue

        task = SynthesizedTask(
            blueprint=blueprint,
            instruction_md=harbor_writer.normalize_lf(response.instruction_md).strip() + "\n",
            solution_patch=result.solution_patch,
            feature_test_filename=test_filename,
            feature_test_code=candidate.feature_test_code,
            fail_to_pass=sorted(result.fail_to_pass),
            pass_to_pass=sorted(set(baseline.pass_to_pass)),
            repair_attempts=generation - 1,
            attempts=list(attempts),
        )
        problems = package_gate(task, snapshot.base_commit)
        if problems:
            feedback, previous = _join(problems), response
            emit("warn", f"package guards rejected generation {generation}: {problems[0][:200]}")
            continue
        emit("info", f"Stage 1 passed after {generation} generation(s) "
                     f"({len(task.fail_to_pass)} feature tests)")
        return task

    emit("error", f"giving up after {max_generations} generation(s)")
    raise PrecheckFailed(f"{task_id}: no candidate passed Stage 1 and the package guards after "
                         f"{max_generations} generation(s)", issues=[p[:1500] for p in problems])


def run_stage1(task_id: str, attempt: int, candidate: CandidateFiles, baseline: BaselineResult,
               *, full_suite: bool) -> PrecheckResult:
    """Indirection over Mrityunjay's sandbox (single seam for unit tests)."""
    return sandbox_precheck.verify_in_worktree(task_id, attempt, candidate, baseline,
                                               full_suite=full_suite)


def stage1_passed(result: PrecheckResult) -> bool:
    return result.patch_applies and result.base_feature_failed and result.oracle_passed


def package_gate(task: SynthesizedTask, base_commit: str) -> list[str]:
    """Dry-run ``harbor_writer.write_task_package`` in a temp dir; return its guard issues."""
    with tempfile.TemporaryDirectory(prefix="synth-gate-") as tmp:
        try:
            harbor_writer.write_task_package(task, Path(tmp), base_commit=base_commit)
        except GuardViolation as exc:
            return [f"{type(exc).__name__}: {exc}"]
    return []


# ---------------------------------------------------------------------- inputs
def load_originals(snapshot: RepoSnapshot, blueprint: FeatureBlueprint) -> dict[str, str]:
    """Exact base content of the blueprint's target files (LF-normalised)."""
    mirror = Path(snapshot.mirror_path)
    originals: dict[str, str] = {}
    for rel in blueprint.target_files:
        if rel not in snapshot.source_files:
            raise ScopeViolation(f"{blueprint.task_id}: target file {rel!r} is not a source file "
                                 "at base_commit")
        try:
            originals[rel] = harbor_writer.normalize_lf((mirror / rel).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise ScopeViolation(f"{blueprint.task_id}: cannot read {rel}: {exc}") from None
    return originals


def _importable_names(snapshot: RepoSnapshot) -> set[str]:
    names = {"click", "pytest"}
    for sym in snapshot.symbols:
        parts = sym.qualname.split(".")
        names.update(parts)
    return names


# ---------------------------------------------------------------------- host-side guards
def check_candidate(response: SynthesisResponse, snapshot: RepoSnapshot,
                    originals: dict[str, str], test_filename: str, base_names: set[str],
                    importable: set[str],
                    floor: FeatureTestStrength | None) -> tuple[CandidateFiles | None, list[str]]:
    """Validate one generation without executing it. Returns ``(candidate, problems)``."""
    problems: list[str] = []
    files: dict[str, str] = {}
    for edit in response.source_files:
        path = edit.path.strip()
        if path in files:
            problems.append(f"source file {path!r} returned twice")
            continue
        if path not in snapshot.source_files:
            problems.append(f"source file {path!r} is not an existing file under src/click/; "
                            "only edit the files shown")
            continue
        files[path] = harbor_writer.normalize_lf(edit.content)
    if len(files) > MAX_SOURCE_FILES:
        problems.append(f"edit at most {MAX_SOURCE_FILES} source files, got {len(files)}")

    base_of = {p: originals.get(p) or _read_base(snapshot, p) for p in files}
    changed = {p: c for p, c in files.items() if c != base_of[p]}
    if files and not changed:
        problems.append("no source file differs from the base commit")
    for path, content in changed.items():
        problems.extend(_syntax_problem(content, path))
    added, changed_lines = _added_lines(base_of, changed)
    if changed_lines > harbor_writer.MAX_PATCH_CHANGED_LINES:
        problems.append(f"the change has {changed_lines} changed lines > "
                        f"{harbor_writer.MAX_PATCH_CHANGED_LINES}; keep it minimal")
    for label, rx in harbor_writer.PATCH_DENY_PATTERNS:
        if any(rx.search(line) for line in added):
            problems.append(f"implementation adds forbidden token {label!r}")

    test_code = harbor_writer.normalize_lf(response.feature_test_code)
    test_problems = _syntax_problem(test_code, test_filename)
    problems.extend(test_problems)
    if not test_problems:
        problems.extend(_test_problems(test_code, importable, floor))

    instruction = harbor_writer.normalize_lf(response.instruction_md)
    problems.extend(instruction_problems(instruction, test_code if not test_problems else ""))
    if not test_problems:
        new_names = defined_names(changed.values()) - base_names
        problems.extend(spec_test_problems(instruction, test_code, new_names))

    if problems:
        return None, problems
    return CandidateFiles(source_files=changed, feature_test_filename=test_filename,
                          feature_test_code=test_code), []


def _read_base(snapshot: RepoSnapshot, rel: str) -> str:
    try:
        return harbor_writer.normalize_lf(
            (Path(snapshot.mirror_path) / rel).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ""


def _syntax_problem(code: str, label: str) -> list[str]:
    try:
        ast.parse(code, filename=label)  # parsing only; never executed on the host
    except SyntaxError as exc:
        return [f"{label}: SyntaxError: {exc.msg} (line {exc.lineno})"]
    except ValueError as exc:
        return [f"{label}: cannot be parsed: {exc}"]
    return []


def _added_lines(base_of: dict[str, str], changed: dict[str, str]) -> tuple[list[str], int]:
    added: list[str] = []
    count = 0
    for path, new in changed.items():
        for line in difflib.unified_diff(base_of[path].splitlines(), new.splitlines(),
                                         lineterm="", n=0):
            if line.startswith(("+++", "---", "@@")):
                continue
            if line.startswith("+"):
                added.append(line[1:])
                count += 1
            elif line.startswith("-"):
                count += 1
    return added, count


def measure_strength(test_code: str) -> FeatureTestStrength:
    """Number of top-level test functions and assertions (``assert`` + ``pytest.raises``)."""
    tree = ast.parse(test_code)
    tests = sum(1 for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name.startswith("test"))
    asserts = sum(1 for n in ast.walk(tree) if isinstance(n, ast.Assert))
    asserts += sum(1 for n in ast.walk(tree) if isinstance(n, ast.Call) and _is_raises(n))
    return FeatureTestStrength(tests, asserts)


def _test_problems(test_code: str, importable: set[str],
                   floor: FeatureTestStrength | None) -> list[str]:
    problems: list[str] = []
    tree = ast.parse(test_code)
    strength = measure_strength(test_code)
    if not MIN_TESTS <= strength.tests <= MAX_TESTS:
        problems.append(f"write {MIN_TESTS}-{MAX_TESTS} top-level test functions, got "
                        f"{strength.tests}")
    if strength.asserts < strength.tests:
        problems.append("every test function needs at least one assertion")
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "click":
            new = [a.name for a in node.names if a.name not in importable]
            if new:
                problems.append(f"module-level import of new name(s) {new}; import new symbols "
                                "inside each test function")
    for label, rx in _TEST_DENY:
        if rx.search(test_code):
            problems.append(f"feature tests must not use {label!r}")
    if floor is not None and (strength.tests < floor.tests or strength.asserts < floor.asserts):
        problems.append(
            f"weakened tests: {strength.tests} tests / {strength.asserts} assertions, but an "
            f"earlier attempt had {floor.tests} / {floor.asserts}; never remove tests or "
            "assertions - fix the implementation or the instruction instead")
    return problems


def instruction_problems(instruction: str, test_code: str = "") -> list[str]:
    """Required sections and leak tokens (same tables as ``harbor_writer.validate_package``)."""
    problems: list[str] = []
    headings = [m.group(1).strip().lower()
                for m in re.finditer(r"^#{1,6}\s+(.+?)\s*#*\s*$", instruction, re.MULTILINE)]
    for section, aliases in harbor_writer.INSTRUCTION_SECTIONS.items():
        if not any(h.startswith(alias) for h in headings for alias in aliases):
            problems.append(f"instruction is missing the section heading '## {section}'")
    lowered = instruction.lower()
    for token in harbor_writer.INSTRUCTION_BANNED_TOKENS:
        if token in lowered:
            problems.append(f"instruction leaks the banned token {token!r}")
    if test_code:
        for name in _test_function_names(test_code):
            if re.search(rf"\b{re.escape(name)}\b", instruction):
                problems.append(f"instruction mentions the test function name {name!r}")
    return problems


# ---------------------------------------------------------------------- spec-test consistency
def defined_names(sources: Iterable[str]) -> set[str]:
    """Public names a module defines: defs/classes, their parameters, ``self.x`` attributes."""
    names: set[str] = set()
    for code in sources:
        try:
            tree = ast.parse(code)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
                if not isinstance(node, ast.ClassDef):
                    args = node.args
                    names.update(a.arg for a in (*args.posonlyargs, *args.args,
                                                 *args.kwonlyargs))
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
                names.add(node.attr)
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and re.fullmatch(r"--[a-z0-9][a-z0-9-]*", node.value)):
                names.add(node.value)
    return {n for n in names if not n.startswith("_") and n not in ("self", "cls")}


def _test_identifiers(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, ast.alias):
            found.add(node.asname or node.name.split(".")[-1])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(re.findall(r"--[a-z0-9][a-z0-9-]*", node.value))
    return found


def _is_raises(node: ast.Call) -> bool:
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr == "raises"
            and isinstance(func.value, ast.Name) and func.value.id == "pytest")


_REGEX_META = frozenset("()|[]{}^$*+?.")


def _regex_fragments(pattern: str) -> list[str]:
    """Literal runs of a ``match=`` regex: escapes (``\\(``) are literal, metacharacters split.

    ``r"bad \\(value\\).*end"`` -> ``["bad (value)", "end"]``.
    """
    fragments: list[str] = []
    current: list[str] = []
    i = 0
    in_class = False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            if nxt.isalnum():  # \d, \s, \w, \b ... are classes, not literals
                fragments.append("".join(current))
                current = []
            elif not in_class:
                current.append(nxt)
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
            fragments.append("".join(current))
            current = []
        elif ch in _REGEX_META:
            if ch in "*+?{" and current:
                current.pop()  # the quantified char is optional/repeated: not a literal
            fragments.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    fragments.append("".join(current))
    return [f.strip() for f in fragments if len(f.strip()) >= _MIN_LITERAL_LEN]


def asserted_literals(test_code: str) -> tuple[list[str], list[str]]:
    """(string literals inside ``assert``/``pytest.raises(match=)``, raised exception names)."""
    tree = ast.parse(test_code)
    literals: list[str] = []
    exceptions: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            for sub in ast.walk(node.test):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    literals.append(sub.value)
        elif isinstance(node, ast.Call) and _is_raises(node):
            if node.args:
                exc = node.args[0]
                for item in (exc.elts if isinstance(exc, ast.Tuple) else [exc]):
                    if isinstance(item, ast.Name):
                        exceptions.append(item.id)
                    elif isinstance(item, ast.Attribute):
                        exceptions.append(item.attr)
            for kw in node.keywords:
                if kw.arg == "match" and isinstance(kw.value, ast.Constant) \
                        and isinstance(kw.value.value, str):
                    literals.extend(_regex_fragments(kw.value.value))
    meaningful = []
    for lit in literals:
        stripped = lit.strip()
        if len(stripped) >= _MIN_LITERAL_LEN and re.search(r"[A-Za-z0-9]", stripped):
            meaningful.append(stripped)
    return list(dict.fromkeys(meaningful)), list(dict.fromkeys(exceptions))


def spec_test_problems(instruction: str, test_code: str, new_names: set[str]) -> list[str]:
    """Architecture §11 T4: everything the tests assert must be stated in the instruction."""
    problems: list[str] = []
    flat = " ".join(instruction.split())
    literals, exceptions = asserted_literals(test_code)
    for lit in literals:
        lines = [" ".join(part.split()) for part in lit.split("\n") if part.strip()]
        missing = [part for part in lines if part not in flat]
        if missing:
            problems.append(f"the tests assert {missing[0][:120]!r}, which the instruction does "
                            "not state verbatim")
    for exc in exceptions:
        if not re.search(rf"\b{re.escape(exc)}\b", instruction):
            problems.append(f"the tests expect exception {exc!r}, which the instruction does not "
                            "name")
    used = _test_identifiers(ast.parse(test_code))
    for name in sorted(new_names & used):
        pattern = re.escape(name) if name.startswith("--") else rf"\b{re.escape(name)}\b"
        if not re.search(pattern, instruction):
            problems.append(f"the tests use the new public name {name!r}, which the instruction "
                            "does not document")
    return problems


def _test_function_names(test_code: str) -> list[str]:
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return []
    return [n.name for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name.startswith("test_")]


# ---------------------------------------------------------------------- prompt rendering
def _neutralize(text: str) -> str:
    for tag in _DATA_TAGS:
        text = text.replace(f"</{tag}>", f"<\\/{tag}>")
    return text


def _render_sources(originals: dict[str, str]) -> str:
    blocks = []
    for path, content in originals.items():
        blocks.append(f'<repository_data path="{path}">\n{_neutralize(content.rstrip())}\n'
                      "</repository_data>")
    return "\n\n".join(blocks)


def _feedback_block(previous: SynthesisResponse | None, originals: dict[str, str],
                    feedback: str) -> str:
    if previous is None and not feedback:
        return "(none - this is the first attempt)"
    parts = [f"Problems to fix:\n{_neutralize(feedback[:MAX_FEEDBACK_CHARS])}"]
    if previous is not None:
        diff_lines: list[str] = []
        for edit in previous.source_files:
            base = originals.get(edit.path, "")
            diff_lines += difflib.unified_diff(base.splitlines(), edit.content.splitlines(),
                                               fromfile=f"base/{edit.path}",
                                               tofile=f"previous/{edit.path}", lineterm="")
        diff = "\n".join(diff_lines)[:MAX_PREVIOUS_DIFF_CHARS] or "(no changes)"
        parts.append(
            "<previous_attempt>\n"
            f"instruction_md:\n{_neutralize(previous.instruction_md)}\n\n"
            f"source change (for reference; return COMPLETE files again):\n{_neutralize(diff)}"
            f"\n\nfeature_test_code:\n{_neutralize(previous.feature_test_code)}\n"
            "</previous_attempt>")
    return "\n\n".join(parts)


def _join(problems: list[str]) -> str:
    return "\n".join(f"- {p}" for p in problems)


__all__ = [
    "FileEdit",
    "SynthesisResponse",
    "FeatureTestStrength",
    "asserted_literals",
    "check_candidate",
    "defined_names",
    "instruction_problems",
    "load_originals",
    "package_gate",
    "run_stage1",
    "spec_test_problems",
    "stage1_passed",
    "synthesize_task",
    "measure_strength",
]
