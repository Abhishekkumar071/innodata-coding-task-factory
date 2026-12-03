"""Stage 2 Harbor gate: run ``harbor run`` (nop / oracle / mutant) and collect evidence.

Contracts: docs/IMPLEMENTATION.md §4.4, docs/TASK_INTERFACE.md §3 and §5, ADR-11/12.

Observed Harbor 0.25.0 output layout under ``-o <out_dir>`` (Gate 1, 28 Nov):

    <out_dir>/<YYYY-MM-DD__HH-MM-SS>/       job: result.json, config.json, job.log, lock.json
        <task_name>__<suffix>/              trial: result.json, trial.log, config.json, ...
            verifier/                       copied from /logs/verifier: reward.txt,
                                            verifier_summary.json, test_results.json,
                                            pytest.log, test-stdout.txt

Acceptance is computed from ``verifier_summary.json`` plus the trial ``exception_info``,
never from ``reward.txt`` alone.
"""

from __future__ import annotations

import json
import logging
import math
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from task_factory.config import get_settings
from task_factory.errors import ConfigError, HarborError
from task_factory.harbor_writer import write_text_lf
from task_factory.schemas import (
    TASK_ID_MAX_LENGTH,
    TASK_ID_PATTERN,
    FeatureBlueprint,
    RunResult,
    TaskStatus,
    ValidationMode,
    ValidationOutcome,
    VerifierSummary,
)

logger = logging.getLogger("task_factory.harbor_runner")

SUPPORTED_HARBOR_PREFIX = "0.25."
RUN_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
MUTANT_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"
HARBOR_AGENT_FOR_MODE: dict[str, str] = {
    "harbor_nop": "nop",
    "harbor_oracle": "oracle",
    "mutant": "oracle",  # mutant packages ship the broken patch as solution/solution.patch
}
VALIDATE_TASK_MODES = ("harbor_nop", "harbor_oracle")
VERIFIER_EVIDENCE_FILES = (
    "reward.txt",
    "verifier_summary.json",
    "test_results.json",
    "pytest.log",
    "test-stdout.txt",
)
VERSION_TIMEOUT_SEC = 60
PROBE_TIMEOUT_SEC = 20
CLI_LOG_MAX_CHARS = 200_000
REJECTED_STATUSES = {TaskStatus.REJECTED, TaskStatus.PRECHECK_FAILED, TaskStatus.HARBOR_FAILED}


# --------------------------------------------------------------------------------------
# Validation of identifiers and paths
# --------------------------------------------------------------------------------------


def _require_task_id(task_id: str) -> str:
    if len(task_id) > TASK_ID_MAX_LENGTH or not re.fullmatch(TASK_ID_PATTERN, task_id):
        raise ConfigError(f"invalid task_id {task_id!r} (expected {TASK_ID_PATTERN})")
    return task_id


def _require_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not re.fullmatch(RUN_ID_PATTERN, run_id) or ".." in run_id:
        raise ConfigError(f"invalid run_id {run_id!r} (expected {RUN_ID_PATTERN}, no '..')")
    return run_id


def _require_mutant_id(mutant_id: str | None) -> str:
    if mutant_id is None or not re.fullmatch(MUTANT_ID_PATTERN, mutant_id):
        raise ConfigError(f"invalid mutant_id {mutant_id!r} (expected {MUTANT_ID_PATTERN})")
    return mutant_id


def evidence_folder_name(mode: ValidationMode, mutant_id: str | None = None) -> str:
    """Folder name used under harbor_runs/ and validation_evidence/ for a mode."""
    if mode == "mutant":
        return f"mutant_{_require_mutant_id(mutant_id)}"
    if mode not in HARBOR_AGENT_FOR_MODE:
        raise ConfigError(f"mode {mode!r} is not a Harbor mode")
    return mode


