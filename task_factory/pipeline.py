"""The single orchestrator shared by the CLI and the backend (ADR-06).

Owner: Mrityunjay Pandey. Contracts: ``docs/IMPLEMENTATION.md`` §4.4, ``docs/architecture.md``
§4 (stages, over-generation), §8 (run state, checkpoint/resume), §9 (one active run), §10
(error taxonomy).

Stage order: analyze -> baseline -> ideate -> synthesize (Stage 1 runs inside the synthesizer's
self-repair loop via ``sandbox_precheck.verify_in_worktree``) -> package -> harbor_nop /
harbor_oracle -> mutate (P1, opt-in) -> evidence.

Dependencies owned by other members are imported lazily, so this module imports cleanly even
before they land; a run fails fast (``DependencyUnavailable``) if a required one is missing.

Run state lives in ``<ARTIFACTS_DIR>/runs/<run_id>/``:
``run.json``, ``events.jsonl`` (append-only, SSE source), ``baseline.json``,
``blueprints.json``, ``result.json`` and ``tasks/<task_id>/{state,blueprint,synthesized}.json``.
"""

from __future__ import annotations

import ctypes
import importlib
import inspect
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from pydantic import ValidationError

from task_factory import sandbox_precheck
from task_factory.config import get_settings
from task_factory.errors import ConfigError, FactoryError, NotFound, RunConflict
from task_factory.harbor_writer import write_text_lf
from task_factory.schemas import (
    TASK_ID_MAX_LENGTH,
    TASK_ID_PATTERN,
    BaselineResult,
    EventLevel,
    FeatureBlueprint,
    PipelineStage,
    RejectedBlueprint,
    RunConfig,
    RunEvent,
    RunResult,
    SynthesizedTask,
    TaskRecord,
    TaskStatus,
    ValidationOutcome,
)

logger = logging.getLogger("task_factory.pipeline")

RUN_ID_PATTERN = r"^run_\d{8}_\d{6}$"
RUN_ID_RE = re.compile(RUN_ID_PATTERN)
TASK_ID_RE = re.compile(TASK_ID_PATTERN)
LOCK_FILENAME = "run.lock"
TERMINAL_MESSAGES = ("completed", "failed")
HARBOR_MODES = ("harbor_nop", "harbor_oracle")

# Statuses after which a task is not processed again on --resume.
FINAL_STATUSES = frozenset(
    {TaskStatus.REJECTED, TaskStatus.PRECHECK_FAILED, TaskStatus.HARBOR_PASSED,
     TaskStatus.HARBOR_FAILED}
)

EventCallback = Callable[[RunEvent], None]


class DependencyUnavailable(FactoryError):
    """A module owned by another team member is not available yet (HTTP 500)."""


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def new_run_id(now: datetime | None = None) -> str:
    """``run_YYYYMMDD_HHMMSS``; bumps the second if that run directory already exists."""
    moment = (now or _now()).replace(microsecond=0)
    runs_root = runs_dir()
    while True:
        run_id = moment.strftime("run_%Y%m%d_%H%M%S")
        if not (runs_root / run_id).exists():
            return run_id
        moment = moment.fromtimestamp(moment.timestamp() + 1, tz=moment.tzinfo)


def require_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ConfigError(f"invalid run_id {run_id!r} (expected run_YYYYMMDD_HHMMSS)")
    return run_id


def require_task_id(task_id: str) -> str:
    if (not isinstance(task_id, str) or len(task_id) > TASK_ID_MAX_LENGTH
            or not TASK_ID_RE.fullmatch(task_id)):
        raise ConfigError(f"invalid task_id {task_id!r}")
    return task_id


def runs_dir() -> Path:
    return Path(get_settings().artifacts_dir) / "runs"


def run_dir_for(run_id: str) -> Path:
    return runs_dir() / require_run_id(run_id)


def default_tasks_dir() -> Path:
    return Path(get_settings().artifacts_dir) / "tasks"


def _write_json(path: Path, payload: Any) -> None:
    write_text_lf(path, json.dumps(payload, indent=2, sort_keys=True, default=str))


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _dep(name: str) -> ModuleType:
    """Import ``task_factory.<name>`` lazily (modules owned by other members)."""
    module = f"task_factory.{name}"
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name == module:
            raise DependencyUnavailable(f"{module} is not available yet") from None
        raise


def missing_dependencies(cfg: RunConfig) -> list[str]:
    """Required modules for this run configuration that cannot be imported."""
    names = ["repo_analyzer", "llm_client", "variation_engine", "synthesizer"]
    if cfg.run_harbor:
        names.append("harbor_runner")
    missing = []
    for name in names:
        try:
            _dep(name)
        except DependencyUnavailable:
            missing.append(f"task_factory.{name}")
    return missing


def _factory_git_sha() -> str | None:
    """Read-only ``git rev-parse HEAD`` of the factory repo (recorded in run.json)."""
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=10, shell=False, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else None


# --------------------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------------------


def events_path(run_id: str) -> Path:
    return run_dir_for(run_id) / "events.jsonl"


