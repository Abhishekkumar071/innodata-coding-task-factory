"""FastAPI app factory, routes, CORS and error handlers (docs/IMPLEMENTATION.md §5).

Run with ``uvicorn backend.main:app --port 8000``. Every route delegates to
``task_factory`` (pipeline, harbor_writer helpers) or to the SQLite index; no pipeline logic
lives here. Error body for every non-2xx: ``{"error": {"type": "<Class>", "message": "..."}}``.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import subprocess
import threading
import time
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend import database
from backend.models import RunRow, TaskRow, ValidationRow
from backend.service import RunService
from task_factory import pipeline, sandbox_precheck
from task_factory.config import get_settings
from task_factory.errors import ConfigError, FactoryError, NotFound
from task_factory.schemas import AxisSlug, RunConfig, ValidationOutcome

logger = logging.getLogger("backend.main")

MAX_LOG_BYTES = 2 * 1024 * 1024
SSE_POLL_SEC = 0.5
SSE_PING_SEC = 15.0
HEALTH_CACHE_SEC = 30.0
EVIDENCE_RE = re.compile(r"^(stage1_attempt_[1-9]\d{0,2}|harbor_nop|harbor_oracle|"
                         r"mutant_[a-z0-9_]{1,32})$")
REJECTED_STATUSES = ("rejected", "precheck_failed", "harbor_failed")


# --------------------------------------------------------------------------------------
# API models (§5)
# --------------------------------------------------------------------------------------


class CreateRunRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    repo: Literal["pallets/click"] = "pallets/click"
    base_commit: str
    count: int = Field(5, ge=1, le=15)
    axes: list[AxisSlug] | None = None
    run_harbor: bool = True
    run_mutations: bool = False


class CreateRunResponse(BaseModel):
    run_id: str
    status: Literal["queued"] = "queued"


class RunSummary(BaseModel):
    run_id: str
    repo: str
    base_commit: str
    status: str
    tasks_generated: int
    tasks_accepted: int
    tasks_rejected: int
    error: str | None
    created_at: datetime
    completed_at: datetime | None


class TaskSummary(BaseModel):
    task_id: str
    run_id: str | None
    axis: str
    title: str
    difficulty: str
    target_files: list[str]
    status: str
    repair_attempts: int
    nop_reward: float | None
    oracle_reward: float | None
    mutation_killed: int
    mutation_total: int
    # v2.1 additive fields (UI_DESIGN_BRIEF §9.1)
    reject_reason: str | None = None
    fail_to_pass_count: int = 0
    pass_to_pass_count: int = 0


class Stage1Attempt(BaseModel):
    attempt: int
    patch_applies: bool = False
    base_feature_failed: bool = False
    oracle_passed: bool = False
    full_suite: bool = False
    error_summary: str = ""
    duration_sec: float = 0.0


class TaskDetail(BaseModel):
    task_toml: str
    instruction_md: str
    solution_patch: str
    feature_test_code: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    validations: list[ValidationOutcome]
    package_path: str | None = None  # None: the task never got a Harbor package
    # v2.1 additive fields (UI_DESIGN_BRIEF §9.2)
    task_id: str
    run_id: str | None = None
    axis: str | None = None
    title: str | None = None
    difficulty: str | None = None
    target_files: list[str] = Field(default_factory=list)
    status: str = "packaged"
    reject_reason: str | None = None
    repair_attempts: int = 0
    stage1_attempts: list[Stage1Attempt] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    docker: bool
    harbor_version: str | None
    base_commit: str
    # v2.1 additive fields (UI_DESIGN_BRIEF §9.3); never includes API keys
    llm_provider: str = ""
    llm_model: str = ""
    release_tag: str = ""


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------


def _error_body(kind: str, message: str) -> dict[str, Any]:
    return {"error": {"type": kind, "message": message}}


def _run_summary(session: Any, row: RunRow) -> RunSummary:
    tasks = list(session.scalars(select(TaskRow).where(TaskRow.run_id == row.id)))
    return RunSummary(
        run_id=row.id,
        repo=row.repo,
        base_commit=row.base_commit,
        status=row.status,
        tasks_generated=sum(1 for t in tasks if t.package_path),
        tasks_accepted=sum(1 for t in tasks if t.status == "harbor_passed"),
        tasks_rejected=sum(1 for t in tasks if t.status in REJECTED_STATUSES),
        error=row.error,
        created_at=_utc(row.created_at),
        completed_at=_utc(row.completed_at) if row.completed_at else None,
    )


def _utc(value: datetime) -> datetime:
    """SQLite drops tzinfo; every stored timestamp is UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


