"""Background run worker and pipeline-event -> SQLite bridge.

One active run at a time (ADR-07): an in-process guard plus the shared ``.cache/run.lock``
that the CLI also takes, so the UI cannot start a run while a CLI run is active. The worker
calls ``pipeline.run_pipeline()`` (never re-implements stages); every task status event
re-indexes that task's ``state.json`` so the UI sees live progress.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine

from backend import database
from task_factory import pipeline
from task_factory.config import get_settings
from task_factory.errors import FactoryError, NotFound, RunConflict
from task_factory.harbor_writer import write_text_lf
from task_factory.schemas import RunConfig, RunEvent, ValidationOutcome

logger = logging.getLogger("backend.service")

PipelineFn = Callable[..., object]
ValidateFn = Callable[..., list[ValidationOutcome]]
MutateFn = Callable[..., list[ValidationOutcome]]


class RunService:
    def __init__(self, engine: Engine, *, run_fn: PipelineFn | None = None,
                 validate_fn: ValidateFn | None = None,
                 mutate_fn: MutateFn | None = None) -> None:
        self.engine = engine
        self._run_fn = run_fn or pipeline.run_pipeline
        self._validate_fn = validate_fn or pipeline.validate_one
        self._mutate_fn = mutate_fn or pipeline.mutate_one
        self._guard = threading.Lock()
        self._thread: threading.Thread | None = None
        self._active_run: str | None = None
        self._busy = False  # synchronous validate/mutate in progress

    # ------------------------------------------------------------------ state
    def active_run_id(self) -> str | None:
        with self._guard:
            if self._thread is not None and self._thread.is_alive():
                return self._active_run
            return None

    def is_active(self, run_id: str) -> bool:
        return self.active_run_id() == run_id or (pipeline.active_lock() or {}).get(
            "run_id") == run_id

    # ------------------------------------------------------------------ runs
    def start_run(self, cfg: RunConfig) -> str:
        with self._guard:
            alive = self._thread is not None and self._thread.is_alive()
            if alive or self._busy or pipeline.active_lock() is not None:
                raise RunConflict("a run is already active")
            run_id = pipeline.new_run_id()
            database.upsert_run(self.engine, run_id=run_id, base_commit=cfg.base_commit,
                                status="queued", target_count=cfg.count, llm_mode=cfg.llm_mode,
                                model_used=get_settings().llm_model, repo=cfg.repo)
            self._active_run = run_id
            self._thread = threading.Thread(target=self._worker, args=(cfg, run_id),
                                            name=f"run-{run_id}", daemon=True)
            self._thread.start()
        return run_id

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _worker(self, cfg: RunConfig, run_id: str) -> None:
        database.set_run_status(self.engine, run_id, "running")
        try:
            self._run_fn(cfg, self._on_event, run_id=run_id)
        except BaseException as exc:  # noqa: BLE001 - the worker must record every failure
            message = str(exc) if isinstance(exc, FactoryError) else f"{type(exc).__name__}: {exc}"
            logger.error("run %s failed: %s", run_id, message)
            self._reindex(run_id)
            database.set_run_status(self.engine, run_id, "failed", error=message[:2000],
                                    completed_at=datetime.now(UTC))
            return
        self._reindex(run_id)

    def _reindex(self, run_id: str) -> None:
        try:
            database.index_run(self.engine, run_id)
        except Exception:  # noqa: BLE001
            logger.exception("indexing run %s failed", run_id)

    def _on_event(self, event: RunEvent) -> None:
        # Status transitions carry data.status; pipeline._mutate saves mutant results to
        # state.json and emits stage="mutate" without a status, so sync those too.
        if event.task_id and ("status" in event.data or event.stage == "mutate"):
            try:
                record = pipeline.load_state(pipeline.run_dir_for(event.run_id), event.task_id)
            except (FactoryError, OSError, ValueError) as exc:
                logger.warning("ignoring unreadable state for %s/%s: %s",
                               event.run_id, event.task_id, exc)
                record = None
            if record is not None:
                database.upsert_task(self.engine, record)

    # ------------------------------------------------------------------ validate / mutate
    def _run_task_action(
        self,
        *,
        kind: str,
        task_id: str,
        package_path: Path,
        action_fn: Callable[..., list[ValidationOutcome]],
        persist_fn: Callable[[list[ValidationOutcome]], None],
    ) -> list[ValidationOutcome]:
        """Run a synchronous single-task Harbor/mutation action under RunLock."""
        if not package_path.is_dir():
            raise NotFound(f"task package not found: {task_id}")
        with self._guard:
            alive = self._thread is not None and self._thread.is_alive()
            if alive or self._busy or pipeline.active_lock() is not None:
                raise RunConflict("a run is already active")
            self._busy = True
        try:
            run_id = pipeline.new_run_id()
            run_dir = pipeline.run_dir_for(run_id)
            with pipeline.RunLock(run_id):
                sink = pipeline.EventSink(run_id, run_dir / "events.jsonl")
                _write_meta(run_dir, run_id, "running", kind=kind)
                sink.emit("run", "started", data={"kind": kind, "task_id": task_id})
                try:
                    outcomes = action_fn(package_path, run_id=run_id, sink=sink)
                except BaseException as exc:
                    _write_meta(run_dir, run_id, "failed", kind=kind, error=str(exc)[:2000])
                    sink.emit("run", "failed", level="error", data={"error": str(exc)[:2000]})
                    raise
                write_text_lf(run_dir / "validation.json", json.dumps(
                    [o.model_dump(mode="json") for o in outcomes], indent=2))
                _write_meta(run_dir, run_id, "completed", kind=kind)
                sink.emit("run", "completed", data={"outcomes": len(outcomes)})
            persist_fn(outcomes)
            return outcomes
        finally:
            with self._guard:
                self._busy = False

    def validate_task(self, task_id: str, package_path: Path) -> list[ValidationOutcome]:
        """Synchronous Harbor nop/oracle for one package (IMPLEMENTATION §5)."""
        return self._run_task_action(
            kind="validate",
            task_id=task_id,
            package_path=package_path,
            action_fn=self._validate_fn,
            persist_fn=lambda outcomes: database.add_validations(self.engine, outcomes),
        )

    def mutate_task(self, task_id: str, package_path: Path) -> list[ValidationOutcome]:
        """Synchronous mutation testing for one package (IMPLEMENTATION §5)."""
        return self._run_task_action(
            kind="mutate",
            task_id=task_id,
            package_path=package_path,
            action_fn=self._mutate_fn,
            persist_fn=lambda outcomes: database.replace_mutant_validations(
                self.engine, task_id, outcomes),
        )


def _write_meta(run_dir: Path, run_id: str, status: str, *, kind: str = "validate",
                error: str | None = None) -> None:
    now = datetime.now(UTC).isoformat()
    meta = {"kind": kind, "run_id": run_id, "status": status, "error": error,
            "started_at": now if status == "running" else None,
            "finished_at": None if status == "running" else now}
    path = run_dir / "run.json"
    if path.is_file() and status != "running":
        try:
            meta["started_at"] = json.loads(path.read_text(encoding="utf-8")).get("started_at")
        except ValueError:
            pass
    write_text_lf(path, json.dumps(meta, indent=2, sort_keys=True))


__all__ = ["RunService"]