def read_events(path: Path, after_seq: int = 0) -> list[RunEvent]:
    """Parse ``events.jsonl``; a torn last line (writer mid-append) is ignored."""
    if not path.is_file():
        return []
    events: list[RunEvent] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = RunEvent.model_validate_json(line)
        except ValidationError:
            continue
        if event.seq > after_seq:
            events.append(event)
    return events


def is_terminal_event(event: RunEvent) -> bool:
    return event.stage == "run" and event.task_id is None and event.message in TERMINAL_MESSAGES


class EventSink:
    """Thread-safe, append-only event log with a monotonically increasing ``seq``."""

    def __init__(self, run_id: str, path: Path, on_event: EventCallback | None = None) -> None:
        self.run_id = run_id
        self.path = path
        self._on_event = on_event
        self._lock = threading.Lock()
        existing = read_events(path)
        self._seq = existing[-1].seq if existing else 0

    def emit(self, stage: PipelineStage, message: str, *, task_id: str | None = None,
             level: EventLevel = "info", data: dict | None = None) -> RunEvent:
        with self._lock:
            self._seq += 1
            event = RunEvent(seq=self._seq, run_id=self.run_id, stage=stage, task_id=task_id,
                             level=level, message=message, timestamp=_now(), data=data or {})
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(event.model_dump_json() + "\n")
        log = {"info": logger.info, "warn": logger.warning, "error": logger.error}[level]
        log("[%s]%s %s", stage, f" {task_id}" if task_id else "", message)
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:  # noqa: BLE001 - a broken listener must not kill the run
                logger.exception("on_event callback failed (event seq=%d)", event.seq)
        return event


# --------------------------------------------------------------------------------------
# Run lock (one active run: CLI and backend share .cache/run.lock)
# --------------------------------------------------------------------------------------


_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_ACCESS_DENIED = 5
_UNREADABLE_LOCK_GRACE_SEC = 5.0


def lock_path() -> Path:
    return Path(get_settings().cache_dir) / LOCK_FILENAME


def _is_pid_alive(pid: Any) -> bool:
    """Return True when ``pid`` belongs to a running process (Windows & POSIX safe)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        # Never call os.kill(pid, 0) on Windows: CPython maps signal 0 to TerminateProcess.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _WIN_ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return ctypes.get_last_error() == _WIN_ERROR_ACCESS_DENIED
            return exit_code.value == _WIN_STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _remove_stale_lock(path: Path, expected_sig: tuple[int, int]) -> None:
    """Unlink ``path`` only if its inode/mtime matches what we inspected."""
    try:
        cur = path.stat()
    except OSError:
        return
    if (cur.st_ino, cur.st_mtime_ns) == expected_sig:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def active_lock() -> dict | None:
    """Contents of the run lock if a live run holds it, else ``None`` (cleans stale locks)."""
    path = lock_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return {"run_id": None, "pid": None}
    if not path.is_file():
        return None
    sig = (stat.st_ino, stat.st_mtime_ns)
    age = max(0.0, time.time() - stat.st_mtime)

    def _stale_if_aged(reason: str, fallback: dict | None) -> dict | None:
        if age >= _UNREADABLE_LOCK_GRACE_SEC:
            logger.warning("removing %s stale run lock %s", reason, path)
            _remove_stale_lock(path, sig)
            return None
        return fallback

    try:
        info = _read_json(path)
    except (OSError, ValueError):
        return _stale_if_aged("unreadable", {"run_id": None, "pid": None})
    if not isinstance(info, dict):
        return _stale_if_aged("malformed", {"run_id": None, "pid": None})
    pid = info.get("pid")
    if pid is None:
        return _stale_if_aged("pid-less", info)
    if not _is_pid_alive(pid):
        logger.warning("removing stale run lock %s (run_id=%s, dead pid=%s)",
                       path, info.get("run_id"), pid)
        _remove_stale_lock(path, sig)
        return None
    return info


class RunLock:
    """Exclusive lock file; raises ``RunConflict`` if another live run holds it."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.path = lock_path()
        self._held = False

    def acquire(self) -> RunLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                info = active_lock()
                if info is None and attempt == 0:
                    continue  # stale lock was cleared; retry exclusive open once
                details = info or {}
                raise RunConflict(
                    f"another run is active ({details.get('run_id')}, pid {details.get('pid')}); "
                    f"if no run is active, delete {self.path}"
                ) from None
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"run_id": self.run_id, "pid": os.getpid(),
                       "started_at": _now().isoformat()}, fh)
            fh.write("\n")
        self._held = True
        return self

    def release(self) -> None:
        if self._held:
            self.path.unlink(missing_ok=True)
            self._held = False

    def __enter__(self) -> RunLock:
        return self.acquire()

    def __exit__(self, *_exc: object) -> None:
        self.release()


# --------------------------------------------------------------------------------------
# Task state (checkpoints)
# --------------------------------------------------------------------------------------


