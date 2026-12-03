"""SQLite (WAL) engine, sessions and the artifacts -> DB indexer.

The filesystem (``artifacts/``) is the source of truth; these tables are a rebuildable index
(architecture §16). ``reindex_from_artifacts()`` backs ``python -m task_factory report
--reindex`` and runs at backend start-up. All writes go through ``write_lock`` (single writer,
architecture §9).
"""

from __future__ import annotations

import json
import logging
import threading
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, delete, event, select
from sqlalchemy.orm import Session, sessionmaker

from backend.models import Base, RunRow, TaskRow, ValidationRow
from task_factory import pipeline
from task_factory.config import get_settings
from task_factory.errors import ConfigError
from task_factory.schemas import RunConfig, TaskRecord, ValidationOutcome

logger = logging.getLogger("backend.database")

write_lock = threading.RLock()
_ENGINES: dict[str, Engine] = {}
_ENGINES_LOCK = threading.Lock()


def get_engine(db_path: Path | None = None) -> Engine:
    """One engine per DB file; WAL + busy timeout + foreign keys on every connection."""
    path = Path(db_path or get_settings().db_path).resolve()
    key = str(path)
    with _ENGINES_LOCK:
        engine = _ENGINES.get(key)
        if engine is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            engine = create_engine(f"sqlite:///{path.as_posix()}",
                                   connect_args={"check_same_thread": False})

            @event.listens_for(engine, "connect")
            def _pragmas(dbapi_conn, _record):  # type: ignore[no-untyped-def]
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA busy_timeout=5000")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()

            _ENGINES[key] = engine
    return engine


def dispose_engines() -> None:
    with _ENGINES_LOCK:
        for engine in _ENGINES.values():
            engine.dispose()
        _ENGINES.clear()


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


# --------------------------------------------------------------------------------------
# Upserts
# --------------------------------------------------------------------------------------


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def upsert_run(engine: Engine, *, run_id: str, base_commit: str, status: str,
               target_count: int = 0, llm_mode: str | None = None, model_used: str | None = None,
               error: str | None = None, created_at: datetime | None = None,
               completed_at: datetime | None = None, repo: str = "pallets/click") -> None:
    with write_lock, session_scope(engine) as s:
        row = s.get(RunRow, run_id)
        if row is None:
            row = RunRow(id=run_id, created_at=created_at or datetime.now(UTC))
            s.add(row)
        elif created_at is not None:
            row.created_at = created_at
        row.repo = repo
        row.base_commit = base_commit
        row.status = status
        row.target_count = target_count
        row.llm_mode = llm_mode
        row.model_used = model_used
        row.error = error
        row.completed_at = completed_at


def set_run_status(engine: Engine, run_id: str, status: str, *, error: str | None = None,
                   completed_at: datetime | None = None) -> None:
    with write_lock, session_scope(engine) as s:
        row = s.get(RunRow, run_id)
        if row is None:
            return
        row.status = status
        if error is not None:
            row.error = error
        if completed_at is not None:
            row.completed_at = completed_at


HARBOR_FAILED_REASON = "harbor nop/oracle not accepted"


