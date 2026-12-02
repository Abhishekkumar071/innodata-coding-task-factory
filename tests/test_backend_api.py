"""Backend routes (IMPLEMENTATION.md §5) with a stubbed pipeline (owner: Mrityunjay)."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import database
from backend import main as backend_main
from backend.service import RunService
from task_factory import pipeline
from task_factory.config import PINNED_BASE_COMMIT
from task_factory.harbor_writer import write_task_package
from task_factory.schemas import SynthesizedTask, TaskStatus, ValidationOutcome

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