def _task_dir(run_dir: Path, task_id: str) -> Path:
    return run_dir / "tasks" / require_task_id(task_id)


def _record(run_id: str, bp: FeatureBlueprint, status: TaskStatus, **extra: Any) -> TaskRecord:
    return TaskRecord(task_id=bp.task_id, run_id=run_id, axis=bp.axis, title=bp.title,
                      difficulty=bp.difficulty, target_files=list(bp.target_files),
                      status=status, **extra)


def save_state(run_dir: Path, record: TaskRecord, error: str | None = None) -> None:
    payload = record.model_dump(mode="json")
    payload["last_error"] = error
    payload["updated_at"] = _now().isoformat()
    _write_json(_task_dir(run_dir, record.task_id) / "state.json", payload)


def load_state(run_dir: Path, task_id: str) -> TaskRecord | None:
    path = _task_dir(run_dir, task_id) / "state.json"
    if not path.is_file():
        return None
    data = _read_json(path)
    data.pop("last_error", None)
    data.pop("updated_at", None)
    return TaskRecord.model_validate(data)


def load_run_records(run_dir: Path) -> list[TaskRecord]:
    """All task records of a run directory (used by resume and by the backend indexer)."""
    root = run_dir / "tasks"
    records = []
    if root.is_dir():
        for state in sorted(root.glob("*/state.json")):
            try:
                records.append(load_state(run_dir, state.parent.name))
            except (ConfigError, ValueError, ValidationError):
                logger.warning("ignoring unreadable task state %s", state)
    return [r for r in records if r is not None]


# --------------------------------------------------------------------------------------
# Blueprint selection (over-generation rule, architecture §4)
# --------------------------------------------------------------------------------------


def select_blueprints(blueprints: list[FeatureBlueprint], count: int,
                      axes: list[str]) -> tuple[list[FeatureBlueprint], list[FeatureBlueprint]]:
    """Pick ``count`` blueprints covering the requested axes first; the rest are backups.

    Order is stable (proposal order) so runs are reproducible.
    """
    chosen: set[int] = set()
    for axis in axes:
        if len(chosen) >= count:
            break
        for i, bp in enumerate(blueprints):
            if i not in chosen and bp.axis == axis:
                chosen.add(i)
                break
    # Fill: requested axes first, then anything else, in proposal order.
    fill = [i for i, bp in enumerate(blueprints) if bp.axis in axes] + \
           [i for i, bp in enumerate(blueprints) if bp.axis not in axes]
    for i in fill:
        if len(chosen) >= count:
            break
        chosen.add(i)
    primary = [bp for i, bp in enumerate(blueprints) if i in chosen]
    backups = [bp for i, bp in enumerate(blueprints) if i not in chosen]
    return primary, backups


def _next_backups(backups: list[FeatureBlueprint], needed: int, covered_axes: set[str],
                  axes: list[str]) -> list[FeatureBlueprint]:
    """Prefer requested axes without a successful task, then requested axes, then the rest."""
    def rank(bp: FeatureBlueprint) -> int:
        if bp.axis in axes and bp.axis not in covered_axes:
            return 0
        return 1 if bp.axis in axes else 2

    ordered = sorted(backups, key=rank)  # stable: proposal order within a rank
    picked = ordered[:needed]
    for bp in picked:
        backups.remove(bp)
    return picked


# --------------------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------------------


@dataclass
class _RunState:
    cfg: RunConfig
    run_id: str
    run_dir: Path
    tasks_dir: Path
    sink: EventSink
    snapshot: Any
    baseline: BaselineResult
    llm: Any
    resume: bool
    abort: threading.Event = field(default_factory=threading.Event)


def _run_task(state: _RunState, bp: FeatureBlueprint) -> TaskRecord:
    """Worker wrapper: after a run-level error no further task starts (no wasted LLM spend)."""
    if state.abort.is_set():
        raise _Aborted(bp.task_id)
    try:
        return _process_task(state, bp)
    except BaseException:
        state.abort.set()
        raise


class _Aborted(Exception):
    """Internal: a queued task skipped because the run is already failing."""


def _succeeded(record: TaskRecord, cfg: RunConfig) -> bool:
    if cfg.run_harbor:
        return record.status == TaskStatus.HARBOR_PASSED
    return record.status == TaskStatus.PACKAGED


def _load_or_init_config(cfg: RunConfig, run_id: str | None) -> tuple[RunConfig, str, bool]:
    if cfg.resume_run_id:
        rid = require_run_id(cfg.resume_run_id)
        run_json = run_dir_for(rid) / "run.json"
        if not run_json.is_file():
            raise NotFound(f"run {rid} not found (no run.json)")
        stored = RunConfig.model_validate(_read_json(run_json)["config"])
        if stored.base_commit != cfg.base_commit:
            raise ConfigError("resume: base_commit differs from the stored run configuration")
        # Keep the stored generation parameters; the LLM mode may change (e.g. replay).
        return stored.model_copy(update={"resume_run_id": rid, "llm_mode": cfg.llm_mode}), rid, True
    return cfg, require_run_id(run_id) if run_id else new_run_id(), False