def _json_list_len(path: Path) -> int | None:
    """Length of a JSON array file, or ``None`` if missing/unreadable/not a list."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return len(value) if isinstance(value, list) else None


def run_task_dir(run_id: str | None, task_id: str) -> Path | None:
    """``artifacts/runs/<run_id>/tasks/<task_id>`` for valid IDs, else ``None`` (never raises)."""
    if not run_id:
        return None
    try:
        return pipeline.run_dir_for(pipeline.require_run_id(run_id)) / "tasks" / \
            pipeline.require_task_id(task_id)
    except ConfigError:
        return None


def _task_counts(record: TaskRecord) -> tuple[int, int]:
    """(fail_to_pass, pass_to_pass) counts: package JSONs first, else the run's synthesized.json."""
    if record.package_path:
        tests = Path(record.package_path) / "tests"
        f2p = _json_list_len(tests / "fail_to_pass.json")
        p2p = _json_list_len(tests / "pass_to_pass.json")
        if f2p is not None or p2p is not None:
            return f2p or 0, p2p or 0
    task_dir = run_task_dir(record.run_id, record.task_id)
    if task_dir is not None:
        try:
            synthesized = json.loads((task_dir / "synthesized.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            synthesized = None
        if isinstance(synthesized, dict):
            f2p = synthesized.get("fail_to_pass")
            p2p = synthesized.get("pass_to_pass")
            return (len(f2p) if isinstance(f2p, list) else 0,
                    len(p2p) if isinstance(p2p, list) else 0)
    return 0, 0


def outcome_from_row(row: ValidationRow) -> ValidationOutcome:
    """The API/pipeline model for a stored validation row."""
    return ValidationOutcome(task_id=row.task_id, mode=row.mode, reward=row.reward,  # type: ignore[arg-type]
                             passed_feature=row.passed_feature, total_feature=row.total_feature,
                             passed_regression=row.passed_regression,
                             total_regression=row.total_regression,
                             duration_sec=row.duration_sec, log_path=row.log_path,
                             accepted=row.accepted, status=row.status,  # type: ignore[arg-type]
                             mutant_id=row.mutant_id)


def upsert_task(engine: Engine, record: TaskRecord) -> None:
    """Insert/replace the task row (PK = task_id: the latest run wins) and its validations."""
    f2p, p2p = _task_counts(record)
    with write_lock, session_scope(engine) as s:
        if record.run_id and s.get(RunRow, record.run_id) is None:
            s.add(RunRow(id=record.run_id, base_commit=get_settings().click_base_commit,
                         status="running", created_at=datetime.now(UTC)))
            s.flush()
        row = s.get(TaskRow, record.task_id)
        if row is None:
            row = TaskRow(id=record.task_id)
            s.add(row)
        row.run_id = record.run_id or None
        row.axis = record.axis
        row.title = record.title
        row.difficulty = record.difficulty
        row.status = record.status.value
        row.target_files_json = json.dumps(record.target_files)
        row.fail_to_pass_count = f2p
        row.pass_to_pass_count = p2p
        row.repair_attempts = record.repair_attempts
        row.package_path = record.package_path
        row.reject_reason = record.reject_reason
        s.flush()
        s.execute(delete(ValidationRow).where(ValidationRow.task_id == record.task_id))
        for outcome in record.validations:
            s.add(_validation_row(outcome))


def _validation_row(o: ValidationOutcome) -> ValidationRow:
    return ValidationRow(task_id=o.task_id, mode=o.mode, mutant_id=o.mutant_id, reward=o.reward,
                         status=o.status, accepted=o.accepted, passed_feature=o.passed_feature,
                         total_feature=o.total_feature, passed_regression=o.passed_regression,
                         total_regression=o.total_regression, duration_sec=o.duration_sec,
                         log_path=o.log_path, created_at=datetime.now(UTC))


def add_validations(engine: Engine, outcomes: list[ValidationOutcome]) -> None:
    """Append outcomes (e.g. POST /validate); the newest row per mode is the current one.

    Once a task has both a ``harbor_nop`` and a ``harbor_oracle`` result, its status follows
    the latest pair (ADR-11): ``harbor_passed`` if both are accepted, else ``harbor_failed``.
    Tasks with only one Harbor mode (or only non-Harbor rows) keep their current status.
    """
    with write_lock, session_scope(engine) as s:
        touched: list[str] = []
        for o in outcomes:
            if s.get(TaskRow, o.task_id) is not None:
                s.add(_validation_row(o))
                if o.task_id not in touched:
                    touched.append(o.task_id)
        s.flush()
        for task_id in touched:
            _sync_harbor_status(s, task_id)


def _sync_harbor_status(session: Session, task_id: str) -> None:
    row = session.get(TaskRow, task_id)
    if row is None:
        return
    latest: dict[str, ValidationRow] = {}
    for v in list_validation_rows(session, task_id):
        if v.mode in pipeline.HARBOR_MODES:
            latest[v.mode] = v  # ordered by id: the newest row per mode wins
    if len(latest) < len(pipeline.HARBOR_MODES):
        return
    if pipeline.harbor_passed([outcome_from_row(v) for v in latest.values()]):
        row.status, row.reject_reason = "harbor_passed", None
    else:
        row.status, row.reject_reason = "harbor_failed", HARBOR_FAILED_REASON


def replace_mutant_validations(engine: Engine, task_id: str,
                               outcomes: list[ValidationOutcome]) -> None:
    """Replace mutant outcomes for ``task_id`` so re-running /mutate keeps exact counts."""
    with write_lock, session_scope(engine) as s:
        if s.get(TaskRow, task_id) is None:
            return
        s.execute(
            delete(ValidationRow).where(
                ValidationRow.task_id == task_id,
                ValidationRow.mode == "mutant",
            )
        )
        for o in outcomes:
            if o.task_id == task_id:
                s.add(_validation_row(o))


# --------------------------------------------------------------------------------------
# Indexer (filesystem -> DB)
# --------------------------------------------------------------------------------------


def patch_target_files(patch: str) -> list[str]:
    """Files touched by a unified diff (``diff --git``/``+++ b/`` headers), in order, unique."""
    files: list[str] = []
    for line in patch.splitlines():
        path: str | None = None
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4 and parts[3].startswith("b/"):
                path = parts[3][2:]
        elif line.startswith("+++ b/"):
            path = line[len("+++ b/"):].strip()
        if path and path != "/dev/null" and path not in files:
            files.append(path)
    return files


def _evidence_sort_key(folder: str) -> tuple[int, str]:
    order = {"harbor_nop": 0, "harbor_oracle": 1}
    return order.get(folder, 2), folder


def _evidence_outcomes(task_id: str) -> list[ValidationOutcome]:
    """Committed ``validation_evidence/<task_id>/*/outcome.json`` (nop, oracle, mutant_*)."""
    root = Path(get_settings().artifacts_dir) / "validation_evidence" / task_id
    if not root.is_dir():
        return []
    outcomes: list[ValidationOutcome] = []
    folders = sorted((p for p in root.iterdir() if p.is_dir()),
                     key=lambda p: _evidence_sort_key(p.name))
    for folder in folders:
        path = folder / "outcome.json"
        if not path.is_file():
            continue
        try:
            outcome = ValidationOutcome.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("ignoring unreadable evidence %s", path)
            continue
        if outcome.task_id == task_id:
            outcomes.append(outcome)
    return outcomes


def _package_record(task_dir: Path) -> TaskRecord | None:
    """Record for a shipped package that no indexed run produced (e.g. a fresh clone).

    ``target_files`` come from ``solution/solution.patch``; validations and status come from
    committed ``artifacts/validation_evidence/<task_id>/*/outcome.json``.
    """
    try:
        meta = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))["metadata"]
    except (OSError, ValueError, KeyError):
        return None
    title = task_dir.name
    instruction = task_dir / "instruction.md"
    if instruction.is_file():
        for line in instruction.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    try:
        patch = (task_dir / "solution" / "solution.patch").read_text(encoding="utf-8")
    except OSError:
        patch = ""
    validations = _evidence_outcomes(task_dir.name)
    status, reason = "packaged", None
    if pipeline.harbor_passed(validations):
        status = "harbor_passed"
    elif any(v.mode in pipeline.HARBOR_MODES for v in validations):
        status, reason = "harbor_failed", HARBOR_FAILED_REASON
    try:
        return TaskRecord(task_id=task_dir.name, run_id="", axis=meta.get("axis"),
                          title=title, difficulty=meta.get("difficulty"),
                          target_files=patch_target_files(patch), status=status,
                          package_path=str(task_dir), reject_reason=reason,
                          validations=validations)
    except ValueError:
        return None


