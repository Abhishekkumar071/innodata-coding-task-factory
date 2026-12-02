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


def _package_counts(package_path: str | None) -> tuple[int, int]:
    if not package_path:
        return 0, 0
    counts = []
    for name in ("fail_to_pass.json", "pass_to_pass.json"):
        path = Path(package_path) / "tests" / name
        try:
            counts.append(len(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError, TypeError):
            counts.append(0)
    return counts[0], counts[1]


def upsert_task(engine: Engine, record: TaskRecord) -> None:
    """Insert/replace the task row (PK = task_id: the latest run wins) and its validations."""
    f2p, p2p = _package_counts(record.package_path)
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
    """Append outcomes (e.g. POST /validate); the newest row per mode is the current one."""
    with write_lock, session_scope(engine) as s:
        for o in outcomes:
            if s.get(TaskRow, o.task_id) is not None:
                s.add(_validation_row(o))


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


def _package_record(task_dir: Path) -> TaskRecord | None:
    """Minimal record for a shipped package that no indexed run produced."""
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
        return TaskRecord(task_id=task_dir.name, run_id="", axis=meta.get("axis"),
                          title=title, difficulty=meta.get("difficulty"), target_files=[],
                          status="packaged", package_path=str(task_dir))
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
    except ValueError:
        logger.warning("unreadable %s", meta_path)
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
        if outcomes_path.is_file():
            outcomes = [ValidationOutcome.model_validate(o)
                        for o in json.loads(outcomes_path.read_text(encoding="utf-8"))]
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
    "reindex_from_artifacts",
    "replace_mutant_validations",
    "session_scope",
    "set_run_status",
    "upsert_run",
    "upsert_task",
    "write_lock",
]