def run_pipeline(
    cfg: RunConfig,
    on_event: EventCallback | None = None,
    *,
    run_id: str | None = None,
    tasks_dir: Path | None = None,
) -> RunResult:
    """Run the factory end to end and return the ``RunResult``.

    ``run_id`` (backend: known before the run starts) and ``tasks_dir`` (CLI ``--out``,
    default ``<ARTIFACTS_DIR>/tasks``) are optional keyword-only additions. Task-level errors
    reject a task and the run continues; run-level errors write a final ``failed`` event,
    mark ``run.json`` failed and are re-raised.
    """
    settings = get_settings()
    if cfg.base_commit != settings.click_base_commit:
        raise ConfigError("base_commit must equal the pinned CLICK_BASE_COMMIT "
                          f"({settings.click_base_commit})")
    cfg, rid, resume = _load_or_init_config(cfg, run_id)
    run_dir = run_dir_for(rid)
    out_dir = Path(tasks_dir) if tasks_dir is not None else default_tasks_dir()

    with RunLock(rid):
        sink = EventSink(rid, run_dir / "events.jsonl", on_event)
        started_at = _now()
        run_meta = {
            "run_id": rid,
            "status": "running",
            "config": cfg.model_dump(mode="json"),
            "tasks_dir": str(out_dir),
            "factory_git_sha": _factory_git_sha(),
            "started_at": started_at.isoformat(),
            "finished_at": None,
            "error": None,
        }
        if resume and (run_dir / "run.json").is_file():
            previous = _read_json(run_dir / "run.json")
            run_meta["started_at"] = previous.get("started_at", run_meta["started_at"])
            started_at = datetime.fromisoformat(run_meta["started_at"])
        _write_json(run_dir / "run.json", run_meta)
        sink.emit("run", "resumed" if resume else "started",
                  data={"count": cfg.count, "axes": list(cfg.axes), "llm_mode": cfg.llm_mode,
                        "run_harbor": cfg.run_harbor, "run_mutations": cfg.run_mutations})
        try:
            result = _execute(cfg, rid, run_dir, out_dir, sink, resume, started_at)
        except BaseException as exc:
            message = str(exc) if isinstance(exc, FactoryError) else f"{type(exc).__name__}: {exc}"
            run_meta.update(status="failed", finished_at=_now().isoformat(), error=message[:2000])
            _write_json(run_dir / "run.json", run_meta)
            sink.emit("run", "failed", level="error",
                      data={"error": message[:2000], "type": type(exc).__name__})
            raise
        finally:
            sandbox_precheck.clear_run_context()
        run_meta.update(status=result.status, finished_at=result.finished_at.isoformat())
        _write_json(run_dir / "run.json", run_meta)
        accepted = sum(_succeeded(t, cfg) for t in result.tasks)
        sink.emit("run", "completed",
                  data={"tasks_accepted": accepted, "tasks_total": len(result.tasks),
                        "summary_path": result.summary_path})
        return result