def _reset_dir(path: Path, *, root: Path) -> Path:
    """Delete and recreate ``path``; refuses anything that is not strictly inside ``root``."""
    resolved, resolved_root = path.resolve(), root.resolve()
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise ConfigError(f"refusing to reset {path} outside {root}")
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


# --------------------------------------------------------------------------------------
# Harbor CLI checks and concurrency gate
# --------------------------------------------------------------------------------------

_version_cache: dict[str, str] = {}
_version_lock = threading.Lock()


def check_harbor() -> str:
    """Return the Harbor version; raise ``HarborError`` if missing or not ``0.25.*``."""
    harbor_bin = get_settings().harbor_bin
    with _version_lock:
        if harbor_bin in _version_cache:
            return _version_cache[harbor_bin]
        try:
            proc = subprocess.run(
                [harbor_bin, "--version"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=VERSION_TIMEOUT_SEC,
                check=False,
            )
        except FileNotFoundError as exc:
            raise HarborError(
                f"Harbor CLI not found ({harbor_bin!r}); install harbor==0.25.* (Python >= 3.12 "
                "tool env) and set HARBOR_BIN"
            ) from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HarborError(f"cannot run {harbor_bin!r} --version: {exc}") from exc
        if proc.returncode != 0:
            raise HarborError(f"{harbor_bin!r} --version exited {proc.returncode}")
        match = re.search(r"\b(\d+\.\d+\.\d+\S*)", proc.stdout or "")
        if not match:
            raise HarborError(f"cannot parse Harbor version from {proc.stdout.strip()!r}")
        version = match.group(1)
        if not version.startswith(SUPPORTED_HARBOR_PREFIX):
            raise HarborError(f"Harbor {version} is not supported; need {SUPPORTED_HARBOR_PREFIX}x")
        _version_cache[harbor_bin] = version
        return version


class HarborGate:
    """Bounded parallelism with a warm-first rule (architecture.md §6/§9).

    The very first Harbor invocation in this process runs alone (it builds/warms the shared
    task image); afterwards up to ``max_parallel`` invocations run concurrently.
    """

    def __init__(self, max_parallel: int) -> None:
        self.max_parallel = max_parallel
        self._semaphore = threading.BoundedSemaphore(max_parallel)
        self._warm_lock = threading.Lock()
        self._warmed = threading.Event()

    @property
    def warmed(self) -> bool:
        return self._warmed.is_set()

    @contextmanager
    def slot(self) -> Iterator[None]:
        if not self._warmed.is_set():
            with self._warm_lock:
                if not self._warmed.is_set():
                    with self._semaphore:
                        try:
                            yield
                        finally:
                            self._warmed.set()  # set even on failure so callers never deadlock
                    return
        with self._semaphore:
            yield


_gate: HarborGate | None = None
_gate_lock = threading.Lock()


def get_harbor_gate() -> HarborGate:
    global _gate
    with _gate_lock:
        if _gate is None:
            _gate = HarborGate(get_settings().harbor_max_parallel)
        return _gate


def reset_harbor_state() -> None:
    """Forget the cached Harbor version and concurrency gate (tests, settings changes)."""
    global _gate
    with _gate_lock:
        _gate = None
    with _version_lock:
        _version_cache.clear()


# --------------------------------------------------------------------------------------
# Output discovery, parsing and evidence copy
# --------------------------------------------------------------------------------------


def _find_trial_dir(out_dir: Path, task_name: str) -> tuple[Path | None, Path | None, str | None]:
    """Return (job_dir, trial_dir, error) for exactly one job and one trial of ``task_name``."""
    jobs = sorted(d for d in out_dir.iterdir() if d.is_dir()) if out_dir.is_dir() else []
    if len(jobs) != 1:
        return None, None, f"expected exactly 1 Harbor job dir in {out_dir}, found {len(jobs)}"
    job = jobs[0]
    trials = sorted(
        d
        for d in job.iterdir()
        if d.is_dir() and d.name.startswith(f"{task_name}__") and (d / "result.json").is_file()
    )
    if len(trials) != 1:
        found = len(trials)
        return job, None, f"expected exactly 1 trial dir for {task_name!r} in {job}, found {found}"
    return job, trials[0], None


def _read_json(path: Path) -> object | None:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _read_reward(path: Path) -> float | None:
    try:
        return float(path.read_text(encoding="utf-8").strip())
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _copy_evidence(src: Path, dest: Path) -> bool:
    """Copy a text artifact as UTF-8 LF (binary-safe fallback). Returns True if copied."""
    if not src.is_file():
        return False
    data = src.read_bytes()
    try:
        write_text_lf(dest, data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return True


def _write_cli_log(
    evidence_dir: Path, cmd: list[str], exit_code: object, stdout: str, stderr: str
) -> None:
    def clip(text: str) -> str:
        return text if len(text) <= CLI_LOG_MAX_CHARS else text[-CLI_LOG_MAX_CHARS:]

    write_text_lf(
        evidence_dir / "harbor_cli.log",
        f"$ {' '.join(cmd)}\nexit_code: {exit_code}\n\n--- stdout ---\n{clip(stdout or '')}\n"
        f"--- stderr ---\n{clip(stderr or '')}\n",
    )


def _harbor_trial_reward(trial_result: dict) -> tuple[float | None, str | None]:
    """Strictly read ``verifier_result.rewards.reward`` from a Harbor trial ``result.json``.

    Returns ``(reward, None)`` for a finite number, else ``(None, error)``. Missing or
    non-dict ``verifier_result``/``rewards``, a missing/``null`` reward, booleans, non-numeric
    values and non-finite numbers (``NaN`` would slip past a tolerance comparison) are errors.
    """
    verifier_result = trial_result.get("verifier_result")
    if not isinstance(verifier_result, dict):
        return None, (
            "trial result.json 'verifier_result' is missing or not an object "
            f"(got {type(verifier_result).__name__})"
        )
    rewards = verifier_result.get("rewards")
    if not isinstance(rewards, dict) or "reward" not in rewards:
        return None, "trial result.json 'verifier_result.rewards.reward' is missing"
    raw = rewards["reward"]
    if raw is None or isinstance(raw, bool):
        return None, f"trial result.json 'verifier_result.rewards.reward' is invalid: {raw!r}"
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None, (
            f"trial result.json 'verifier_result.rewards.reward' is not numeric: {str(raw)[:50]!r}"
        )
    if not math.isfinite(value):
        return None, f"trial result.json 'verifier_result.rewards.reward' is not finite: {raw!r}"
    return value, None


def _list_len(path: Path) -> int:
    value = _read_json(path)
    return len(value) if isinstance(value, list) else 0


def is_accepted(
    mode: ValidationMode, summary: VerifierSummary | None, exception_free: bool
) -> bool:
    """Acceptance rule (ADR-11, TASK_INTERFACE §3), computed from the verifier breakdown."""
    if summary is None or summary.status != "ok" or not exception_free:
        return False
    if mode == "harbor_nop":
        return (
            summary.reward == 0.0
            and summary.f2p_passed == 0
            and summary.p2p_passed == summary.p2p_total
        )
    if mode == "harbor_oracle":
        return (
            summary.reward == 1.0
            and summary.f2p_passed == summary.f2p_total
            and summary.p2p_passed == summary.p2p_total
        )
    if mode == "mutant":
        return summary.reward < 1.0
    return False


# --------------------------------------------------------------------------------------
# Single Harbor invocation
# --------------------------------------------------------------------------------------


def run_single_harbor(
    task_dir: Path,
    *,
    mode: ValidationMode,
    out_dir: Path,
    evidence_dir: Path,
    mutant_id: str | None = None,
    task_id: str | None = None,
) -> ValidationOutcome:
    """Run one ``harbor run`` and return its ``ValidationOutcome``.

    ``task_dir``'s directory name must equal the task_id (also for mutant copies, e.g.
    ``.cache/mutants/<task_id>/<mutant_id>/<task_id>/``). ``out_dir`` must be empty or absent.
    Raises ``HarborError`` only when the CLI cannot be launched; every other failure is
    returned as ``reward=None`` / ``status="error"`` / ``accepted=False``.
    """
    settings = get_settings()
    task_dir = Path(task_dir)
    task_name = _require_task_id(task_dir.name)
    task_id = _require_task_id(task_id or task_name)
    if mode == "mutant":
        _require_mutant_id(mutant_id)
    elif mutant_id is not None:
        raise ConfigError("mutant_id is only valid with mode='mutant'")
    agent = HARBOR_AGENT_FOR_MODE.get(mode)
    if agent is None:
        raise ConfigError(f"mode {mode!r} is not a Harbor mode")
    if not task_dir.is_dir():
        raise ConfigError(f"task directory not found: {task_dir}")
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ConfigError(f"Harbor output dir must be empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        settings.harbor_bin, "run",
        "-p", str(task_dir.resolve()),
        "-a", agent,
        "-k", "1",
        "-o", str(out_dir.resolve()),
        "--no-delete", "-y", "-q",
    ]
    errors: list[str] = []
    exit_code: int | None = None
    started = time.monotonic()
    logger.info("harbor run %s mode=%s -> %s", task_id, mode, out_dir)
    with get_harbor_gate().slot():
        try:
            proc = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=settings.harbor_timeout_sec,
                check=False,
            )
        except FileNotFoundError as exc:
            raise HarborError(f"Harbor CLI not found ({settings.harbor_bin!r})") from exc
        except subprocess.TimeoutExpired as exc:
            duration = time.monotonic() - started
            out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            errors.append(f"harbor run timed out after {settings.harbor_timeout_sec:.0f}s")
            _write_cli_log(evidence_dir, cmd, "timeout", out, err)
            proc = None
        except OSError as exc:
            raise HarborError(f"cannot launch Harbor CLI: {exc}") from exc
    if proc is not None:
        duration = time.monotonic() - started
        exit_code = proc.returncode
        _write_cli_log(evidence_dir, cmd, exit_code, proc.stdout, proc.stderr)
        if exit_code != 0:
            errors.append(f"harbor run exited {exit_code}")

    summary: VerifierSummary | None = None
    reward: float | None = None
    exception_free = False
    job_dir = trial_dir = None
    if proc is not None:
        job_dir, trial_dir, discovery_error = _find_trial_dir(out_dir, task_name)
        if discovery_error:
            errors.append(discovery_error)
    if trial_dir is not None and job_dir is not None:
        verifier = trial_dir / "verifier"
        for name in VERIFIER_EVIDENCE_FILES:
            _copy_evidence(verifier / name, evidence_dir / name)
        _copy_evidence(trial_dir / "trial.log", evidence_dir / "trial.log")
        _copy_evidence(trial_dir / "result.json", evidence_dir / "trial_result.json")
        _copy_evidence(job_dir / "result.json", evidence_dir / "job_result.json")
        _copy_evidence(job_dir / "job.log", evidence_dir / "job.log")

        trial_result = _read_json(trial_dir / "result.json")
        if not isinstance(trial_result, dict):
            errors.append("trial result.json missing or invalid")
        elif "exception_info" not in trial_result:
            errors.append("trial result.json missing 'exception_info' field")
        elif trial_result["exception_info"] is not None:
            errors.append(f"Harbor trial exception: {str(trial_result['exception_info'])[:500]}")
        else:
            exception_free = True

        raw_summary = _read_json(verifier / "verifier_summary.json")
        if raw_summary is None:
            errors.append("verifier_summary.json missing or invalid (container crash?)")
        else:
            try:
                summary = VerifierSummary.model_validate(raw_summary)
            except ValidationError:
                errors.append("verifier_summary.json does not match the VerifierSummary schema")
        if summary is not None:
            reward = summary.reward
            errors.extend(f"verifier: {e}" for e in summary.errors)
            file_reward = _read_reward(verifier / "reward.txt")
            if file_reward is None or abs(file_reward - summary.reward) > 1e-9:
                errors.append(f"reward.txt ({file_reward}) != verifier_summary reward ({reward})")
            if isinstance(trial_result, dict):
                harbor_reward, reward_error = _harbor_trial_reward(trial_result)
                if reward_error:
                    errors.append(reward_error)
                elif harbor_reward is not None and abs(harbor_reward - summary.reward) > 1e-9:
                    errors.append(f"Harbor reward ({harbor_reward}) != verifier_summary ({reward})")

    status = "ok" if summary is not None and summary.status == "ok" and not errors else "error"
    accepted = status == "ok" and is_accepted(mode, summary, exception_free)
    if summary is not None:
        counts = (summary.f2p_passed, summary.f2p_total, summary.p2p_passed, summary.p2p_total)
    else:
        counts = (
            0,
            _list_len(task_dir / "tests" / "fail_to_pass.json"),
            0,
            _list_len(task_dir / "tests" / "pass_to_pass.json"),
        )
    log_path = next(
        (p for p in (evidence_dir / "pytest.log", evidence_dir / "trial.log") if p.is_file()),
        evidence_dir,
    )
    outcome = ValidationOutcome(
        task_id=task_id,
        mode=mode,
        reward=reward,
        passed_feature=counts[0],
        total_feature=counts[1],
        passed_regression=counts[2],
        total_regression=counts[3],
        duration_sec=round(duration, 3),
        log_path=log_path.as_posix(),
        accepted=accepted,
        status=status,
        mutant_id=mutant_id,
    )
    write_text_lf(
        evidence_dir / "outcome.json",
        json.dumps(
            {
                **outcome.model_dump(mode="json"),
                "errors": errors,
                "harbor_exit_code": exit_code,
                "harbor_job_dir": job_dir.as_posix() if job_dir else None,
                "harbor_trial_dir": trial_dir.as_posix() if trial_dir else None,
            },
            indent=2,
        ),
    )
    level = logging.INFO if accepted else logging.WARNING
    logger.log(level, "harbor %s %s: reward=%s accepted=%s errors=%s",
               task_id, mode, reward, accepted, errors)
    return outcome


def validate_task(
    task_dir: Path,
    run_id: str,
    modes: tuple[ValidationMode, ...] = ("harbor_nop", "harbor_oracle"),
) -> list[ValidationOutcome]:
    """Run Harbor ``nop`` and/or ``oracle`` for one task package.

    Output:   ``<artifacts>/harbor_runs/<run_id>/<task_id>/<mode>/`` (reset per call)
    Evidence: ``<artifacts>/validation_evidence/<task_id>/<mode>/`` (reset per call)
    """
    task_dir = Path(task_dir)
    task_id = _require_task_id(task_dir.name)
    _require_run_id(run_id)
    if not modes:
        raise ConfigError("at least one mode is required")
    for mode in modes:
        if mode not in VALIDATE_TASK_MODES:
            raise ConfigError(
                f"validate_task supports {VALIDATE_TASK_MODES}; got {mode!r} "
                "(mutants go through mutation_tester / run_single_harbor)"
            )
    if not task_dir.is_dir():
        raise ConfigError(f"task directory not found: {task_dir}")
    check_harbor()

    settings = get_settings()
    runs_root = settings.artifacts_dir / "harbor_runs"
    evidence_root = settings.artifacts_dir / "validation_evidence"
    outcomes: list[ValidationOutcome] = []
    for mode in dict.fromkeys(modes):  # de-duplicate, keep order
        folder = evidence_folder_name(mode)
        out_dir = _reset_dir(runs_root / run_id / task_id / folder, root=runs_root)
        evidence_dir = _reset_dir(evidence_root / task_id / folder, root=evidence_root)
        outcomes.append(
            run_single_harbor(task_dir, mode=mode, out_dir=out_dir, evidence_dir=evidence_dir)
        )
    return outcomes


# --------------------------------------------------------------------------------------
# Evidence summary
# --------------------------------------------------------------------------------------


def _probe(cmd: list[str]) -> str | None:
    """Best-effort command output (first line); never raises."""
    try:
        proc = subprocess.run(
            cmd, shell=False, capture_output=True, text=True, timeout=PROBE_TIMEOUT_SEC, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return proc.stdout.strip().splitlines()[0]


def _latest(validations: list[ValidationOutcome], mode: str) -> ValidationOutcome | None:
    matches = [v for v in validations if v.mode == mode]
    return matches[-1] if matches else None


def _fmt_reward(outcome: ValidationOutcome | None) -> str:
    if outcome is None:
        return "—"
    value = "null" if outcome.reward is None else f"{outcome.reward:.4g}"
    if "." not in value and value != "null":
        value += ".0"
    return f"`{value}` {'✓' if outcome.accepted else '✗'}"


def _md_cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def write_evidence_summary(result: RunResult, *,
                           blueprints: Sequence[FeatureBlueprint] | None = None) -> Path:
    """Write ``summary.json``, ``summary.md`` and ``environment.json``; return summary.json.

    With ``blueprints`` (the run's accepted blueprints), ``diversity.json`` is written too.
    """
    settings = get_settings()
    evidence_root = settings.artifacts_dir / "validation_evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)

    tasks_out: list[dict] = []
    mode_durations: Counter[str] = Counter()
    for task in result.tasks:
        for v in task.validations:
            mode_durations[v.mode] += v.duration_sec
        nop = _latest(task.validations, "harbor_nop")
        oracle = _latest(task.validations, "harbor_oracle")
        mutants = [v for v in task.validations if v.mode == "mutant"]
        ref = oracle or nop
        tasks_out.append(
            {
                "task_id": task.task_id,
                "axis": task.axis,
                "title": task.title,
                "difficulty": task.difficulty,
                "status": task.status.value,
                "reject_reason": task.reject_reason,
                "repair_attempts": task.repair_attempts,
                "target_files": task.target_files,
                "package_path": task.package_path,
                "nop_reward": nop.reward if nop else None,
                "nop_accepted": nop.accepted if nop else False,
                "oracle_reward": oracle.reward if oracle else None,
                "oracle_accepted": oracle.accepted if oracle else False,
                "f2p_total": ref.total_feature if ref else None,
                "p2p_total": ref.total_regression if ref else None,
                "mutant_killed": sum(1 for m in mutants if m.accepted),
                "mutant_total": len(mutants),
            }
        )

    statuses = Counter(t.status.value for t in result.tasks)
    reasons = Counter(t.reject_reason for t in result.tasks if t.reject_reason)
    counts = {
        "proposed": len(result.tasks),
        "accepted": statuses.get(TaskStatus.HARBOR_PASSED.value, 0),
        "rejected": sum(1 for t in result.tasks if t.status in REJECTED_STATUSES),
        "by_status": dict(sorted(statuses.items())),
        "rejected_by_reason": dict(sorted(reasons.items())),
    }
    durations = {
        "run_wall_clock": round((result.finished_at - result.started_at).total_seconds(), 3),
        "by_mode": {mode: round(sec, 3) for mode, sec in sorted(mode_durations.items())},
    }
    summary = {
        "schema_version": 1,
        "run_id": result.run_id,
        "status": result.status,
        "started_at": result.started_at.isoformat(),
        "finished_at": result.finished_at.isoformat(),
        "config": result.config.model_dump(mode="json"),
        "counts": counts,
        "durations_sec": durations,
        "tasks": tasks_out,
    }
    summary_path = evidence_root / "summary.json"
    write_text_lf(summary_path, json.dumps(summary, indent=2, ensure_ascii=False))

    lines = [
        "# Validation Evidence Summary",
        "",
        f"- **Run:** `{result.run_id}` ({result.status})",
        f"- **Repository:** `{result.config.repo}` @ `{result.config.base_commit}` "
        f"(tag `{settings.click_release_tag}`)",
        f"- **Tasks:** {counts['proposed']} proposed · {counts['accepted']} accepted · "
        f"{counts['rejected']} rejected",
        f"- **Wall clock:** {durations['run_wall_clock']:.1f}s",
        "",
        "| Task ID | Axis | `fail_to_pass` Count | `pass_to_pass` Count | Repair Retries "
        "| Harbor `nop` Reward | Harbor `oracle` Reward | Mutants Killed |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for t, task in zip(tasks_out, result.tasks, strict=True):
        mutants = f"{t['mutant_killed']}/{t['mutant_total']}" if t["mutant_total"] else "—"
        lines.append(
            f"| `{_md_cell(t['task_id'])}` | {_md_cell(t['axis'])} | "
            f"{t['f2p_total'] if t['f2p_total'] is not None else '—'} | "
            f"{t['p2p_total'] if t['p2p_total'] is not None else '—'} | {t['repair_attempts']} | "
            f"{_fmt_reward(_latest(task.validations, 'harbor_nop'))} | "
            f"{_fmt_reward(_latest(task.validations, 'harbor_oracle'))} | {mutants} |"
        )
    if counts["rejected_by_reason"]:
        lines += ["", "## Rejections", ""]
        lines += [f"- {_md_cell(r)}: {n}" for r, n in counts["rejected_by_reason"].items()]
    lines += ["", "✓ = accepted per TASK_INTERFACE §3 (ADR-11); ✗ = not accepted.", ""]
    write_text_lf(evidence_root / "summary.md", "\n".join(lines))

    fallback_on = settings.llm_fallback_enabled
    environment = {  # never include API keys or any field containing "key"
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python_version": sys.version.split()[0],
        "docker_version": _probe(["docker", "version", "--format", "{{.Server.Version}}"]),
        "harbor_version": _probe([settings.harbor_bin, "--version"]),
        "sandbox_image": settings.sandbox_image,
        "factory_git_sha": _probe(["git", "rev-parse", "HEAD"]),
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
        "llm_mode": settings.llm_mode,
        "llm_fallback_enabled": fallback_on,
        "llm_fallback_provider": settings.llm_fallback_provider if fallback_on else None,
        "llm_fallback_model": settings.llm_fallback_model if fallback_on else None,
        "click_release_tag": settings.click_release_tag,
        "click_base_commit": settings.click_base_commit,
        "pytest_pin": settings.pytest_pin,
    }
    write_text_lf(evidence_root / "environment.json", json.dumps(environment, indent=2))
    if blueprints is not None:
        write_diversity_report(blueprints, evidence_root / "diversity.json")
    logger.info("wrote evidence summary %s", summary_path)
    return summary_path


def write_diversity_report(blueprints: Sequence[FeatureBlueprint],
                           out_path: Path | None = None) -> Path:
    """Persist ``variation_engine.diversity_report()`` as ``diversity.json`` (UTF-8, LF).

    Default location: ``<ARTIFACTS_DIR>/validation_evidence/diversity.json``.
    """
    from task_factory.variation_engine import diversity_report  # lazy: AI-side module

    path = out_path or (get_settings().artifacts_dir / "validation_evidence" / "diversity.json")
    report = diversity_report(list(blueprints))
    write_text_lf(path, json.dumps(report, indent=2, ensure_ascii=False))
    logger.info("wrote diversity report %s (ok=%s)", path, report.get("ok"))
    return path


__all__ = [
    "HarborGate",
    "check_harbor",
    "evidence_folder_name",
    "get_harbor_gate",
    "is_accepted",
    "reset_harbor_state",
    "run_single_harbor",
    "validate_task",
    "write_diversity_report",
    "write_evidence_summary",
]