def index_run(engine: Engine, run_id: str) -> int:
    """Index one ``artifacts/runs/<run_id>``; returns the number of task rows written."""
    run_dir = pipeline.run_dir_for(run_id)
    meta_path = run_dir / "run.json"
    if not meta_path.is_file():
        return 0
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("unreadable %s", meta_path)
        return 0
    if not isinstance(meta, dict):
        logger.warning("ignoring malformed %s (not a JSON object)", meta_path)
        return 0
    status = meta.get("status") or "failed"
    error = meta.get("error")
    active = (pipeline.active_lock() or {}).get("run_id")
    if status in ("running", "queued") and active != run_id:
        status, error = "failed", error or "interrupted (no active pipeline process)"
    config = meta.get("config") or {}
    try:
        cfg = RunConfig.model_validate(config) if config else None
    except ValueError:
        cfg = None
    upsert_run(engine, run_id=run_id,
               base_commit=cfg.base_commit if cfg else get_settings().click_base_commit,
               status=status, target_count=cfg.count if cfg else 0,
               llm_mode=cfg.llm_mode if cfg else None,
               model_used=get_settings().llm_model if cfg else None, error=error,
               created_at=_parse_dt(meta.get("started_at")),
               completed_at=_parse_dt(meta.get("finished_at")))
    records = pipeline.load_run_records(run_dir)
    for record in records:
        upsert_task(engine, record)
    kind = meta.get("kind")
    if kind in ("validate", "mutate"):
        outcomes_path = run_dir / "validation.json"
        outcomes: list[ValidationOutcome] = []
        if outcomes_path.is_file():
            try:
                outcomes = [ValidationOutcome.model_validate(o)
                            for o in json.loads(outcomes_path.read_text(encoding="utf-8"))]
            except (OSError, ValueError, TypeError):
                logger.warning("ignoring unreadable %s", outcomes_path)
        if outcomes:
            if kind == "mutate":
                for tid in sorted({o.task_id for o in outcomes}):
                    replace_mutant_validations(engine, tid, outcomes)
            else:
                add_validations(engine, outcomes)
    return len(records)