def _execute(cfg: RunConfig, run_id: str, run_dir: Path, out_dir: Path, sink: EventSink,
             resume: bool, started_at: datetime) -> RunResult:
    missing = missing_dependencies(cfg)
    if missing:
        raise DependencyUnavailable("required modules are not available yet: "
                                    + ", ".join(missing))
    sandbox_precheck.set_run_context(run_id, run_dir / "tasks")

    # 1. Analyze ------------------------------------------------------------------------
    analyzer = _dep("repo_analyzer")
    sink.emit("analyze", "preparing click mirror")
    mirror = analyzer.ensure_mirror()
    snapshot = analyzer.analyze_repo(mirror, cfg.base_commit)
    sink.emit("analyze", "repository analyzed",
              data={"source_files": len(snapshot.source_files), "symbols": len(snapshot.symbols),
                    "test_files": len(snapshot.test_files),
                    "upstream_features": len(snapshot.upstream_features)})
    sandbox_precheck.prune_worktrees(Path(mirror))

    # 2. Baseline -----------------------------------------------------------------------
    baseline_file = run_dir / "baseline.json"
    evidence_baseline = Path(get_settings().artifacts_dir) / "validation_evidence" / "baseline.json"
    if resume and baseline_file.is_file():
        baseline = BaselineResult.model_validate(_read_json(baseline_file))
        if not evidence_baseline.is_file():
            _write_json(evidence_baseline, baseline.model_dump(mode="json"))
        sink.emit("baseline", "baseline reused from checkpoint",
                  data={"pass_to_pass": len(baseline.pass_to_pass)})
    elif (cached_baseline := _load_cached_baseline(evidence_baseline, cfg.base_commit)) is not None:
        baseline = cached_baseline
        _write_json(baseline_file, baseline.model_dump(mode="json"))
        sink.emit("baseline", "baseline reused for pinned commit",
                  data={"pass_to_pass": len(baseline.pass_to_pass),
                        "excluded": len(baseline.excluded),
                        "duration_sec": baseline.duration_sec})
    else:
        sink.emit("baseline", "running the clean suite 3x in the sandbox")
        baseline = sandbox_precheck.collect_baseline(Path(mirror), cfg.base_commit, runs=3)
        payload = baseline.model_dump(mode="json")
        _write_json(baseline_file, payload)
        _write_json(evidence_baseline, payload)
        sink.emit("baseline", "baseline collected",
                  data={"pass_to_pass": len(baseline.pass_to_pass),
                        "excluded": len(baseline.excluded),
                        "duration_sec": baseline.duration_sec})

    llm = _dep("llm_client").get_llm_client(cfg.llm_mode)
    state = _RunState(cfg=cfg, run_id=run_id, run_dir=run_dir, tasks_dir=out_dir, sink=sink,
                      snapshot=snapshot, baseline=baseline, llm=llm, resume=resume)

    # 3. Ideate -------------------------------------------------------------------------
    accepted_bps, rejected_bps = _ideate(state)

    rejected_records: list[TaskRecord] = []
    for rej in rejected_bps:
        if rej.blueprint.task_id in {bp.task_id for bp in accepted_bps}:
            continue
        rec = _record(run_id, rej.blueprint, TaskStatus.REJECTED,
                      reject_reason=f"{rej.guard}: {rej.reason}"[:1000])
        save_state(run_dir, rec)
        rejected_records.append(rec)

    primary, backups = select_blueprints(accepted_bps, cfg.count, list(cfg.axes))
    sink.emit("ideate", "blueprints selected",
              data={"selected": [bp.task_id for bp in primary],
                    "backups": [bp.task_id for bp in backups]})

    # 4-8. Per task: synthesize (+Stage 1) -> package -> harbor -> mutate -----------------
    records: dict[str, TaskRecord] = {}
    wave = primary
    workers = max(1, min(get_settings().sandbox_max_parallel, cfg.count))
    while wave:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="task") as pool:
            futures = [pool.submit(_run_task, state, bp) for bp in wave]
            try:
                for future in futures:
                    record = future.result()
                    records[record.task_id] = record
            except BaseException as exc:
                state.abort.set()
                for future in futures:
                    future.cancel()
                if isinstance(exc, _Aborted):  # surface the error that caused the abort
                    wait(futures)
                    for future in futures:
                        if not future.cancelled():
                            real = future.exception()
                            if real is not None and not isinstance(real, _Aborted):
                                raise real from None
                raise
        succeeded = [r for r in records.values() if _succeeded(r, cfg)]
        needed = cfg.count - len(succeeded)
        if needed <= 0 or not backups:
            break
        covered = {r.axis for r in succeeded}
        wave = _next_backups(backups, needed, covered, list(cfg.axes))
        sink.emit("run", "using backup blueprints",
                  data={"backups": [bp.task_id for bp in wave], "needed": needed})

    sandbox_precheck.cleanup_run(Path(mirror), run_id)

    tasks = sorted(records.values(), key=lambda r: r.task_id) + rejected_records
    succeeded = [r for r in tasks if _succeeded(r, cfg)]
    missing_axes = sorted(set(cfg.axes) - {r.axis for r in succeeded})
    if len(succeeded) < cfg.count or missing_axes:
        sink.emit("run", "target not met", level="warn",
                  data={"accepted": len(succeeded), "target": cfg.count,
                        "uncovered_axes": missing_axes})

    result = RunResult(run_id=run_id, status="completed", config=cfg, tasks=tasks,
                       started_at=started_at, finished_at=_now())

    # 9. Evidence ------------------------------------------------------------------------
    if cfg.run_harbor:
        runner = _dep("harbor_runner")
        evidence_bps = [
            bp for bp in accepted_bps if bp.task_id in {r.task_id for r in succeeded}
        ] or accepted_bps
        sig = inspect.signature(runner.write_evidence_summary)
        accepts_bps = "blueprints" in sig.parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        summary_path = (
            runner.write_evidence_summary(result, blueprints=evidence_bps)
            if accepts_bps
            else runner.write_evidence_summary(result)
        )
        result = result.model_copy(update={"summary_path": str(summary_path)})
        sink.emit("run", "evidence summary written", data={"summary_path": str(summary_path)})
    else:
        sink.emit("run", "evidence summary not written (run_harbor=false)", level="warn")
    _write_json(run_dir / "result.json", result.model_dump(mode="json"))
    return result


