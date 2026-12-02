"""Stage 1 sandbox: worktrees, sandbox image, base/oracle runs and baseline (ADR-01, ADR-09).

Owner: Mrityunjay Pandey. Contracts: ``docs/IMPLEMENTATION.md`` §4.4, ``docs/architecture.md``
§5, §5.1, §9.

Security boundary (architecture §11 T8): LLM-generated code is **never imported or executed on
the host**. On the host it is only validated structurally (path allowlist, ``ast.parse``) and
written to a scratch worktree. Every pytest invocation (collection, base run, oracle run,
baseline) happens inside ``docker run --network none`` with CPU/RAM/PID limits, using the image
built from ``harbor_writer.render_dockerfile()`` and the verifier files from
``harbor_writer.render_verifier_files()`` (one source of truth with Harbor).

Scratch git operations (``worktree add/remove``, ``reset``, ``clean``, ``apply``) only ever run
on the pipeline mirror and worktrees under ``CACHE_DIR`` — never on the project repository.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from pydantic import ValidationError

from task_factory.config import get_settings
from task_factory.errors import ConfigError, RepoStateError, SandboxError
from task_factory.harbor_writer import render_dockerfile, render_verifier_files, write_text_lf
from task_factory.schemas import (
    SHA_PATTERN,
    TASK_ID_MAX_LENGTH,
    TASK_ID_PATTERN,
    BaselineResult,
    CandidateFiles,
    PrecheckResult,
    VerifierSummary,
)

logger = logging.getLogger("task_factory.sandbox_precheck")

MIRROR_DIRNAME = "click-mirror"  # .cache/click-mirror (IMPLEMENTATION.md §2)
WORKTREES_DIRNAME = "worktrees"
IMAGE_BUILD_DIRNAME = "sandbox_image"
ADHOC_RUN_ID = "adhoc"
DOCKERFILE_LABEL = "task_factory.dockerfile_sha256"

# Container limits (architecture §5 step 5).
CONTAINER_CPUS = "2"
CONTAINER_MEMORY = "2g"
CONTAINER_PIDS_LIMIT = "512"
# Deterministic environment, identical to tests/test.sh (architecture §12).
VERIFIER_ENV: dict[str, str] = {
    "COLUMNS": "80",
    "LINES": "24",
    "TERM": "dumb",
    "LC_ALL": "C.UTF-8",
    "PYTHONHASHSEED": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
}

F2P_MIN, F2P_MAX = 3, 10  # TASK_INTERFACE §2.5
MAX_ERROR_SUMMARY_CHARS = 4000  # PrecheckResult.error_summary ≤ 4 KB
LOG_TAIL_CHARS = 2000
MAX_CANDIDATE_FILE_BYTES = 1_000_000
GIT_TIMEOUT_SEC = 120
DOCKER_QUICK_TIMEOUT_SEC = 30
DOCKER_BUILD_TIMEOUT_SEC = 1800
REMOVE_RETRIES = 3
REMOVE_BACKOFF_SEC = 0.5

_SHA_RE = re.compile(SHA_PATTERN)
_TASK_ID_RE = re.compile(TASK_ID_PATTERN)
_RUN_ID_RE = re.compile(r"^(run_\d{8}_\d{6}|adhoc)$")
_TEST_MODULE_RE = re.compile(r"^tests/[A-Za-z0-9_/]+\.py$")

# Process-wide locks (architecture §9): git is not safe for concurrent worktree mutation.
_WORKTREE_LOCK = threading.Lock()
_IMAGE_LOCK = threading.Lock()
_SEMAPHORE_LOCK = threading.Lock()
_SANDBOX_SEMAPHORE: threading.BoundedSemaphore | None = None


# --------------------------------------------------------------------------------------
# Run context (set by pipeline.py; keeps the frozen verify_in_worktree signature)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunContext:
    """Where Stage 1 places worktrees and attempt logs for the active run."""

    run_id: str
    attempts_root: Path  # <run_dir>/tasks; attempt logs go to <root>/<task_id>/attempts/a<n>


_RUN_CONTEXT: RunContext | None = None
_RUN_CONTEXT_LOCK = threading.Lock()


def set_run_context(run_id: str, attempts_root: Path) -> None:
    """Bind Stage 1 output to a run. Only one run is active at a time (ADR-07)."""
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ConfigError(f"invalid run_id {run_id!r}")
    global _RUN_CONTEXT
    with _RUN_CONTEXT_LOCK:
        _RUN_CONTEXT = RunContext(run_id=run_id, attempts_root=Path(attempts_root))


def clear_run_context() -> None:
    global _RUN_CONTEXT
    with _RUN_CONTEXT_LOCK:
        _RUN_CONTEXT = None


def current_run_context() -> RunContext:
    with _RUN_CONTEXT_LOCK:
        if _RUN_CONTEXT is not None:
            return _RUN_CONTEXT
    cache = Path(get_settings().cache_dir)
    return RunContext(run_id=ADHOC_RUN_ID, attempts_root=cache / "sandbox_runs" / ADHOC_RUN_ID)


@contextmanager
def run_context(run_id: str, attempts_root: Path) -> Iterator[RunContext]:
    set_run_context(run_id, attempts_root)
    try:
        yield current_run_context()
    finally:
        clear_run_context()


# --------------------------------------------------------------------------------------
# Container execution seam
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Mount:
    source: Path
    target: str
    readonly: bool = False


@dataclass(frozen=True)
class ContainerSpec:
    image: str
    command: tuple[str, ...]
    mounts: tuple[Mount, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    workdir: str = "/app"
    timeout_sec: float = 300.0
    name: str = ""


@dataclass(frozen=True)
class ContainerResult:
    exit_code: int | None  # None when the container was killed on timeout
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_sec: float = 0.0


def build_docker_run_argv(spec: ContainerSpec) -> list[str]:
    """Render ``docker run`` arguments. Isolation flags are unconditional (never optional)."""
    argv = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--cpus",
        CONTAINER_CPUS,
        "--memory",
        CONTAINER_MEMORY,
        "--pids-limit",
        CONTAINER_PIDS_LIMIT,
        "--workdir",
        spec.workdir,
    ]
    if spec.name:
        argv += ["--name", spec.name]
    for mount in spec.mounts:
        value = f"type=bind,source={Path(mount.source).resolve()},target={mount.target}"
        if mount.readonly:
            value += ",readonly"
        argv += ["--mount", value]
    for key in sorted(spec.env):
        argv += ["--env", f"{key}={spec.env[key]}"]
    argv.append(spec.image)
    argv.extend(spec.command)
    return argv


def _docker_cli(args: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            shell=False,
            check=False,
        )
    except FileNotFoundError:
        raise SandboxError("docker executable not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise SandboxError(f"docker {args[0]} timed out after {timeout:.0f}s") from None


def _kill_container(name: str) -> None:
    if not name:
        return
    try:
        _docker_cli(["rm", "-f", name], timeout=DOCKER_QUICK_TIMEOUT_SEC)
    except SandboxError as exc:  # pragma: no cover - best effort
        logger.warning("could not remove container %s: %s", name, exc)


def run_container(spec: ContainerSpec) -> ContainerResult:
    """Run one sandbox container; on timeout the container is force-removed (never left)."""
    argv = build_docker_run_argv(spec)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=spec.timeout_sec,
            stdin=subprocess.DEVNULL,
            shell=False,
            check=False,
        )
    except FileNotFoundError:
        raise SandboxError("docker executable not found on PATH") from None
    except subprocess.TimeoutExpired as exc:
        _kill_container(spec.name)
        return ContainerResult(
            exit_code=None,
            stdout=_as_text(exc.stdout),
            stderr=_as_text(exc.stderr),
            timed_out=True,
            duration_sec=time.monotonic() - started,
        )
    except BaseException:
        _kill_container(spec.name)
        raise
    return ContainerResult(
        exit_code=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        duration_sec=time.monotonic() - started,
    )


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _sandbox_semaphore() -> threading.BoundedSemaphore:
    global _SANDBOX_SEMAPHORE
    with _SEMAPHORE_LOCK:
        if _SANDBOX_SEMAPHORE is None:
            _SANDBOX_SEMAPHORE = threading.BoundedSemaphore(get_settings().sandbox_max_parallel)
        return _SANDBOX_SEMAPHORE


def _run_limited(spec: ContainerSpec) -> ContainerResult:
    with _sandbox_semaphore():
        return run_container(spec)


def _container_name(*parts: str) -> str:
    safe = "-".join(re.sub(r"[^a-z0-9-]", "-", p.lower()) for p in parts if p)
    return f"tf-{safe}-{uuid.uuid4().hex[:8]}"[:120]


# --------------------------------------------------------------------------------------
# Sandbox image
# --------------------------------------------------------------------------------------


def _require_sha(base_commit: str) -> str:
    if not isinstance(base_commit, str) or not _SHA_RE.fullmatch(base_commit):
        raise ConfigError("base_commit must be a 40-character lowercase hex SHA")
    return base_commit


def image_tag(base_commit: str) -> str:
    """``click-sandbox:<sha12>`` (matches ``Settings.sandbox_image`` for the pinned SHA)."""
    return f"{get_settings().sandbox_image_prefix}:{_require_sha(base_commit)[:12]}"


def ensure_sandbox_image(base_commit: str) -> str:
    """Build (once) the Stage 1 image from the exact Harbor Dockerfile; return its tag.

    The image is rebuilt only when the rendered Dockerfile's SHA-256 (stored as an image
    label) changes. Raises ``SandboxError`` when Docker is unavailable or the build fails.
    """
    tag = image_tag(base_commit)
    dockerfile = render_dockerfile(base_commit)
    digest = hashlib.sha256(dockerfile.encode("utf-8")).hexdigest()
    with _IMAGE_LOCK:
        inspect = _docker_cli(
            ["image", "inspect", "--format", "{{json .Config.Labels}}", tag],
            timeout=DOCKER_QUICK_TIMEOUT_SEC,
        )
        if inspect.returncode == 0:
            try:
                labels = json.loads(inspect.stdout.strip() or "null") or {}
            except ValueError:
                labels = {}
            if labels.get(DOCKERFILE_LABEL) == digest:
                logger.info("sandbox image %s is up to date", tag)
                return tag
            logger.info("sandbox image %s is stale; rebuilding", tag)

        context = Path(get_settings().cache_dir) / IMAGE_BUILD_DIRNAME / base_commit[:12]
        write_text_lf(context / "Dockerfile", dockerfile)
        logger.info("building sandbox image %s", tag)
        build = _docker_cli(
            ["build", "--label", f"{DOCKERFILE_LABEL}={digest}", "--tag", tag, str(context)],
            timeout=DOCKER_BUILD_TIMEOUT_SEC,
        )
        if build.returncode != 0:
            detail = (build.stderr or build.stdout)[-LOG_TAIL_CHARS:]
            raise SandboxError(f"docker build of {tag} failed (exit {build.returncode}): {detail}")
    return tag


def docker_available() -> bool:
    """True when the Docker daemon answers (used by doctor/health)."""
    try:
        return _docker_cli(["info", "--format", "{{.ServerVersion}}"], timeout=15).returncode == 0
    except SandboxError:
        return False


# --------------------------------------------------------------------------------------
# Worktree manager
# --------------------------------------------------------------------------------------


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-C", str(repo), *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SEC,
            stdin=subprocess.DEVNULL,
            shell=False,
            check=False,
        )
    except FileNotFoundError:
        raise RepoStateError("git executable not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise RepoStateError(f"git {args[0]} timed out after {GIT_TIMEOUT_SEC}s") from None
    if check and proc.returncode != 0:
        detail = " ".join(proc.stderr.split())[:500]
        raise RepoStateError(f"git {args[0]} failed (exit {proc.returncode}): {detail}")
    return proc


def _scratch_root() -> Path:
    return Path(get_settings().cache_dir).resolve()


def _require_scratch(path: Path) -> Path:
    """Refuse any scratch git/file operation outside CACHE_DIR (AGENTS.md §F.3)."""
    resolved = Path(path).resolve()
    root = _scratch_root()
    if resolved == root or root not in resolved.parents:
        raise ConfigError(f"refusing scratch operation outside {root}: {resolved}")
    return resolved


def default_mirror() -> Path:
    return Path(get_settings().cache_dir) / MIRROR_DIRNAME


def require_mirror(mirror: Path, base_commit: str) -> Path:
    """The mirror must be a standalone repo under CACHE_DIR that contains ``base_commit``."""
    mirror = _require_scratch(mirror)
    if not mirror.is_dir() or not (mirror / ".git").exists():
        raise RepoStateError(f"mirror {mirror} is not a git repository (run analyze first)")
    top = _git(mirror, "rev-parse", "--show-toplevel").stdout.strip()
    if os.path.normcase(str(Path(top).resolve())) != os.path.normcase(str(mirror)):
        raise RepoStateError(f"mirror {mirror} is not the root of its own git repository")
    if _git(mirror, "cat-file", "-e", f"{base_commit}^{{commit}}", check=False).returncode != 0:
        raise RepoStateError(f"base commit {base_commit[:12]} is not present in {mirror}")
    return mirror


def worktree_path(run_id: str, task_id: str, attempt: int) -> Path:
    return Path(get_settings().cache_dir) / WORKTREES_DIRNAME / run_id / task_id / f"a{attempt}"


def _rmtree(path: Path) -> None:
    def _onerror(func, target, _exc):  # type: ignore[no-untyped-def]
        os.chmod(target, stat.S_IWRITE)
        func(target)

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)


def add_worktree(mirror: Path, path: Path, base_commit: str) -> Path:
    """``git worktree add --detach <path> <sha>`` under the process-wide worktree lock."""
    path = _require_scratch(path)
    with _WORKTREE_LOCK:
        if path.exists():
            _remove_worktree_locked(mirror, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        _git(mirror, "worktree", "add", "--detach", "--force", str(path), base_commit)
    return path


def _remove_worktree_locked(mirror: Path, path: Path) -> None:
    last: Exception | None = None
    for attempt in range(1, REMOVE_RETRIES + 1):
        try:
            _git(mirror, "worktree", "remove", "--force", str(path), check=False)
            _rmtree(path)  # container-created files or a half-removed tree
            _git(mirror, "worktree", "prune", check=False)
            if not path.exists():
                return
        except OSError as exc:  # Windows: antivirus / IDE file locks
            last = exc
        time.sleep(REMOVE_BACKOFF_SEC * attempt)
    logger.warning("could not remove worktree %s: %s", path, last)


def remove_worktree(mirror: Path, path: Path) -> None:
    path = _require_scratch(path)
    with _WORKTREE_LOCK:
        _remove_worktree_locked(mirror, path)


def prune_worktrees(mirror: Path) -> None:
    with _WORKTREE_LOCK:
        _git(_require_scratch(mirror), "worktree", "prune", check=False)


def cleanup_run(mirror: Path, run_id: str) -> None:
    """Remove every worktree kept for ``run_id`` (failed attempts are kept until run end)."""
    if not _RUN_ID_RE.fullmatch(run_id):
        raise ConfigError(f"invalid run_id {run_id!r}")
    root = Path(get_settings().cache_dir) / WORKTREES_DIRNAME / run_id
    if not root.exists():
        return
    for wt in sorted(p for p in root.glob("*/a*") if p.is_dir()):
        remove_worktree(mirror, wt)
    with _WORKTREE_LOCK:
        _rmtree(_require_scratch(root))
        _git(_require_scratch(mirror), "worktree", "prune", check=False)


# --------------------------------------------------------------------------------------
# Candidate validation (host side: structural only, never executes candidate code)
# --------------------------------------------------------------------------------------


def _is_allowed_source_path(path: str) -> bool:
    if not path or "\\" in path or path.startswith("/") or ":" in path:
        return False
    pure = PurePosixPath(path)
    if ".." in pure.parts or pure.is_absolute() or str(pure) != path:
        return False
    return (
        len(pure.parts) >= 3
        and pure.parts[0] == "src"
        and pure.parts[1] == "click"
        and pure.suffix == ".py"
        and pure.name != "conftest.py"
    )


def _parse_issue(code: str, label: str) -> str | None:
    if len(code.encode("utf-8")) > MAX_CANDIDATE_FILE_BYTES:
        return f"{label}: larger than {MAX_CANDIDATE_FILE_BYTES} bytes"
    if "\x00" in code:
        return f"{label}: contains NUL bytes"
    try:
        ast.parse(code, filename=label)  # parsing only; the code is never executed here
    except SyntaxError as exc:
        return f"{label}: SyntaxError: {exc.msg} (line {exc.lineno})"
    except ValueError as exc:  # pragma: no cover - defensive
        return f"{label}: cannot be parsed: {exc}"
    return None


def validate_candidate(candidate: CandidateFiles) -> list[str]:
    """Structural checks before anything touches a worktree. Returns issues (empty = ok)."""
    issues: list[str] = []
    if not candidate.source_files:
        issues.append("candidate changes no source files under src/click/")
    for path in sorted(candidate.source_files):
        if not _is_allowed_source_path(path):
            issues.append(f"source path not allowed (only src/click/**/*.py): {path!r}")
            continue
        problem = _parse_issue(candidate.source_files[path], path)
        if problem:
            issues.append(problem)
    test_problem = _parse_issue(candidate.feature_test_code, candidate.feature_test_filename)
    if test_problem:
        issues.append(test_problem)
    elif not any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")
        for node in ast.walk(ast.parse(candidate.feature_test_code))
    ):
        issues.append(f"{candidate.feature_test_filename}: defines no test functions")
    return issues


def fast_mode_targets(feature_test: str, changed_sources: list[str], worktree: Path) -> list[str]:
    """Feature module + existing ``tests/test_<module>.py`` for each changed source module."""
    targets = [feature_test]
    for src in sorted(changed_sources):
        candidate = f"tests/test_{PurePosixPath(src).stem.lstrip('_')}.py"
        if (worktree / candidate).is_file() and candidate not in targets:
            targets.append(candidate)
    return [t for t in targets if _TEST_MODULE_RE.fullmatch(t)]


# --------------------------------------------------------------------------------------
# Verifier helpers
# --------------------------------------------------------------------------------------


def _write_payload(payload: Path, *, feature_name: str, feature_code: str,
                   fail_to_pass: list[str], pass_to_pass: list[str]) -> None:
    """Mirror the package ``tests/`` dir: test.sh, verifier/*, f2p/p2p, the feature module."""
    for rel, content in render_verifier_files().items():
        write_text_lf(payload / rel, content)
    write_text_lf(payload / feature_name, feature_code)
    write_text_lf(payload / "fail_to_pass.json", json.dumps(sorted(set(fail_to_pass)), indent=2))
    write_text_lf(payload / "pass_to_pass.json", json.dumps(sorted(set(pass_to_pass)), indent=2))


def _read_summary(log_dir: Path) -> tuple[VerifierSummary | None, str]:
    path = log_dir / "verifier_summary.json"
    if not path.is_file():
        return None, "verifier_summary.json missing (test.sh did not finish)"
    try:
        return VerifierSummary.model_validate(json.loads(path.read_text(encoding="utf-8"))), ""
    except (OSError, ValueError, ValidationError) as exc:
        return None, f"verifier_summary.json unreadable: {' '.join(str(exc).split())[:300]}"


def _log_tail(log_dir: Path, name: str = "pytest.log") -> str:
    path = log_dir / name
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[-LOG_TAIL_CHARS:]


def base_accepted(summary: VerifierSummary | None) -> bool:
    """``stage1_base`` acceptance = ``harbor_nop`` rule (TASK_INTERFACE §3)."""
    return (
        summary is not None
        and summary.status == "ok"
        and summary.p2p_passed == summary.p2p_total
        and summary.f2p_passed == 0
        and summary.reward == 0.0
    )


def oracle_accepted(summary: VerifierSummary | None) -> bool:
    """``stage1_oracle`` acceptance = ``harbor_oracle`` rule (TASK_INTERFACE §3)."""
    return summary is not None and summary.status == "ok" and summary.reward == 1.0


def _describe(label: str, summary: VerifierSummary | None, problem: str, log_dir: Path) -> str:
    lines = [f"[{label}]"]
    if summary is None:
        lines.append(problem or "no verifier summary")
    else:
        lines.append(
            f"status={summary.status} reward={summary.reward} "
            f"f2p={summary.f2p_passed}/{summary.f2p_total} "
            f"p2p={summary.p2p_passed}/{summary.p2p_total} exit={summary.pytest_exit_code}"
        )
        lines += [f"error: {e}" for e in summary.errors]
        if summary.f2p_not_passed:
            lines.append("fail_to_pass not passed: " + ", ".join(summary.f2p_not_passed[:10]))
        if summary.p2p_not_passed:
            lines.append("pass_to_pass not passed: " + ", ".join(summary.p2p_not_passed[:10]))
    tail = _log_tail(log_dir)
    if tail:
        lines.append("pytest.log (tail):\n" + tail)
    return "\n".join(lines)


def _truncate(text: str) -> str:
    if len(text) <= MAX_ERROR_SUMMARY_CHARS:
        return text
    half = MAX_ERROR_SUMMARY_CHARS // 2 - 20
    return text[:half] + "\n... [truncated] ...\n" + text[-half:]


def _run_verifier(*, image: str, worktree: Path, payload: Path, log_dir: Path,
                  name: str, fast_targets: list[str] | None) -> tuple[VerifierSummary | None, str]:
    if log_dir.exists():
        _rmtree(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    env: dict[str, str] = {}
    if fast_targets:
        env = {"FAST_MODE": "1", "PYTEST_TARGETS": " ".join(fast_targets)}
    spec = ContainerSpec(
        image=image,
        command=("bash", "/tests/test.sh"),
        mounts=(
            Mount(worktree, "/app"),
            Mount(payload, "/tests", readonly=True),
            Mount(log_dir, "/logs/verifier"),
        ),
        env=env,
        timeout_sec=get_settings().sandbox_timeout_sec,
        name=name,
    )
    result = _run_limited(spec)
    write_text_lf(log_dir / "container.log", f"exit={result.exit_code} timed_out="
                  f"{result.timed_out}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n"
                  f"{result.stderr}")
    if result.timed_out:
        return None, f"sandbox container timed out after {spec.timeout_sec:.0f}s (killed)"
    return _read_summary(log_dir)


def _collect_feature_ids(*, image: str, worktree: Path, feature_test: str,
                         log_dir: Path, name: str) -> tuple[list[str], str]:
    """``pytest --collect-only -q <feature module>`` inside the sandbox (never on the host)."""
    spec = ContainerSpec(
        image=image,
        command=("python", "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                 feature_test),
        mounts=(Mount(worktree, "/app"),),
        env=dict(VERIFIER_ENV),
        timeout_sec=get_settings().sandbox_timeout_sec,
        name=name,
    )
    result = _run_limited(spec)
    log_dir.mkdir(parents=True, exist_ok=True)
    write_text_lf(log_dir / "collect.log", f"exit={result.exit_code}\n{result.stdout}\n"
                  f"{result.stderr}")
    if result.timed_out:
        return [], "feature test collection timed out"
    prefix = feature_test + "::"
    ids = sorted({line.strip() for line in result.stdout.splitlines()
                  if line.strip().startswith(prefix)})
    if result.exit_code != 0:
        tail = (result.stdout + result.stderr)[-LOG_TAIL_CHARS:]
        return ids, f"feature test collection failed (exit {result.exit_code}):\n{tail}"
    return ids, ""


# --------------------------------------------------------------------------------------
# Public API (IMPLEMENTATION.md §4.4)
# --------------------------------------------------------------------------------------


def verify_in_worktree(
    task_id: str,
    attempt: int,
    candidate: CandidateFiles,
    baseline: BaselineResult,
    *,
    full_suite: bool,
) -> PrecheckResult:
    """Stage 1 for one candidate: collect f2p, oracle run, base run — all in the sandbox.

    Never raises on test failure or invalid candidates: the outcome is returned as data
    (``error_summary`` feeds the self-repair loop). Raises ``ConfigError`` for an invalid
    ``task_id``/``attempt`` and ``SandboxError``/``RepoStateError`` for infrastructure
    failures (Docker unavailable, missing mirror).
    """
    if len(task_id) > TASK_ID_MAX_LENGTH or not _TASK_ID_RE.fullmatch(task_id):
        raise ConfigError(f"invalid task_id {task_id!r}")
    if attempt < 1:
        raise ConfigError("attempt must be >= 1")
    started = time.monotonic()
    ctx = current_run_context()
    log_dir = Path(ctx.attempts_root) / task_id / "attempts" / f"a{attempt}"
    result = PrecheckResult(
        task_id=task_id,
        attempt=attempt,
        patch_applies=False,
        fail_to_pass=[],
        base_feature_failed=False,
        oracle_passed=False,
        full_suite=full_suite,
        log_dir=str(log_dir),
    )

    def finish(**updates: object) -> PrecheckResult:
        done = result.model_copy(update={**updates, "duration_sec": time.monotonic() - started})
        if done.error_summary:
            done = done.model_copy(update={"error_summary": _truncate(done.error_summary)})
        write_text_lf(log_dir / "precheck.json", done.model_dump_json(indent=2))
        return done

    issues = validate_candidate(candidate)
    if issues:
        return finish(error_summary="candidate rejected before execution:\n- "
                      + "\n- ".join(issues))

    base_commit = _require_sha(baseline.base_commit)
    mirror = require_mirror(default_mirror(), base_commit)
    image = ensure_sandbox_image(base_commit)
    worktree = add_worktree(mirror, worktree_path(ctx.run_id, task_id, attempt), base_commit)
    keep = True
    try:
        # 1. Apply whole-file edits and derive the patch with git diff (ADR-04).
        for rel, content in sorted(candidate.source_files.items()):
            write_text_lf(worktree / rel, content)
        _git(worktree, "add", "--intent-to-add", "--", "src/click")
        patch = _git(worktree, "diff", "--no-color", "--no-ext-diff", "--binary", "--",
                     "src/click").stdout
        _reset_sources(worktree)
        if not patch.strip():
            return finish(error_summary="candidate files are identical to base: empty patch")
        write_text_lf(log_dir / "solution.patch", patch)

        # 2. The patch must apply cleanly to a clean base checkout.
        patch_file = log_dir / "solution.patch"
        check = _git(worktree, "apply", "--check", "--whitespace=nowarn",
                     str(patch_file.resolve()), check=False)
        if check.returncode != 0:
            return finish(solution_patch=patch,
                          error_summary=f"solution.patch does not apply: {check.stderr[-1000:]}")
        _git(worktree, "apply", "--whitespace=nowarn", str(patch_file.resolve()))
        feature_name = PurePosixPath(candidate.feature_test_filename).name
        write_text_lf(worktree / candidate.feature_test_filename, candidate.feature_test_code)

        # 3. Collect fail_to_pass node IDs in the sandbox (never guessed, never on the host).
        f2p, problem = _collect_feature_ids(
            image=image, worktree=worktree, feature_test=candidate.feature_test_filename,
            log_dir=log_dir, name=_container_name(task_id, f"a{attempt}", "collect"),
        )
        if problem or not F2P_MIN <= len(f2p) <= F2P_MAX:
            msg = problem or f"collected {len(f2p)} feature tests, expected {F2P_MIN}-{F2P_MAX}"
            return finish(patch_applies=True, solution_patch=patch, fail_to_pass=f2p,
                          error_summary=msg)

        payload = log_dir / "tests_payload"
        if payload.exists():
            _rmtree(payload)
        _write_payload(payload, feature_name=feature_name,
                       feature_code=candidate.feature_test_code,
                       fail_to_pass=f2p, pass_to_pass=baseline.pass_to_pass)
        targets = None if full_suite else fast_mode_targets(
            candidate.feature_test_filename, list(candidate.source_files), worktree)

        # 4. Oracle run (patched worktree) -> expect reward 1.0.
        oracle_summary, oracle_problem = _run_verifier(
            image=image, worktree=worktree, payload=payload, log_dir=log_dir / "oracle",
            name=_container_name(task_id, f"a{attempt}", "oracle"), fast_targets=targets,
        )
        # 5. Base run (clean sources) -> expect all f2p fail and p2p green.
        _reset_sources(worktree)
        base_summary, base_problem = _run_verifier(
            image=image, worktree=worktree, payload=payload, log_dir=log_dir / "base",
            name=_container_name(task_id, f"a{attempt}", "base"), fast_targets=targets,
        )

        base_ok = base_accepted(base_summary)
        oracle_ok = oracle_accepted(oracle_summary)
        errors: list[str] = []
        if not oracle_ok:
            errors.append(_describe("oracle run (expected reward 1.0)", oracle_summary,
                                    oracle_problem, log_dir / "oracle"))
        if not base_ok:
            errors.append(_describe("base run (expected all feature tests to fail, "
                                    "regressions green)", base_summary, base_problem,
                                    log_dir / "base"))
        keep = not (base_ok and oracle_ok)
        return finish(
            patch_applies=True,
            solution_patch=patch,
            fail_to_pass=f2p,
            base_summary=base_summary,
            oracle_summary=oracle_summary,
            base_feature_failed=base_ok,
            oracle_passed=oracle_ok,
            error_summary="\n\n".join(errors),
        )
    except RepoStateError as exc:  # scratch git failure inside the worktree: data, not a crash
        return finish(error_summary=f"worktree operation failed: {exc}")
    finally:
        if not keep:
            remove_worktree(mirror, worktree)


def _reset_sources(worktree: Path) -> None:
    """Restore ``src/click`` to base inside a scratch worktree (never the project repo)."""
    _require_scratch(worktree)
    _git(worktree, "reset", "--quiet", "--hard")
    _git(worktree, "clean", "-fdq", "--", "src/click")


def collect_baseline(mirror: Path, base_commit: str, runs: int = 3) -> BaselineResult:
    """Run the clean suite ``runs`` times in the sandbox; keep tests passing in every run.

    Uses the same image, ``reward_plugin.py``, pytest flags and environment as
    ``tests/test.sh`` (``test.sh`` itself needs a feature module, which a baseline does not
    have). Skipped/xfailed and flaky tests are excluded; a test that never passes means the
    base commit is not 100% green and raises ``RepoStateError`` (problem statement §3.2).
    """
    base_commit = _require_sha(base_commit)
    if runs < 1:
        raise ConfigError("runs must be >= 1")
    started = time.monotonic()
    mirror = require_mirror(Path(mirror), base_commit)
    image = ensure_sandbox_image(base_commit)
    root = Path(get_settings().cache_dir) / "baseline" / base_commit[:12]
    worktree = add_worktree(mirror, root / "worktree", base_commit)
    payload = root / "payload"
    if payload.exists():
        _rmtree(payload)
    for rel, content in render_verifier_files().items():
        write_text_lf(payload / rel, content)

    outcomes: list[dict[str, str]] = []
    try:
        for n in range(1, runs + 1):
            log_dir = root / f"run{n}"
            if log_dir.exists():
                _rmtree(log_dir)
            log_dir.mkdir(parents=True)
            env = {**VERIFIER_ENV, "PYTHONPATH": "/tests/verifier",
                   "VERIFIER_LOG_DIR": "/logs/verifier"}
            spec = ContainerSpec(
                image=image,
                command=("python", "-m", "pytest", "tests", "-p", "reward_plugin", "-p",
                         "no:cacheprovider", "--continue-on-collection-errors", "-q"),
                mounts=(Mount(worktree, "/app"), Mount(payload, "/tests", readonly=True),
                        Mount(log_dir, "/logs/verifier")),
                env=env,
                timeout_sec=get_settings().sandbox_timeout_sec,
                name=_container_name("baseline", base_commit[:12], f"r{n}"),
            )
            result = _run_limited(spec)
            write_text_lf(log_dir / "pytest.log", result.stdout + "\n" + result.stderr)
            if result.timed_out:
                raise SandboxError(f"baseline run {n} timed out after {spec.timeout_sec:.0f}s")
            if result.exit_code not in (0, 1):
                raise SandboxError(f"baseline run {n}: pytest exit code {result.exit_code}: "
                                   f"{(result.stdout + result.stderr)[-LOG_TAIL_CHARS:]}")
            outcomes.append(_load_results(log_dir / "test_results.json", n))
    finally:
        remove_worktree(mirror, worktree)

    stable, excluded = aggregate_baseline(outcomes)
    failed = sorted(n for n, why in excluded.items() if why == "failed")
    if failed:
        raise RepoStateError(
            f"base commit {base_commit[:12]} is not 100% green: {len(failed)} failing test(s)",
            issues=failed[:50],
        )
    if not stable:
        raise RepoStateError("baseline produced no passing tests")
    return BaselineResult(base_commit=base_commit, pass_to_pass=stable, excluded=excluded,
                          runs=runs, duration_sec=round(time.monotonic() - started, 3))


def _load_results(path: Path, n: int) -> dict[str, str]:
    if not path.is_file():
        raise SandboxError(f"baseline run {n}: test_results.json missing")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        results = data["results"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SandboxError(f"baseline run {n}: unreadable test_results.json ({exc})") from None
    if not isinstance(results, dict):
        raise SandboxError(f"baseline run {n}: test_results.json has no results mapping")
    return {str(k): str(v) for k, v in results.items()}


def aggregate_baseline(outcomes: list[dict[str, str]]) -> tuple[list[str], dict[str, str]]:
    """Return (stable passes, excluded nodeid -> skipped|flaky|failed) — ADR-09."""
    nodeids = sorted(set().union(*outcomes)) if outcomes else []
    stable: list[str] = []
    excluded: dict[str, str] = {}
    for nodeid in nodeids:
        seen = [run.get(nodeid, "missing") for run in outcomes]
        if all(s == "passed" for s in seen):
            stable.append(nodeid)
        elif any(s == "skipped" for s in seen) and not any(s in ("failed", "error") for s in seen):
            excluded[nodeid] = "skipped"
        elif any(s == "passed" for s in seen):
            excluded[nodeid] = "flaky"
        else:
            excluded[nodeid] = "failed"
    return stable, excluded


__all__ = [
    "ContainerResult",
    "ContainerSpec",
    "Mount",
    "RunContext",
    "add_worktree",
    "aggregate_baseline",
    "base_accepted",
    "build_docker_run_argv",
    "cleanup_run",
    "clear_run_context",
    "collect_baseline",
    "current_run_context",
    "default_mirror",
    "docker_available",
    "ensure_sandbox_image",
    "fast_mode_targets",
    "image_tag",
    "oracle_accepted",
    "prune_worktrees",
    "remove_worktree",
    "require_mirror",
    "run_container",
    "run_context",
    "set_run_context",
    "validate_candidate",
    "verify_in_worktree",
    "worktree_path",
]