def index_packages(engine: Engine, tasks_dir: Path | None = None) -> int:
    """Add rows for shipped packages under ``artifacts/tasks`` not produced by an indexed run."""
    root = Path(tasks_dir or pipeline.default_tasks_dir())
    if not root.is_dir():
        return 0
    added = 0
    for task_dir in pipeline.discover_tasks(root):
        with session_scope(engine) as s:
            if s.get(TaskRow, task_dir.name) is not None:
                continue
        record = _package_record(task_dir)
        if record is not None:
            upsert_task(engine, record)
            added += 1
    return added


def reindex_from_artifacts(db_path: Path | None = None) -> dict[str, int]:
    """Rebuild the index: packages first, then runs oldest -> newest (latest run wins)."""
    engine = get_engine(db_path)
    init_db(engine)
    with write_lock, session_scope(engine) as s:
        s.execute(delete(ValidationRow))
        s.execute(delete(TaskRow))
        s.execute(delete(RunRow))
    packages = index_packages(engine)
    runs = tasks = 0
    for run_id in sorted(pipeline.iter_run_ids()):
        tasks += index_run(engine, run_id)
        runs += 1
    return {"runs": runs, "tasks": tasks, "packages": packages}


def list_validation_rows(session: Session, task_id: str) -> list[ValidationRow]:
    return list(session.scalars(select(ValidationRow).where(ValidationRow.task_id == task_id)
                                .order_by(ValidationRow.id)))


__all__ = [
    "add_validations",
    "dispose_engines",
    "get_engine",
    "index_packages",
    "index_run",
    "init_db",
    "list_validation_rows",
    "outcome_from_row",
    "patch_target_files",
    "reindex_from_artifacts",
    "replace_mutant_validations",
    "run_task_dir",
    "session_scope",
    "set_run_status",
    "upsert_run",
    "upsert_task",
    "write_lock",
]