def _ideate(state: _RunState) -> tuple[list[FeatureBlueprint], list[RejectedBlueprint]]:
    path = state.run_dir / "blueprints.json"
    if state.resume and path.is_file():
        data = _read_json(path)
        accepted = [FeatureBlueprint.model_validate(b) for b in data["accepted"]]
        rejected = [RejectedBlueprint.model_validate(b) for b in data["rejected"]]
        state.sink.emit("ideate", "blueprints reused from checkpoint",
                        data={"accepted": len(accepted), "rejected": len(rejected)})
        return accepted, rejected

    state.sink.emit("ideate", f"proposing up to {state.cfg.count + 2} blueprints")
    accepted, rejected = _dep("variation_engine").propose_blueprints(
        state.snapshot, list(state.cfg.axes), state.cfg.count, state.llm)
    unique: list[FeatureBlueprint] = []
    seen: set[str] = set()
    for bp in accepted:
        if bp.task_id in seen:
            state.sink.emit("ideate", f"duplicate task_id {bp.task_id} ignored", level="warn")
            continue
        seen.add(bp.task_id)
        unique.append(bp)
    if not unique:
        raise FactoryError("ideation produced no guard-accepted blueprints")
    _write_json(path, {"accepted": [b.model_dump(mode="json") for b in unique],
                       "rejected": [r.model_dump(mode="json") for r in rejected]})
    for bp in unique:
        _write_json(_task_dir(state.run_dir, bp.task_id) / "blueprint.json",
                    bp.model_dump(mode="json"))
    for rej in rejected:
        state.sink.emit("ideate", f"blueprint rejected by {rej.guard} guard", level="warn",
                        task_id=rej.blueprint.task_id, data={"reason": rej.reason[:500]})
    state.sink.emit("ideate", "blueprints accepted",
                    data={"accepted": len(unique), "rejected": len(rejected)})
    return unique, rejected


def _transition(state: _RunState, record: TaskRecord, status: TaskStatus, stage: PipelineStage,
                message: str, *, level: EventLevel = "info", error: str | None = None,
                **updates: Any) -> TaskRecord:
    """Persist the new status to state.json BEFORE the next stage starts (architecture §8)."""
    record = record.model_copy(update={"status": status, **updates})
    save_state(state.run_dir, record, error)
    data = {"status": status.value}
    if error:
        data["error"] = error[:1000]
    state.sink.emit(stage, message, task_id=record.task_id, level=level, data=data)
    return record


def _process_task(state: _RunState, bp: FeatureBlueprint) -> TaskRecord:
    task_id = bp.task_id
    record = load_state(state.run_dir, task_id) if state.resume else None
    if record is not None and record.status in FINAL_STATUSES:
        state.sink.emit("run", f"skipping task already {record.status.value}", task_id=task_id)
        return record
    if record is None:
        record = _transition(state, _record(state.run_id, bp, TaskStatus.PROPOSED),
                             TaskStatus.PROPOSED, "synthesize", "task queued for synthesis")

    task_dir = _task_dir(state.run_dir, task_id)
    synthesized_file = task_dir / "synthesized.json"
    progress = {"repair_attempts": record.repair_attempts}
    try:
        # Synthesize (+ Stage 1 inside the synthesizer's repair loop) ----------------------
        if record.status in (TaskStatus.PROPOSED, TaskStatus.SYNTHESIZED) \
                or not synthesized_file.is_file():
            task = _synthesize(state, bp, progress)
            problem = _stage1_problem(task, state.baseline)
            if problem:
                return _transition(state, record, TaskStatus.PRECHECK_FAILED, "precheck",
                                   "Stage 1 evidence missing or failing", level="error",
                                   error=problem, repair_attempts=task.repair_attempts,
                                   reject_reason=problem)
            record = _transition(state, record, TaskStatus.PRECHECK_PASSED, "precheck",
                                 "Stage 1 passed (base fails, oracle 1.0)",
                                 repair_attempts=task.repair_attempts)
        else:
            task = SynthesizedTask.model_validate(_read_json(synthesized_file))

        # Package ------------------------------------------------------------------------
        if record.status == TaskStatus.PRECHECK_PASSED or not record.package_path:
            writer = importlib.import_module("task_factory.harbor_writer")
            target = state.tasks_dir / task_id
            if target.exists() and not state.resume:
                problem = f"package {target} already exists; refusing to overwrite"
                return _transition(state, record, TaskStatus.REJECTED, "package", problem,
                                   level="error", error=problem, reject_reason=problem)
            path = writer.write_task_package(task, state.tasks_dir,
                                             base_commit=state.cfg.base_commit,
                                             overwrite=state.resume)
            record = _transition(state, record, TaskStatus.PACKAGED, "package",
                                 "Harbor package written and validated", package_path=str(path))

        if not state.cfg.run_harbor:
            return record

        # Harbor nop / oracle ------------------------------------------------------------
        outcomes = _dep("harbor_runner").validate_task(Path(record.package_path), state.run_id,
                                                       HARBOR_MODES)
        for outcome in outcomes:
            state.sink.emit(outcome.mode, f"reward {outcome.reward} "
                            f"({'accepted' if outcome.accepted else 'not accepted'})",
                            task_id=task_id, level="info" if outcome.accepted else "error",
                            data={"reward": outcome.reward, "accepted": outcome.accepted,
                                  "status": outcome.status})
        passed = harbor_passed(outcomes)
        record = _transition(
            state, record, TaskStatus.HARBOR_PASSED if passed else TaskStatus.HARBOR_FAILED,
            "harbor_oracle", "Harbor gate passed (nop 0.0, oracle 1.0)" if passed
            else "Harbor gate failed", level="info" if passed else "error",
            validations=list(outcomes),
            reject_reason=None if passed else "harbor nop/oracle not accepted",
        )

        # Mutation testing (P1; never blocks acceptance) ---------------------------------
        if passed and state.cfg.run_mutations:
            record = _mutate(state, record)
        return record
    except FactoryError as exc:
        if not exc.task_level:
            raise
        status = TaskStatus.PRECHECK_FAILED if type(exc).__name__ == "PrecheckFailed" \
            else TaskStatus.REJECTED
        message = str(exc)[:2000]
        return _transition(state, record, status, "synthesize" if status ==
                           TaskStatus.PRECHECK_FAILED else "package", f"task rejected: "
                           f"{type(exc).__name__}", level="error", error=message,
                           repair_attempts=progress["repair_attempts"],
                           reject_reason=message)


