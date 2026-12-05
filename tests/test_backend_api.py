"""Backend routes (IMPLEMENTATION.md §5) with a stubbed pipeline (owner: Mrityunjay)."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import database
from backend import main as backend_main
from backend.service import RunService
from task_factory import pipeline
from task_factory.config import PINNED_BASE_COMMIT
from task_factory.harbor_writer import write_task_package
from task_factory.schemas import (
    PrecheckResult,
    RunEvent,
    SynthesizedTask,
    TaskStatus,
    ValidationOutcome,
)

TASK_ID = "click-00-manual-sample"
SEED_RUN = "run_20261129_090000"


def _outcome(mode: str, reward: float, *, mutant_id: str | None = None,
             log_path: str = "", accepted: bool = True,
             status: str = "ok") -> ValidationOutcome:
    return ValidationOutcome(task_id=TASK_ID, mode=mode, reward=reward, passed_feature=0,
                             total_feature=7, passed_regression=2434, total_regression=2434,
                             duration_sec=1.5, log_path=log_path, accepted=accepted,
                             status=status, mutant_id=mutant_id)  # type: ignore[arg-type]


def seed_run(run_id: str, task: SynthesizedTask, on_event=None) -> Path:  # type: ignore[no-untyped-def]
    """Write what run_pipeline() leaves on disk: package, state.json, events, run.json."""
    run_dir = pipeline.run_dir_for(run_id)
    sink = pipeline.EventSink(run_id, run_dir / "events.jsonl", on_event)
    sink.emit("run", "started")
    package = write_task_package(task, pipeline.default_tasks_dir(), overwrite=True)
    bp = task.blueprint
    record = pipeline._record(run_id, bp, TaskStatus.HARBOR_PASSED, package_path=str(package),
                              validations=[_outcome("harbor_nop", 0.0),
                                           _outcome("harbor_oracle", 1.0),
                                           _outcome("mutant", 0.5, mutant_id="m01"),
                                           _outcome("mutant", 1.0, mutant_id="m02",
                                                    accepted=False)])
    pipeline.save_state(run_dir, record)
    sink.emit("package", "packaged", task_id=TASK_ID, data={"status": "harbor_passed"})
    attempt = run_dir / "tasks" / TASK_ID / "attempts" / "a1"
    (attempt / "oracle").mkdir(parents=True)
    (attempt / "oracle" / "pytest.log").write_text("oracle passed\n", encoding="utf-8")
    (attempt / "collect.log").write_text("collected 7\n", encoding="utf-8")
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": run_id, "status": "completed",
        "config": {"base_commit": PINNED_BASE_COMMIT, "count": 1},
        "started_at": "2026-11-29T09:00:00+00:00",
        "finished_at": "2026-11-29T09:30:00+00:00"}), encoding="utf-8")
    sink.emit("run", "completed")
    return package


class FakePipeline:
    def __init__(self, task: SynthesizedTask) -> None:
        self.task = task
        self.release = threading.Event()
        self.release.set()
        self.calls: list = []
        self.validate_calls: list = []
        self.mutate_calls: list = []
        self.mutant_outcomes: list[ValidationOutcome] = [
            _outcome("mutant", 0.5, mutant_id="m01", accepted=True),
            _outcome("mutant", 0.0, mutant_id="m02", accepted=False, status="error"),
            _outcome("mutant", 1.0, mutant_id="m03", accepted=False),
        ]

    def run(self, cfg, on_event, *, run_id):  # type: ignore[no-untyped-def]
        self.calls.append((cfg, run_id))
        with pipeline.RunLock(run_id):
            assert self.release.wait(10)
            seed_run(run_id, self.task, on_event)

    def validate(self, package_path, *, run_id, sink):  # type: ignore[no-untyped-def]
        self.validate_calls.append((Path(package_path).name, run_id))
        sink.emit("harbor_nop", "reward 0.0", task_id=TASK_ID)
        return [_outcome("harbor_nop", 0.0), _outcome("harbor_oracle", 1.0)]

    def mutate(self, package_path, *, run_id, sink):  # type: ignore[no-untyped-def]
        self.mutate_calls.append((Path(package_path).name, run_id))
        sink.emit("mutate", "mutants evaluated", task_id=TASK_ID)
        return list(self.mutant_outcomes)


@pytest.fixture
def fake(sample_synthesized_task) -> FakePipeline:
    return FakePipeline(sample_synthesized_task)


@pytest.fixture
def client(fake: FakePipeline, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(backend_main.sandbox_precheck, "docker_available", lambda: True)
    monkeypatch.setattr(backend_main, "_harbor_version", lambda binary: "0.25.3")
    service = RunService(database.get_engine(), run_fn=fake.run, validate_fn=fake.validate,
                         mutate_fn=fake.mutate)
    with TestClient(backend_main.create_app(service=service)) as c:
        c.service = service  # type: ignore[attr-defined]
        yield c
    service.wait(10)
    database.dispose_engines()


@pytest.fixture
def seeded(sample_synthesized_task, fake, monkeypatch):  # type: ignore[no-untyped-def]
    seed_run(SEED_RUN, sample_synthesized_task)
    evidence = Path("artifacts/validation_evidence") / TASK_ID / "harbor_nop"
    evidence.mkdir(parents=True)
    (evidence / "pytest.log").write_bytes(b"nop log\n")
    monkeypatch.setattr(backend_main.sandbox_precheck, "docker_available", lambda: True)
    monkeypatch.setattr(backend_main, "_harbor_version", lambda binary: "0.25.3")
    service = RunService(database.get_engine(), run_fn=fake.run, validate_fn=fake.validate,
                         mutate_fn=fake.mutate)
    with TestClient(backend_main.create_app(service=service)) as c:  # reindexes on startup
        c.service = service  # type: ignore[attr-defined]
        yield c
    service.wait(10)
    database.dispose_engines()


def _body(**kw: object) -> dict:
    body = {"repo": "pallets/click", "base_commit": PINNED_BASE_COMMIT, "count": 1,
            "run_harbor": True}
    body.update(kw)
    return body


# --------------------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------------------


def test_create_run_202_then_completed(client: TestClient, fake: FakePipeline) -> None:
    resp = client.post("/api/runs", json=_body(axes=["testing-completion"]))
    assert resp.status_code == 202
    run_id = resp.json()["run_id"]
    assert resp.json()["status"] == "queued" and pipeline.RUN_ID_RE.fullmatch(run_id)
    client.service.wait(10)  # type: ignore[attr-defined]
    cfg, called_id = fake.calls[0]
    assert called_id == run_id and cfg.axes == ["testing-completion"] and cfg.count == 1

    detail = client.get(f"/api/runs/{run_id}").json()
    assert detail["status"] == "completed"
    assert detail["tasks_generated"] == 1 and detail["tasks_accepted"] == 1
    assert detail["tasks_rejected"] == 0 and detail["error"] is None
    assert detail["created_at"].endswith(("Z", "+00:00"))  # explicit UTC for the browser
    runs = client.get("/api/runs").json()
    assert runs[0]["run_id"] == run_id


@pytest.mark.parametrize("body", [
    _body(count=0), _body(count=16), _body(base_commit="abc"), _body(base_commit="0" * 40),
    _body(repo="pallets/flask"), _body(axes=["bug-fix"]), {"count": 1},
])
def test_create_run_invalid_input_is_400(client: TestClient, body: dict) -> None:
    resp = client.post("/api/runs", json=body)
    assert resp.status_code == 400
    assert set(resp.json()["error"]) == {"type", "message"}


def test_second_run_while_active_is_409(client: TestClient, fake: FakePipeline) -> None:
    fake.release.clear()
    first = client.post("/api/runs", json=_body())
    assert first.status_code == 202
    second = client.post("/api/runs", json=_body())
    assert second.status_code == 409 and second.json()["error"]["type"] == "RunConflict"
    blocked = client.post(f"/api/tasks/{TASK_ID}/validate")
    assert blocked.status_code in (404, 409)
    fake.release.set()
    client.service.wait(10)  # type: ignore[attr-defined]
    assert client.post("/api/runs", json=_body()).status_code == 202


def test_cli_run_lock_blocks_backend(client: TestClient) -> None:
    with pipeline.RunLock("run_20261129_111111"):
        resp = client.post("/api/runs", json=_body())
    assert resp.status_code == 409


def test_failed_run_records_error(client: TestClient, fake: FakePipeline) -> None:
    from task_factory.errors import SandboxError

    def boom(cfg, on_event, *, run_id):  # type: ignore[no-untyped-def]
        raise SandboxError("docker unavailable")

    client.service._run_fn = boom  # type: ignore[attr-defined]
    run_id = client.post("/api/runs", json=_body()).json()["run_id"]
    client.service.wait(10)  # type: ignore[attr-defined]
    detail = client.get(f"/api/runs/{run_id}").json()
    assert detail["status"] == "failed" and "docker unavailable" in detail["error"]
    # SSE for a run that failed before writing events ends instead of hanging.
    assert client.get(f"/api/runs/{run_id}/events").text == ""


# --------------------------------------------------------------------------------------
# SSE
# --------------------------------------------------------------------------------------


def _frames(text: str) -> list[dict]:
    frames = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "data" in lines:
            frames.append({"id": int(lines["id"]), "data": json.loads(lines["data"])})
    return frames


def test_sse_replays_and_closes_on_terminal_event(seeded: TestClient) -> None:
    resp = seeded.get(f"/api/runs/{SEED_RUN}/events")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    frames = _frames(resp.text)
    assert [f["id"] for f in frames] == [1, 2, 3]
    assert all(f["id"] == f["data"]["seq"] for f in frames)
    assert frames[-1]["data"]["stage"] == "run" and frames[-1]["data"]["message"] == "completed"
    assert "event:" not in resp.text  # default event type -> EventSource.onmessage
    resumed = _frames(seeded.get(f"/api/runs/{SEED_RUN}/events",
                                 headers={"Last-Event-ID": "2"}).text)
    assert [f["id"] for f in resumed] == [3]


def test_sse_unknown_run(seeded: TestClient) -> None:
    assert seeded.get("/api/runs/run_20200101_000000/events").status_code == 404
    assert seeded.get("/api/runs/..%2Fsecrets/events").status_code in (400, 404)


# --------------------------------------------------------------------------------------
# Tasks
# --------------------------------------------------------------------------------------


def test_list_tasks_with_rewards_and_filter(seeded: TestClient) -> None:
    tasks = seeded.get("/api/tasks").json()
    assert len(tasks) == 1
    t = tasks[0]
    assert t["task_id"] == TASK_ID and t["run_id"] == SEED_RUN
    assert t["status"] == "harbor_passed" and t["target_files"] == ["src/click/testing.py"]
    assert (t["nop_reward"], t["oracle_reward"]) == (0.0, 1.0)
    assert (t["mutation_killed"], t["mutation_total"]) == (1, 2)
    assert seeded.get(f"/api/tasks?run_id={SEED_RUN}").json() == tasks
    assert seeded.get("/api/tasks?run_id=run_20200101_000000").json() == []
    assert seeded.get("/api/tasks?run_id=bogus").status_code == 400


def test_task_detail_reads_package(seeded: TestClient, sample_synthesized_task) -> None:
    d = seeded.get(f"/api/tasks/{TASK_ID}").json()
    assert d["instruction_md"].strip() == sample_synthesized_task.instruction_md.strip()
    assert d["solution_patch"].startswith("diff --git")
    assert "def test_" in d["feature_test_code"]
    assert d["fail_to_pass"] == sorted(sample_synthesized_task.fail_to_pass)
    assert len(d["pass_to_pass"]) == len(sample_synthesized_task.pass_to_pass)
    assert 'task_id = "click-00-manual-sample"' in d["task_toml"]
    assert [v["mode"] for v in d["validations"]] == ["harbor_nop", "harbor_oracle", "mutant",
                                                     "mutant"]


@pytest.mark.parametrize("bad", ["..", "click-00-..", "CLICK-00-X", "click-00-a%2F..%2Fb"])
def test_task_id_path_traversal_rejected(seeded: TestClient, bad: str) -> None:
    resp = seeded.get(f"/api/tasks/{bad}")
    assert resp.status_code in (400, 404)
    assert "error" in resp.json()


def test_unknown_task_404(seeded: TestClient) -> None:
    resp = seeded.get("/api/tasks/click-42-missing")
    assert resp.status_code == 404 and resp.json()["error"]["type"] == "NotFound"


def test_validate_endpoint(seeded: TestClient, fake: FakePipeline) -> None:
    resp = seeded.post(f"/api/tasks/{TASK_ID}/validate")
    assert resp.status_code == 200
    assert [o["mode"] for o in resp.json()] == ["harbor_nop", "harbor_oracle"]
    name, run_id = fake.validate_calls[0]
    assert name == TASK_ID and pipeline.RUN_ID_RE.fullmatch(run_id)
    events = pipeline.read_events(pipeline.events_path(run_id))
    assert events[0].message == "started" and events[-1].message == "completed"
    assert seeded.post("/api/tasks/click-42-missing/validate").status_code == 404


def test_logs_endpoint(seeded: TestClient) -> None:
    resp = seeded.get(f"/api/tasks/{TASK_ID}/logs/harbor_nop")
    assert resp.status_code == 200 and resp.text == "nop log\n"
    assert resp.headers["content-type"].startswith("text/plain")
    stage1 = seeded.get(f"/api/tasks/{TASK_ID}/logs/stage1_attempt_1").text
    assert "collected 7" in stage1 and "oracle passed" in stage1
    assert seeded.get(f"/api/tasks/{TASK_ID}/logs/harbor_oracle").status_code == 404
    assert seeded.get(f"/api/tasks/{TASK_ID}/logs/stage1_attempt_9").status_code == 404
    assert seeded.get(f"/api/tasks/{TASK_ID}/logs/..%2F..%2Fsecret").status_code in (400, 404)
    assert seeded.get(f"/api/tasks/{TASK_ID}/logs/pytest").status_code == 400


def test_logs_are_truncated(seeded: TestClient) -> None:
    big = Path("artifacts/validation_evidence") / TASK_ID / "harbor_nop" / "pytest.log"
    big.write_bytes(b"a" * (backend_main.MAX_LOG_BYTES + 10_000) + b"END")
    text = seeded.get(f"/api/tasks/{TASK_ID}/logs/harbor_nop").text
    assert "[truncated" in text and text.endswith("END")
    assert len(text.encode()) < backend_main.MAX_LOG_BYTES + 200


def test_export_zip_contains_package_only(seeded: TestClient) -> None:
    resp = seeded.get(f"/api/tasks/{TASK_ID}/export")
    assert resp.status_code == 200 and resp.headers["content-type"] == "application/zip"
    assert f'filename="{TASK_ID}.zip"' in resp.headers["content-disposition"]
    names = set(zipfile.ZipFile(io.BytesIO(resp.content)).namelist())
    assert f"{TASK_ID}/task.toml" in names and f"{TASK_ID}/solution/solution.patch" in names
    assert not any("validation_evidence" in n or "runs/" in n for n in names)
    assert len(names) == 11


def test_reindex_rebuilds_from_artifacts(seeded: TestClient) -> None:
    counts = database.reindex_from_artifacts()
    assert counts == {"runs": 1, "tasks": 1, "packages": 1}
    assert len(seeded.get("/api/tasks").json()) == 1


def test_stale_cli_lock_recovers_on_start_run_and_reindex(client: TestClient,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    lock = pipeline.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"run_id": "run_20261129_111111", "pid": 99999999}),
                    encoding="utf-8")
    run_dir = pipeline.run_dir_for("run_20261129_111111")
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": "run_20261129_111111", "status": "running",
        "config": {"base_commit": PINNED_BASE_COMMIT, "count": 1},
        "started_at": "2026-11-29T11:11:11+00:00",
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "_is_pid_alive", lambda pid: pid != 99999999)

    database.reindex_from_artifacts()
    crashed = client.get("/api/runs/run_20261129_111111").json()
    assert crashed["status"] == "failed" and "interrupted" in crashed["error"]

    resp = client.post("/api/runs", json=_body())
    assert resp.status_code == 202
    client.service.wait(10)  # type: ignore[attr-defined]


def test_validate_while_run_active_is_409(seeded: TestClient, fake: FakePipeline) -> None:
    fake.release.clear()
    try:
        assert seeded.post("/api/runs", json=_body()).status_code == 202
        resp = seeded.post(f"/api/tasks/{TASK_ID}/validate")
        assert resp.status_code == 409 and resp.json()["error"]["type"] == "RunConflict"
    finally:
        fake.release.set()
        seeded.service.wait(10)  # type: ignore[attr-defined]


def test_mutate_endpoint_persists_replaces_and_handles_errors(
    seeded: TestClient, fake: FakePipeline,
) -> None:
    resp = seeded.post(f"/api/tasks/{TASK_ID}/mutate")
    assert resp.status_code == 200
    assert [o["mutant_id"] for o in resp.json()] == ["m01", "m02", "m03"]
    name, run_id = fake.mutate_calls[0]
    assert name == TASK_ID and pipeline.RUN_ID_RE.fullmatch(run_id)

    summary = seeded.get("/api/tasks").json()[0]
    # Only m01 (accepted=True) is counted as killed; crashed m02 (reward=0.0, status=error)
    # and surviving m03 (reward=1.0) are excluded.
    assert (summary["mutation_killed"], summary["mutation_total"]) == (1, 3)

    # Re-running /mutate replaces prior mutant rows rather than leaving stale mutants behind.
    fake.mutant_outcomes = [_outcome("mutant", 0.5, mutant_id="m01")]
    assert seeded.post(f"/api/tasks/{TASK_ID}/mutate").status_code == 200
    summary = seeded.get("/api/tasks").json()[0]
    assert (summary["mutation_killed"], summary["mutation_total"]) == (1, 1)

    database.reindex_from_artifacts()
    summary = seeded.get("/api/tasks").json()[0]
    assert (summary["mutation_killed"], summary["mutation_total"]) == (1, 1)

    assert seeded.post("/api/tasks/click-42-missing/mutate").status_code == 404
    assert seeded.post("/api/tasks/../mutate").status_code in (400, 404)

    fake.release.clear()
    try:
        assert seeded.post("/api/runs", json=_body()).status_code == 202
        conflict = seeded.post(f"/api/tasks/{TASK_ID}/mutate")
        assert conflict.status_code == 409 and conflict.json()["error"]["type"] == "RunConflict"
    finally:
        fake.release.set()
        seeded.service.wait(10)  # type: ignore[attr-defined]


def test_mutate_endpoint_maps_missing_mutation_tester_to_500(
    seeded: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(_name: str):  # type: ignore[no-untyped-def]
        raise pipeline.DependencyUnavailable("task_factory.mutation_tester is not available yet")

    monkeypatch.setattr(pipeline, "_dep", missing)
    seeded.service._mutate_fn = pipeline.mutate_one  # type: ignore[attr-defined]
    resp = seeded.post(f"/api/tasks/{TASK_ID}/mutate")
    assert resp.status_code == 500
    assert resp.json()["error"]["type"] == "DependencyUnavailable"


# --------------------------------------------------------------------------------------
# v2.1 backend completion: unpackaged task detail, summary fields, status sync,
# fresh-clone evidence, Stage 1 precheck fallback, live mutate sync, error paths
# --------------------------------------------------------------------------------------

FAILED_RUN = "run_20261129_100000"
FAILED_ID = "click-02-failed-sample"
REJECTED_ID = "click-03-rejected-sample"
FAILED_REASON = "click-02-failed-sample: no candidate passed Stage 1 after 4 generation(s)"


def _precheck(task_id: str, attempt: int, **fields: object) -> str:
    data = {"task_id": task_id, "attempt": attempt, "patch_applies": True, "fail_to_pass": [],
            "base_feature_failed": True, "oracle_passed": False, "full_suite": False,
            "error_summary": "", "duration_sec": 2.5}
    data.update(fields)
    return PrecheckResult.model_validate(data).model_dump_json(indent=2)


def seed_unpackaged(run_id: str, task: SynthesizedTask, task_id: str, status: TaskStatus,
                    reason: str, *, synthesized: bool = False) -> Path:
    """A task that never got a Harbor package: state.json, blueprint, Stage 1 attempts."""
    run_dir = pipeline.run_dir_for(run_id)
    bp = task.blueprint.model_copy(update={"task_id": task_id, "title": f"Title of {task_id}"})
    pipeline.save_state(run_dir, pipeline._record(run_id, bp, status, reject_reason=reason,
                                                  repair_attempts=3))
    task_dir = run_dir / "tasks" / task_id
    (task_dir / "blueprint.json").write_text(bp.model_dump_json(), encoding="utf-8")
    if synthesized:
        synth = task.model_copy(update={"blueprint": bp})
        (task_dir / "synthesized.json").write_text(synth.model_dump_json(), encoding="utf-8")
    a1 = task_dir / "attempts" / "a1"
    (a1 / "tests_payload").mkdir(parents=True)
    (a1 / "precheck.json").write_text(
        _precheck(task_id, 1, error_summary="oracle: 4/5 feature tests passed"), encoding="utf-8")
    (a1 / "solution.patch").write_text(task.solution_patch, encoding="utf-8")
    (a1 / "tests_payload" / "test_feature_failed.py").write_text(
        "def test_x():\n    assert False\n", encoding="utf-8")
    (a1 / "tests_payload" / "fail_to_pass.json").write_text(
        json.dumps(["tests/test_feature_failed.py::test_x"]), encoding="utf-8")
    a2 = task_dir / "attempts" / "a2"
    a2.mkdir(parents=True)
    (a2 / "precheck.json").write_text(_precheck(
        task_id, 2, patch_applies=False, base_feature_failed=False,
        error_summary="candidate rejected before execution:\n- src/click/core.py: SyntaxError"),
        encoding="utf-8")
    if not (run_dir / "run.json").is_file():
        (run_dir / "run.json").write_text(json.dumps({
            "run_id": run_id, "status": "completed",
            "config": {"base_commit": PINNED_BASE_COMMIT, "count": 2},
            "started_at": "2026-11-29T10:00:00+00:00",
            "finished_at": "2026-11-29T10:20:00+00:00"}), encoding="utf-8")
    return task_dir


@pytest.fixture
def mixed(seeded: TestClient, sample_synthesized_task):  # type: ignore[no-untyped-def]
    """Seeded packaged task + one precheck_failed and one rejected (synthesized) task."""
    seed_unpackaged(FAILED_RUN, sample_synthesized_task, FAILED_ID, TaskStatus.PRECHECK_FAILED,
                    FAILED_REASON)
    seed_unpackaged(FAILED_RUN, sample_synthesized_task, REJECTED_ID, TaskStatus.REJECTED,
                    "package guards: LeakageDetected", synthesized=True)
    database.reindex_from_artifacts()
    return seeded


def test_list_tasks_exposes_reject_reason_and_counts(mixed: TestClient,
                                                     sample_synthesized_task) -> None:
    tasks = {t["task_id"]: t for t in mixed.get("/api/tasks").json()}
    assert set(tasks) == {TASK_ID, FAILED_ID, REJECTED_ID}
    packaged = tasks[TASK_ID]
    assert packaged["reject_reason"] is None
    assert packaged["fail_to_pass_count"] == len(sample_synthesized_task.fail_to_pass)
    assert packaged["pass_to_pass_count"] == len(sample_synthesized_task.pass_to_pass)
    failed = tasks[FAILED_ID]
    assert (failed["status"], failed["reject_reason"]) == ("precheck_failed", FAILED_REASON)
    assert (failed["fail_to_pass_count"], failed["pass_to_pass_count"]) == (0, 0)
    rejected = tasks[REJECTED_ID]  # counts fall back to the run's synthesized.json
    assert rejected["reject_reason"] == "package guards: LeakageDetected"
    assert rejected["fail_to_pass_count"] == len(sample_synthesized_task.fail_to_pass)
    assert rejected["pass_to_pass_count"] == len(sample_synthesized_task.pass_to_pass)


def test_task_detail_for_precheck_failed_task_is_200(mixed: TestClient,
                                                     sample_synthesized_task) -> None:
    resp = mixed.get(f"/api/tasks/{FAILED_ID}")
    assert resp.status_code == 200
    d = resp.json()
    assert d["task_id"] == FAILED_ID and d["package_path"] is None
    assert (d["status"], d["reject_reason"]) == ("precheck_failed", FAILED_REASON)
    assert d["run_id"] == FAILED_RUN and d["repair_attempts"] == 3
    assert d["title"] == f"Title of {FAILED_ID}" and d["axis"] == "testing-completion"
    assert d["target_files"] == ["src/click/testing.py"]
    assert d["task_toml"] == "" and d["pass_to_pass"] == [] and d["validations"] == []
    assert d["instruction_md"] == ""  # synthesis never succeeded
    # Latest attempt with a patch (a1; a2 failed before producing one) and its test payload.
    assert d["solution_patch"] == sample_synthesized_task.solution_patch
    assert "def test_x" in d["feature_test_code"]
    assert d["fail_to_pass"] == ["tests/test_feature_failed.py::test_x"]
    attempts = d["stage1_attempts"]
    assert [a["attempt"] for a in attempts] == [1, 2]
    assert attempts[0]["patch_applies"] is True and attempts[0]["oracle_passed"] is False
    assert attempts[1]["patch_applies"] is False and "SyntaxError" in attempts[1]["error_summary"]
    assert set(attempts[0]) == {"attempt", "patch_applies", "base_feature_failed",
                                "oracle_passed", "full_suite", "error_summary", "duration_sec"}


def test_task_detail_for_rejected_task_uses_synthesized_json(mixed: TestClient,
                                                             sample_synthesized_task) -> None:
    d = mixed.get(f"/api/tasks/{REJECTED_ID}").json()
    assert d["package_path"] is None and d["status"] == "rejected"
    assert d["instruction_md"].strip() == sample_synthesized_task.instruction_md.strip()
    assert d["solution_patch"] == sample_synthesized_task.solution_patch
    assert d["feature_test_code"] == sample_synthesized_task.feature_test_code
    assert d["fail_to_pass"] == sample_synthesized_task.fail_to_pass
    assert d["pass_to_pass"] == []


def test_task_detail_for_packaged_task_has_metadata(mixed: TestClient) -> None:
    d = mixed.get(f"/api/tasks/{TASK_ID}").json()
    assert d["package_path"] is not None and d["task_toml"]
    assert (d["task_id"], d["run_id"], d["status"]) == (TASK_ID, SEED_RUN, "harbor_passed")
    assert d["reject_reason"] is None and d["target_files"] == ["src/click/testing.py"]
    assert d["stage1_attempts"] == []  # the seed's attempt has logs but no precheck.json
    assert mixed.get("/api/tasks/click-42-missing").status_code == 404


def test_unpackaged_task_actions_still_404(mixed: TestClient) -> None:
    for path in (f"/api/tasks/{FAILED_ID}/export", f"/api/tasks/{FAILED_ID}/validate"):
        resp = mixed.get(path) if path.endswith("export") else mixed.post(path)
        assert resp.status_code == 404 and resp.json()["error"]["type"] == "NotFound"


def test_stage1_log_falls_back_to_precheck_json(mixed: TestClient) -> None:
    early = mixed.get(f"/api/tasks/{FAILED_ID}/logs/stage1_attempt_2")
    assert early.status_code == 200
    assert "status: failed" in early.text and "patch_applies: False" in early.text
    assert "SyntaxError" in early.text
    first = mixed.get(f"/api/tasks/{FAILED_ID}/logs/stage1_attempt_1").text
    assert "oracle: 4/5 feature tests passed" in first
    assert mixed.get(f"/api/tasks/{FAILED_ID}/logs/stage1_attempt_5").status_code == 404
    # Packaged task with pytest logs but no precheck.json keeps the original behaviour.
    seeded_log = mixed.get(f"/api/tasks/{TASK_ID}/logs/stage1_attempt_1").text
    assert "collected 7" in seeded_log and "precheck.json" not in seeded_log


def _package_only(task: SynthesizedTask) -> Path:
    return write_task_package(task, pipeline.default_tasks_dir(), overwrite=True)


def _status(c: TestClient) -> tuple[str, str | None]:
    t = {x["task_id"]: x for x in c.get("/api/tasks").json()}[TASK_ID]
    return t["status"], t["reject_reason"]


def test_validate_syncs_task_status_and_survives_reindex(client: TestClient,
                                                         sample_synthesized_task) -> None:
    _package_only(sample_synthesized_task)
    database.reindex_from_artifacts()
    assert _status(client) == ("packaged", None)

    assert client.post(f"/api/tasks/{TASK_ID}/validate").status_code == 200
    assert _status(client) == ("harbor_passed", None)

    def failing(package_path, *, run_id, sink):  # type: ignore[no-untyped-def]
        return [_outcome("harbor_nop", 0.0), _outcome("harbor_oracle", 0.5, accepted=False)]

    client.service._validate_fn = failing  # type: ignore[attr-defined]
    assert client.post(f"/api/tasks/{TASK_ID}/validate").status_code == 200
    assert _status(client) == ("harbor_failed", "harbor nop/oracle not accepted")

    database.reindex_from_artifacts()  # validate runs replay oldest -> newest
    assert _status(client) == ("harbor_failed", "harbor nop/oracle not accepted")


def test_partial_harbor_results_keep_current_status(client: TestClient,
                                                    sample_synthesized_task) -> None:
    _package_only(sample_synthesized_task)
    database.reindex_from_artifacts()
    engine = client.service.engine  # type: ignore[attr-defined]
    database.add_validations(engine, [_outcome("harbor_nop", 0.0, accepted=False)])
    assert _status(client) == ("packaged", None)
    database.add_validations(engine, [_outcome("mutant", 0.5, mutant_id="m01")])
    assert _status(client) == ("packaged", None)


def _write_evidence(mode_dir: str, outcome: ValidationOutcome) -> None:
    folder = Path("artifacts/validation_evidence") / TASK_ID / mode_dir
    folder.mkdir(parents=True, exist_ok=True)
    payload = {**outcome.model_dump(mode="json"), "errors": [], "harbor_exit_code": 0}
    (folder / "outcome.json").write_text(json.dumps(payload), encoding="utf-8")


def test_fresh_clone_indexes_committed_evidence(client: TestClient,
                                                sample_synthesized_task) -> None:
    _package_only(sample_synthesized_task)  # no artifacts/runs: like a fresh clone
    _write_evidence("harbor_nop", _outcome("harbor_nop", 0.0))
    _write_evidence("harbor_oracle", _outcome("harbor_oracle", 1.0))
    _write_evidence("mutant_m01", _outcome("mutant", 0.5, mutant_id="m01"))
    broken = Path("artifacts/validation_evidence") / TASK_ID / "mutant_m02"
    broken.mkdir(parents=True)
    (broken / "outcome.json").write_text("{not json", encoding="utf-8")

    assert database.reindex_from_artifacts() == {"runs": 0, "tasks": 0, "packages": 1}
    t = client.get("/api/tasks").json()[0]
    assert (t["status"], t["reject_reason"], t["run_id"]) == ("harbor_passed", None, None)
    assert t["target_files"] == ["src/click/testing.py"]  # parsed from solution.patch
    assert (t["nop_reward"], t["oracle_reward"]) == (0.0, 1.0)
    assert (t["mutation_killed"], t["mutation_total"]) == (1, 1)
    modes = [v["mode"] for v in client.get(f"/api/tasks/{TASK_ID}").json()["validations"]]
    assert modes == ["harbor_nop", "harbor_oracle", "mutant"]

    _write_evidence("harbor_oracle", _outcome("harbor_oracle", 0.5, accepted=False))
    database.reindex_from_artifacts()
    assert _status(client) == ("harbor_failed", "harbor nop/oracle not accepted")


def test_patch_target_files_parsing() -> None:
    patch = ("diff --git a/src/click/core.py b/src/click/core.py\n--- a/src/click/core.py\n"
             "+++ b/src/click/core.py\n@@ -1 +1 @@\n-a\n+b\n"
             "diff --git a/src/click/types.py b/src/click/types.py\n"
             "+++ b/src/click/types.py\n")
    assert database.patch_target_files(patch) == ["src/click/core.py", "src/click/types.py"]
    assert database.patch_target_files("") == []


def test_mutate_event_syncs_task_mid_run(seeded: TestClient) -> None:
    run_dir = pipeline.run_dir_for(SEED_RUN)
    record = pipeline.load_state(run_dir, TASK_ID)
    assert record is not None
    record = record.model_copy(update={"validations": [
        _outcome("harbor_nop", 0.0), _outcome("harbor_oracle", 1.0),
        _outcome("mutant", 0.5, mutant_id="m01"), _outcome("mutant", 0.0, mutant_id="m02"),
        _outcome("mutant", 1.0, mutant_id="m03", accepted=False)]})
    pipeline.save_state(run_dir, record)

    def event(stage: str, data: dict) -> RunEvent:
        return RunEvent(seq=99, run_id=SEED_RUN, stage=stage, task_id=TASK_ID,  # type: ignore[arg-type]
                        message="x", timestamp=datetime.now(UTC), data=data)

    service = seeded.service  # type: ignore[attr-defined]
    service._on_event(event("synthesize", {}))  # no status, not mutate: no re-index
    summary = seeded.get("/api/tasks").json()[0]
    assert (summary["mutation_killed"], summary["mutation_total"]) == (1, 2)
    service._on_event(event("mutate", {"killed": 2, "total": 3}))
    summary = seeded.get("/api/tasks").json()[0]
    assert (summary["mutation_killed"], summary["mutation_total"]) == (2, 3)


def test_export_unknown_task_is_404(seeded: TestClient) -> None:
    resp = seeded.get("/api/tasks/click-42-missing/export")
    assert resp.status_code == 404 and resp.json()["error"]["type"] == "NotFound"


def test_validate_while_cli_lock_held_is_409(seeded: TestClient) -> None:
    with pipeline.RunLock("run_20261129_111111"):
        resp = seeded.post(f"/api/tasks/{TASK_ID}/validate")
    assert resp.status_code == 409 and resp.json()["error"]["type"] == "RunConflict"


def test_reindex_survives_unreadable_run_files(seeded: TestClient) -> None:
    for run_id, content in (("run_20261129_120000", "{not json"),
                            ("run_20261129_120001", "[1, 2, 3]")):
        run_dir = pipeline.run_dir_for(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "run.json").write_text(content, encoding="utf-8")
    bad_validate = pipeline.run_dir_for("run_20261129_120002")
    bad_validate.mkdir(parents=True, exist_ok=True)
    (bad_validate / "run.json").write_text(json.dumps({
        "kind": "validate", "run_id": "run_20261129_120002", "status": "completed"}),
        encoding="utf-8")
    (bad_validate / "validation.json").write_text("[{\"mode\": 42}]", encoding="utf-8")

    counts = database.reindex_from_artifacts()
    assert counts["tasks"] == 1 and counts["packages"] == 1
    tasks = seeded.get("/api/tasks").json()
    assert [t["task_id"] for t in tasks] == [TASK_ID] and tasks[0]["status"] == "harbor_passed"


def test_runs_endpoint_validation_and_sse_last_event_id_fallback(seeded: TestClient) -> None:
    bad_sha = seeded.post("/api/runs", json={"base_commit": "a" * 40})
    assert bad_sha.status_code == 400 and bad_sha.json()["error"]["type"] == "ConfigError"

    assert seeded.get("/api/runs/bad-id").status_code == 400
    assert seeded.get("/api/runs/run_20200101_000000").status_code == 404

    with seeded.stream(
        "GET", f"/api/runs/{SEED_RUN}/events", headers={"Last-Event-ID": "not-an-int"}
    ) as resp:
        body = "".join(resp.iter_text())
    assert resp.status_code == 200
    assert "id: 1\n" in body and "id: 2\n" in body


def test_task_logs_outside_artifacts_rejected_and_mutant_fallback(
    client: TestClient, sample_synthesized_task: SynthesizedTask, tmp_path: Path
) -> None:
    _package_only(sample_synthesized_task)
    database.reindex_from_artifacts()

    # Package without run_id cannot resolve Stage 1 attempts.
    no_s1 = client.get(f"/api/tasks/{TASK_ID}/logs/stage1_attempt_1")
    assert no_s1.status_code == 404

    # Paths outside ARTIFACTS_DIR in DB log_path are refused (must not leak host files).
    outside = tmp_path / "secret.log"
    outside.write_text("TOP SECRET", encoding="utf-8")
    database.add_validations(
        client.service.engine,  # type: ignore[attr-defined]
        [_outcome("harbor_nop", 0.0, log_path=str(outside))],
    )
    escape_resp = client.get(f"/api/tasks/{TASK_ID}/logs/harbor_nop")
    assert escape_resp.status_code == 404 and "TOP SECRET" not in escape_resp.text

    # Fallback to artifacts/validation_evidence/<task_id>/mutant_<id>/pytest.log works.
    mutant_dir = Path("artifacts/validation_evidence") / TASK_ID / "mutant_m01"
    mutant_dir.mkdir(parents=True, exist_ok=True)
    (mutant_dir / "pytest.log").write_text("mutant pytest log\n", encoding="utf-8")
    mutant_resp = client.get(f"/api/tasks/{TASK_ID}/logs/mutant_m01")
    assert mutant_resp.status_code == 200 and "mutant pytest log" in mutant_resp.text


def test_task_detail_skips_malformed_precheck_json(seeded: TestClient) -> None:
    attempts_dir = pipeline.run_dir_for(SEED_RUN) / "tasks" / TASK_ID / "attempts"
    (attempts_dir / "a2").mkdir(parents=True)
    (attempts_dir / "a2" / "precheck.json").write_text("{corrupt", encoding="utf-8")
    (attempts_dir / "a3").mkdir(parents=True)
    (attempts_dir / "a3" / "precheck.json").write_text(
        json.dumps({"oracle_passed": {"bad": 1}}), encoding="utf-8"
    )
    resp = seeded.get(f"/api/tasks/{TASK_ID}")
    assert resp.status_code == 200 and resp.json()["stage1_attempts"] == []


def test_service_worker_non_factory_error_and_action_failure_release_lock(
    client: TestClient, sample_synthesized_task: SynthesizedTask
) -> None:
    from task_factory.errors import HarborError

    done = threading.Event()

    def crash_run(cfg, on_event, run_id=None, tasks_dir=None):  # type: ignore[no-untyped-def]
        try:
            raise RuntimeError("unexpected crash")
        finally:
            done.set()

    client.service._run_fn = crash_run  # type: ignore[attr-defined]
    created = client.post("/api/runs", json={"base_commit": PINNED_BASE_COMMIT})
    assert created.status_code == 202
    run_id = created.json()["run_id"]
    assert done.wait(timeout=5)
    # Wait briefly for worker thread finally-block to finish updating DB and clearing _busy.
    for _ in range(50):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] == "failed":
            break
        threading.Event().wait(0.02)
    assert run["status"] == "failed" and "RuntimeError: unexpected crash" in run["error"]
    assert not client.service.is_active(run_id)  # type: ignore[attr-defined]

    # Action failure (validate_task / mutate_task) returns 500, logs failed run, and releases lock.
    _package_only(sample_synthesized_task)
    database.reindex_from_artifacts()

    def boom_action(*_a, **_k):  # type: ignore[no-untyped-def]
        raise HarborError("harbor exploded")

    client.service._validate_fn = boom_action  # type: ignore[attr-defined]
    resp = client.post(f"/api/tasks/{TASK_ID}/validate")
    assert resp.status_code == 500 and resp.json()["error"]["type"] == "HarborError"
    assert pipeline.active_lock() is None

    # Subsequent run/mutate call is not blocked by stale _busy flag.
    client.service._mutate_fn = lambda *_a, **_k: [_outcome("mutant", 0.5, mutant_id="m01")]  # type: ignore[attr-defined]
    ok = client.post(f"/api/tasks/{TASK_ID}/mutate")
    assert ok.status_code == 200


def test_on_event_corrupt_state_and_database_edge_cases(
    seeded: TestClient, tmp_path: Path
) -> None:
    state_file = pipeline.run_dir_for(SEED_RUN) / "tasks" / TASK_ID / "state.json"
    state_file.write_text("{corrupt state", encoding="utf-8")

    event = RunEvent(
        seq=100,
        run_id=SEED_RUN,
        stage="package",
        task_id=TASK_ID,
        message="packaged",
        timestamp=datetime.now(UTC),
        data={"status": "packaged"},
    )
    seeded.service._on_event(event)  # type: ignore[attr-defined]

    engine = seeded.service.engine  # type: ignore[attr-defined]
    assert database.replace_mutant_validations(
        engine, "click-99-unknown", [_outcome("mutant", 0.5, mutant_id="m01")]
    ) is None
    assert database.index_run(engine, "run_20261129_235959") == 0