_outcome = database.outcome_from_row


def _latest(rows: list[ValidationRow], mode: str) -> ValidationRow | None:
    matching = [r for r in rows if r.mode == mode]
    return matching[-1] if matching else None


def _task_summary(session: Any, row: TaskRow) -> TaskSummary:
    rows = database.list_validation_rows(session, row.id)
    nop, oracle = _latest(rows, "harbor_nop"), _latest(rows, "harbor_oracle")
    mutants: dict[str, ValidationRow] = {}
    for r in rows:
        if r.mode == "mutant":
            mutants[r.mutant_id or str(r.id)] = r
    return TaskSummary(
        task_id=row.id, run_id=row.run_id, axis=row.axis, title=row.title,
        difficulty=row.difficulty, target_files=json.loads(row.target_files_json or "[]"),
        status=row.status, repair_attempts=row.repair_attempts,
        nop_reward=nop.reward if nop else None, oracle_reward=oracle.reward if oracle else None,
        mutation_killed=sum(1 for m in mutants.values() if m.accepted),
        mutation_total=len(mutants),
        reject_reason=row.reject_reason,
        fail_to_pass_count=row.fail_to_pass_count or 0,
        pass_to_pass_count=row.pass_to_pass_count or 0,
    )


def _inside(path: Path, root: Path) -> bool:
    try:
        resolved, base = path.resolve(), root.resolve()
    except OSError:
        return False
    return resolved == base or base in resolved.parents


def _find_package_dir(session: Any, task_id: str) -> Path | None:
    """The task's Harbor package directory, or ``None`` (validates ``task_id``; never 404s)."""
    pipeline.require_task_id(task_id)
    row = session.get(TaskRow, task_id)
    candidates = []
    if row is not None and row.package_path:
        candidates.append(Path(row.package_path))
    candidates.append(pipeline.default_tasks_dir() / task_id)
    for path in candidates:
        if path.is_dir() and path.name == task_id:
            return path
    return None


def _package_dir(session: Any, task_id: str) -> Path:
    path = _find_package_dir(session, task_id)
    if path is None:
        raise NotFound(f"task package not found: {task_id}")
    return path