def _load_cached_baseline(path: Path, base_commit: str) -> BaselineResult | None:
    """Return a previously validated baseline matching ``base_commit`` with pass_to_pass IDs."""
    if not path.is_file():
        return None
    try:
        cached = BaselineResult.model_validate(_read_json(path))
    except (OSError, ValueError, ValidationError):
        return None
    if cached.base_commit != base_commit or not cached.pass_to_pass:
        return None
    return cached


def _synthesize(state: _RunState, bp: FeatureBlueprint,
                progress: dict[str, int] | None = None) -> SynthesizedTask:
    def emit(level: str, message: str) -> None:
        if progress is not None:
            match = re.match(r"^generation\s+(\d+)/", message)
            if match:
                progress["repair_attempts"] = max(
                    progress["repair_attempts"], int(match.group(1)) - 1)
        lvl: EventLevel = level if level in ("info", "warn", "error") else "info"  # type: ignore[assignment]
        state.sink.emit("synthesize", message, task_id=bp.task_id, level=lvl)

    state.sink.emit("synthesize", "synthesizing task", task_id=bp.task_id,
                    data={"axis": bp.axis, "title": bp.title})
    task = _dep("synthesizer").synthesize_task(bp, state.snapshot, state.baseline, state.llm,
                                               emit)
    _write_json(_task_dir(state.run_dir, bp.task_id) / "synthesized.json",
                task.model_dump(mode="json"))
    return task


def _stage1_problem(task: SynthesizedTask, baseline: BaselineResult) -> str | None:
    """Refuse to package a task without passing Stage 1 evidence (no false success)."""
    if not task.attempts:
        return "synthesizer returned no Stage 1 attempts"
    last = task.attempts[-1]
    if not (last.patch_applies and last.base_feature_failed and last.oracle_passed):
        return "last Stage 1 attempt did not pass (base must fail, oracle must reach 1.0)"
    if not last.full_suite:
        return "last Stage 1 attempt did not run the full suite"
    if sorted(set(task.pass_to_pass)) != sorted(set(baseline.pass_to_pass)):
        return "task pass_to_pass differs from the run baseline"
    if sorted(task.fail_to_pass) != sorted(last.fail_to_pass):
        return "task fail_to_pass differs from the IDs collected in the sandbox"
    return None


def harbor_passed(outcomes: list[ValidationOutcome]) -> bool:
    """Both harbor_nop and harbor_oracle present and accepted (ADR-11)."""
    by_mode = {o.mode: o for o in outcomes if o.mode in HARBOR_MODES}
    return all(mode in by_mode and by_mode[mode].accepted for mode in HARBOR_MODES)


def _mutate(state: _RunState, record: TaskRecord) -> TaskRecord:
    try:
        tester = _dep("mutation_tester")
    except DependencyUnavailable as exc:
        state.sink.emit("mutate", f"mutation testing skipped: {exc}", task_id=record.task_id,
                        level="warn")
        return record
    try:
        mutants = tester.run_mutations(Path(record.package_path), state.run_id)
    except FactoryError as exc:  # recorded, never blocks acceptance in MVP (architecture §4.1)
        state.sink.emit("mutate", f"mutation testing failed: {type(exc).__name__}",
                        task_id=record.task_id, level="error", data={"error": str(exc)[:1000]})
        return record
    killed = sum(1 for m in mutants if m.accepted)
    record = record.model_copy(update={"validations": [*record.validations, *mutants]})
    save_state(state.run_dir, record)
    state.sink.emit("mutate", f"{killed}/{len(mutants)} mutants killed", task_id=record.task_id,
                    data={"killed": killed, "total": len(mutants)})
    return record


# --------------------------------------------------------------------------------------
# Validate shipped packages (judge path B)
# --------------------------------------------------------------------------------------


def discover_tasks(tasks_dir: Path) -> list[Path]:
    """Immediate sub-directories whose name is a valid task_id, sorted."""
    tasks_dir = Path(tasks_dir)
    if not tasks_dir.is_dir():
        raise NotFound(f"tasks directory not found: {tasks_dir}")
    return sorted(p for p in tasks_dir.iterdir()
                  if p.is_dir() and TASK_ID_RE.fullmatch(p.name)
                  and len(p.name) <= TASK_ID_MAX_LENGTH)


def validate_one(task_dir: Path, *, run_id: str,
                 sink: EventSink | None = None) -> list[ValidationOutcome]:
    """Package guards then Harbor nop/oracle for one package (used by CLI and backend)."""
    task_dir = Path(task_dir)
    task_id = require_task_id(task_dir.name)
    importlib.import_module("task_factory.harbor_writer").validate_package(task_dir)
    if sink:
        sink.emit("package", "package guards passed", task_id=task_id)
    outcomes = _dep("harbor_runner").validate_task(task_dir, require_run_id(run_id), HARBOR_MODES)
    if sink:
        for o in outcomes:
            sink.emit(o.mode, f"reward {o.reward} ({'accepted' if o.accepted else 'not accepted'})",
                      task_id=task_id, level="info" if o.accepted else "error",
                      data={"reward": o.reward, "accepted": o.accepted, "status": o.status})
    return outcomes


def mutate_one(task_dir: Path, *, run_id: str, max_mutants: int = 3,
               sink: EventSink | None = None) -> list[ValidationOutcome]:
    """Run mutation testing on one validated package (used by CLI and backend)."""
    task_dir = Path(task_dir)
    task_id = require_task_id(task_dir.name)
    importlib.import_module("task_factory.harbor_writer").validate_package(task_dir)
    outcomes = _dep("mutation_tester").run_mutations(
        task_dir, require_run_id(run_id), max_mutants=max_mutants,
    )
    if sink:
        killed = sum(1 for o in outcomes if o.accepted)
        sink.emit("mutate", f"{killed}/{len(outcomes)} mutants killed",
                  task_id=task_id, data={"killed": killed, "total": len(outcomes)})
    return outcomes


def validate_existing(tasks_dir: Path, on_event: EventCallback | None = None, *,
                      run_id: str | None = None) -> list[ValidationOutcome]:
    """Validate every shipped package with Harbor; no LLM key needed (judge path B).

    Invalid packages are reported as ``error`` events and contribute no outcomes; callers
    compare the returned task IDs with ``discover_tasks()`` to detect them.
    """
    task_dirs = discover_tasks(tasks_dir)
    rid = require_run_id(run_id) if run_id else new_run_id()
    run_dir = run_dir_for(rid)
    with RunLock(rid):
        sink = EventSink(rid, run_dir / "events.jsonl", on_event)
        _write_json(run_dir / "run.json", {"run_id": rid, "status": "running",
                                           "kind": "validate", "tasks_dir": str(tasks_dir),
                                           "started_at": _now().isoformat()})
        sink.emit("run", "started", data={"kind": "validate", "tasks": len(task_dirs)})
        outcomes: list[ValidationOutcome] = []
        try:
            _dep("harbor_runner")
            for task_dir in task_dirs:
                try:
                    outcomes.extend(validate_one(task_dir, run_id=rid, sink=sink))
                except FactoryError as exc:
                    if not exc.task_level:
                        raise
                    sink.emit("package", f"invalid package: {type(exc).__name__}",
                              task_id=task_dir.name, level="error",
                              data={"error": str(exc)[:2000]})
        except BaseException as exc:
            _write_json(run_dir / "run.json", {"run_id": rid, "status": "failed",
                                               "kind": "validate", "error": str(exc)[:2000],
                                               "finished_at": _now().isoformat()})
            sink.emit("run", "failed", level="error", data={"error": str(exc)[:2000]})
            raise
        _write_json(run_dir / "validation.json", [o.model_dump(mode="json") for o in outcomes])
        _write_json(run_dir / "run.json", {"run_id": rid, "status": "completed",
                                           "kind": "validate", "tasks_dir": str(tasks_dir),
                                           "finished_at": _now().isoformat()})
        accepted = {o.task_id for o in outcomes if o.accepted}
        sink.emit("run", "completed", data={"outcomes": len(outcomes),
                                            "tasks": len(task_dirs),
                                            "accepted_outcomes": len(accepted)})
        return outcomes


def iter_run_ids() -> Iterator[str]:
    root = runs_dir()
    if root.is_dir():
        for p in sorted(root.iterdir(), reverse=True):
            if p.is_dir() and RUN_ID_RE.fullmatch(p.name):
                yield p.name


__all__ = [
    "DependencyUnavailable",
    "EventSink",
    "RunLock",
    "active_lock",
    "default_tasks_dir",
    "discover_tasks",
    "events_path",
    "harbor_passed",
    "is_terminal_event",
    "iter_run_ids",
    "load_run_records",
    "load_state",
    "missing_dependencies",
    "mutate_one",
    "new_run_id",
    "read_events",
    "require_run_id",
    "require_task_id",
    "run_dir_for",
    "run_pipeline",
    "runs_dir",
    "save_state",
    "select_blueprints",
    "validate_existing",
    "validate_one",
]