def _read_json_obj(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _attempt_dirs(task_dir: Path | None) -> list[tuple[int, Path]]:
    """``attempts/a<n>`` directories sorted by attempt number."""
    root = task_dir / "attempts" if task_dir is not None else None
    if root is None or not root.is_dir():
        return []
    found = []
    for path in root.iterdir():
        match = re.fullmatch(r"a([1-9]\d{0,2})", path.name)
        if match and path.is_dir():
            found.append((int(match.group(1)), path))
    return sorted(found)


def _stage1_attempts(task_dir: Path | None) -> list[Stage1Attempt]:
    """Stage 1 summaries from ``attempts/a<n>/precheck.json`` (unreadable files are skipped)."""
    attempts = []
    for number, path in _attempt_dirs(task_dir):
        data = _read_json_obj(path / "precheck.json")
        if data is None:
            continue
        try:
            attempts.append(Stage1Attempt.model_validate({
                "attempt": number,
                **{k: data[k] for k in Stage1Attempt.model_fields if k in data and k != "attempt"},
            }))
        except ValueError:
            logger.warning("ignoring malformed %s", path / "precheck.json")
    return attempts


def _row_meta(row: TaskRow | None) -> dict[str, Any]:
    if row is None:
        return {}
    return {"run_id": row.run_id, "axis": row.axis, "title": row.title,
            "difficulty": row.difficulty,
            "target_files": json.loads(row.target_files_json or "[]"),
            "status": row.status, "reject_reason": row.reject_reason,
            "repair_attempts": row.repair_attempts}


def _unpackaged_sources(task_dir: Path | None) -> dict[str, Any]:
    """Best-effort instruction/patch/tests for a task without a package.

    ``synthesized.json`` (written once synthesis succeeded) wins; otherwise the latest Stage 1
    attempt's ``solution.patch`` and ``tests_payload`` (feature test, fail_to_pass).
    """
    out: dict[str, Any] = {"instruction_md": "", "solution_patch": "", "feature_test_code": "",
                           "fail_to_pass": []}
    if task_dir is None:
        return out
    synthesized = _read_json_obj(task_dir / "synthesized.json")
    if synthesized is not None:
        f2p = synthesized.get("fail_to_pass")
        out.update(
            instruction_md=str(synthesized.get("instruction_md") or ""),
            solution_patch=str(synthesized.get("solution_patch") or ""),
            feature_test_code=str(synthesized.get("feature_test_code") or ""),
            fail_to_pass=[str(v) for v in f2p] if isinstance(f2p, list) else [],
        )
        return out
    for _number, path in reversed(_attempt_dirs(task_dir)):
        if not out["solution_patch"] and (path / "solution.patch").is_file():
            out["solution_patch"] = _read(path / "solution.patch")
        payload = path / "tests_payload"
        features = sorted(payload.glob("test_feature_*.py")) if payload.is_dir() else []
        if not out["feature_test_code"] and features:
            out["feature_test_code"] = _read(features[0])
            out["fail_to_pass"] = _read_list(payload / "fail_to_pass.json")
        if out["solution_patch"] and out["feature_test_code"]:
            break
    return out


def _blueprint_meta(task_dir: Path | None) -> dict[str, Any]:
    """Title/axis/difficulty/target_files from ``blueprint.json`` (fills gaps in DB metadata)."""
    data = _read_json_obj(task_dir / "blueprint.json") if task_dir is not None else None
    if data is None:
        return {}
    meta: dict[str, Any] = {k: data[k] for k in ("axis", "title", "difficulty")
                            if isinstance(data.get(k), str)}
    if isinstance(data.get("target_files"), list):
        meta["target_files"] = [str(v) for v in data["target_files"]]
    return meta


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _read_list(path: Path) -> list[str]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _truncate_log(data: bytes) -> str:
    if len(data) <= MAX_LOG_BYTES:
        return data.decode("utf-8", errors="replace")
    half = MAX_LOG_BYTES // 2
    return (data[:half].decode("utf-8", errors="replace")
            + f"\n\n... [truncated {len(data) - 2 * half} bytes] ...\n\n"
            + data[-half:].decode("utf-8", errors="replace"))


def _log_file(path_hint: str) -> Path | None:
    """A validation ``log_path`` (file or dir) resolved to a pytest.log under ARTIFACTS_DIR."""
    if not path_hint:
        return None
    path = Path(path_hint)
    if path.is_dir():
        path = path / "pytest.log"
    artifacts = Path(get_settings().artifacts_dir)
    return path if path.is_file() and _inside(path, artifacts) else None


def _evidence_log(session: Any, task_id: str, evidence: str) -> str:
    pipeline.require_task_id(task_id)
    if not EVIDENCE_RE.fullmatch(evidence):
        raise ConfigError(f"invalid evidence name {evidence!r}")
    artifacts = Path(get_settings().artifacts_dir)
    row = session.get(TaskRow, task_id)
    if evidence.startswith("stage1_attempt_"):
        if row is None or not row.run_id:
            raise NotFound(f"no Stage 1 attempts recorded for {task_id}")
        attempt = int(evidence.rsplit("_", 1)[1])
        base = pipeline.run_dir_for(row.run_id) / "tasks" / task_id / "attempts" / f"a{attempt}"
        parts = []
        precheck = _read_json_obj(base / "precheck.json")
        if precheck is not None:
            parts.append(_precheck_header(attempt, precheck).encode("utf-8"))
        for label, rel in (("collect", "collect.log"), ("oracle", "oracle/pytest.log"),
                           ("base", "base/pytest.log")):
            path = base / rel
            if path.is_file():
                parts.append(f"===== {label}: {rel} =====\n".encode()
                             + path.read_bytes())
        if not parts:
            raise NotFound(f"no logs for {task_id} {evidence}")
        return _truncate_log(b"\n".join(parts))

    rows = database.list_validation_rows(session, task_id)
    if evidence.startswith("mutant_"):
        mutant_id = evidence[len("mutant_"):]
        matching = [r for r in rows if r.mode == "mutant" and r.mutant_id == mutant_id]
        evidence_dir = artifacts / "validation_evidence" / task_id / evidence
    else:
        matching = [r for r in rows if r.mode == evidence]
        evidence_dir = artifacts / "validation_evidence" / task_id / evidence
    path = _log_file(matching[-1].log_path) if matching else None
    if path is None and (evidence_dir / "pytest.log").is_file():
        path = evidence_dir / "pytest.log"
    if path is None:
        raise NotFound(f"no {evidence} log for {task_id}")
    return _truncate_log(path.read_bytes())


def _precheck_header(attempt: int, data: dict[str, Any]) -> str:
    """Concise Stage 1 summary from ``precheck.json`` (present even if pytest never ran)."""
    passed = bool(data.get("patch_applies") and data.get("base_feature_failed")
                  and data.get("oracle_passed"))
    lines = [
        f"===== stage1 attempt {attempt}: precheck.json =====",
        f"status: {'passed' if passed else 'failed'}",
        f"patch_applies: {bool(data.get('patch_applies'))}",
        f"base_feature_failed: {bool(data.get('base_feature_failed'))}",
        f"oracle_passed: {bool(data.get('oracle_passed'))}",
        f"full_suite: {bool(data.get('full_suite'))}",
    ]
    summary = str(data.get("error_summary") or "").strip()
    lines.append(f"error_summary:\n{summary}" if summary else "error_summary: (none)")
    return "\n".join(lines) + "\n"


class _HealthCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._value: HealthResponse | None = None
        self._at = 0.0

    def get(self) -> HealthResponse:
        with self._lock:
            if self._value is not None and time.monotonic() - self._at < HEALTH_CACHE_SEC:
                return self._value
        settings = get_settings()
        value = HealthResponse(docker=sandbox_precheck.docker_available(),
                               harbor_version=_harbor_version(settings.harbor_bin),
                               base_commit=settings.click_base_commit,
                               llm_provider=settings.llm_provider,
                               llm_model=settings.llm_model,
                               release_tag=settings.click_release_tag)
        with self._lock:
            self._value, self._at = value, time.monotonic()
        return value


def _harbor_version(binary: str) -> str | None:
    try:
        proc = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=15,
                              shell=False, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"\d+\.\d+\.\d+\S*", proc.stdout + proc.stderr)
    return match.group(0) if proc.returncode == 0 and match else None


# --------------------------------------------------------------------------------------
# App factory
# --------------------------------------------------------------------------------------


def create_app(*, service: RunService | None = None, reindex_on_startup: bool = True) -> FastAPI:
    """Build the app. Tests inject a ``RunService`` with stubbed pipeline functions."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = database.get_engine()
        database.init_db(engine)
        if reindex_on_startup:
            try:
                database.reindex_from_artifacts()
            except Exception:  # noqa: BLE001 - a bad artifact must not stop the API
                logger.exception("reindex at startup failed")
        app.state.service = service or RunService(engine)
        yield

    app = FastAPI(title="Coding Task Factory — Control Room API", version="2",
                  lifespan=lifespan)
    app.state.health = _HealthCache()
    app.add_middleware(CORSMiddleware, allow_origins=list(get_settings().cors_origins),
                       allow_methods=["GET", "POST"],
                       allow_headers=["Content-Type", "Last-Event-ID"])

    @app.exception_handler(FactoryError)
    async def _factory_error(_req: Request, exc: FactoryError) -> JSONResponse:
        return JSONResponse(_error_body(type(exc).__name__, exc.message),
                            status_code=exc.http_status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_req: Request, exc: RequestValidationError) -> JSONResponse:
        details = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                            for e in exc.errors())
        return JSONResponse(_error_body("RequestValidationError", details or "invalid request"),
                            status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_req: Request, exc: StarletteHTTPException) -> JSONResponse:
        kind = "NotFound" if exc.status_code == 404 else "HTTPException"
        return JSONResponse(_error_body(kind, str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(_req: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", exc_info=exc)
        return JSONResponse(_error_body("InternalError", "internal server error"),
                            status_code=500)

    def svc(request: Request) -> RunService:
        return request.app.state.service

    # ---------------------------------------------------------------- health
    @app.get("/api/health", response_model=HealthResponse)
    def health(request: Request) -> HealthResponse:
        return request.app.state.health.get()

    # ---------------------------------------------------------------- runs
    @app.post("/api/runs", status_code=202, response_model=CreateRunResponse)
    def create_run(body: CreateRunRequest, request: Request) -> CreateRunResponse:
        settings = get_settings()
        if body.base_commit != settings.click_base_commit:
            raise ConfigError("base_commit must equal the pinned CLICK_BASE_COMMIT "
                              f"({settings.click_base_commit})")
        values: dict[str, Any] = body.model_dump(exclude_none=True)
        values["llm_mode"] = settings.llm_mode
        try:
            cfg = RunConfig.model_validate(values)
        except ValueError as exc:
            raise ConfigError(" ".join(str(exc).split())) from None
        run_id = svc(request).start_run(cfg)
        return CreateRunResponse(run_id=run_id)

    @app.get("/api/runs", response_model=list[RunSummary])
    def list_runs(request: Request) -> list[RunSummary]:
        with database.session_scope(svc(request).engine) as s:
            rows = list(s.scalars(select(RunRow).order_by(RunRow.created_at.desc(),
                                                          RunRow.id.desc())))
            return [_run_summary(s, r) for r in rows]

    @app.get("/api/runs/{run_id}", response_model=RunSummary)
    def get_run(run_id: str, request: Request) -> RunSummary:
        pipeline.require_run_id(run_id)
        with database.session_scope(svc(request).engine) as s:
            row = s.get(RunRow, run_id)
            if row is None:
                raise NotFound(f"run not found: {run_id}")
            return _run_summary(s, row)

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request,
                         last_event_id: str | None = Header(default=None)) -> StreamingResponse:
        pipeline.require_run_id(run_id)
        service = svc(request)
        path = pipeline.events_path(run_id)
        with database.session_scope(service.engine) as s:
            known = s.get(RunRow, run_id) is not None
        if not known and not path.parent.is_dir():
            raise NotFound(f"run not found: {run_id}")
        try:
            after = max(0, int(last_event_id)) if last_event_id else 0
        except ValueError:
            after = 0
        return StreamingResponse(_sse(request, service, run_id, path, after),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    # ---------------------------------------------------------------- tasks
    @app.get("/api/tasks", response_model=list[TaskSummary])
    def list_tasks(request: Request,
                   run_id: str | None = Query(default=None)) -> list[TaskSummary]:
        with database.session_scope(svc(request).engine) as s:
            query = select(TaskRow).order_by(TaskRow.id)
            if run_id is not None:
                query = query.where(TaskRow.run_id == pipeline.require_run_id(run_id))
            return [_task_summary(s, r) for r in s.scalars(query)]

    @app.get("/api/tasks/{task_id}", response_model=TaskDetail)
    def get_task(task_id: str, request: Request) -> TaskDetail:
        """Packaged tasks read the package; unpackaged ones (proposed, synthesized,
        precheck_failed, rejected) return DB metadata + Stage 1 attempts with
        ``package_path=None`` instead of 404. 404 only if the task is unknown."""
        with database.session_scope(svc(request).engine) as s:
            pkg = _find_package_dir(s, task_id)  # validates task_id (400 on bad input)
            row = s.get(TaskRow, task_id)
            if row is None and pkg is None:
                raise NotFound(f"task not found: {task_id}")
            validations = [_outcome(r) for r in database.list_validation_rows(s, task_id)]
            meta = _row_meta(row)
        run_task_dir = database.run_task_dir(meta.get("run_id"), task_id)
        meta = {**_blueprint_meta(run_task_dir), **{k: v for k, v in meta.items()
                                                    if v not in (None, "", [])}}
        common = {"task_id": task_id, "validations": validations,
                  "stage1_attempts": _stage1_attempts(run_task_dir), **meta}
        if pkg is not None:
            features = sorted((pkg / "tests").glob("test_feature_*.py"))
            return TaskDetail(
                task_toml=_read(pkg / "task.toml"),
                instruction_md=_read(pkg / "instruction.md"),
                solution_patch=_read(pkg / "solution" / "solution.patch"),
                feature_test_code=_read(features[0]) if features else "",
                fail_to_pass=_read_list(pkg / "tests" / "fail_to_pass.json"),
                pass_to_pass=_read_list(pkg / "tests" / "pass_to_pass.json"),
                package_path=str(pkg),
                **common,
            )
        return TaskDetail(task_toml="", pass_to_pass=[], package_path=None,
                          **_unpackaged_sources(run_task_dir), **common)

    @app.post("/api/tasks/{task_id}/validate", response_model=list[ValidationOutcome])
    def validate_task(task_id: str, request: Request) -> list[ValidationOutcome]:
        service = svc(request)
        with database.session_scope(service.engine) as s:
            pkg = _package_dir(s, task_id)
        return service.validate_task(task_id, pkg)

    @app.post("/api/tasks/{task_id}/mutate", response_model=list[ValidationOutcome])
    def mutate_task(task_id: str, request: Request) -> list[ValidationOutcome]:
        service = svc(request)
        with database.session_scope(service.engine) as s:
            pkg = _package_dir(s, task_id)
        return service.mutate_task(task_id, pkg)

    @app.get("/api/tasks/{task_id}/logs/{evidence}", response_class=PlainTextResponse)
    def task_logs(task_id: str, evidence: str, request: Request) -> PlainTextResponse:
        with database.session_scope(svc(request).engine) as s:
            text = _evidence_log(s, task_id, evidence)
        return PlainTextResponse(text, media_type="text/plain; charset=utf-8")

    @app.get("/api/tasks/{task_id}/export")
    def export_task(task_id: str, request: Request) -> Response:
        with database.session_scope(svc(request).engine) as s:
            pkg = _package_dir(s, task_id)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(p for p in pkg.rglob("*") if p.is_file()):
                zf.write(path, f"{task_id}/{path.relative_to(pkg).as_posix()}")
        return Response(buffer.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{task_id}.zip"'})

    return app


async def _sse(request: Request, service: RunService, run_id: str, path: Path,
               after: int) -> AsyncIterator[str]:
    """Replay ``events.jsonl`` after ``Last-Event-ID`` then tail it until the terminal event."""
    last_ping = time.monotonic()
    while True:
        for event in pipeline.read_events(path, after):
            after = event.seq
            yield f"id: {event.seq}\ndata: {event.model_dump_json()}\n\n"
            if pipeline.is_terminal_event(event):
                return
        if not service.is_active(run_id) and _run_finished(service, run_id):
            return  # finished without a terminal event (e.g. crashed process): stop tailing
        if await request.is_disconnected():
            return
        if time.monotonic() - last_ping >= SSE_PING_SEC:
            last_ping = time.monotonic()
            yield ": ping\n\n"
        await asyncio.sleep(SSE_POLL_SEC)


def _run_finished(service: RunService, run_id: str) -> bool:
    with database.session_scope(service.engine) as s:
        row = s.get(RunRow, run_id)
        return row is None or row.status in ("completed", "failed")


app = create_app()

__all__ = ["app", "create_app"]
