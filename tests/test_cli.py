"""Tests for task_factory/cli.py and __main__.py (owner: Mrityunjay).

The pipeline is stubbed where a command would otherwise need Docker, Harbor or an LLM.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from task_factory import cli, pipeline
from task_factory.config import PINNED_BASE_COMMIT
from task_factory.schemas import RunResult, TaskRecord, ValidationOutcome

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict | None, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, (json.loads(out) if out.strip() else None), err


def test_help_lists_all_commands(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for command in ("doctor", "analyze", "generate", "validate", "mutate", "report"):
        assert command in out


def test_python_dash_m_entrypoint() -> None:
    proc = subprocess.run([sys.executable, "-m", "task_factory", "--help"], cwd=REPO_ROOT,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "generate" in proc.stdout


def test_command_is_required(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2


# --------------------------------------------------------------------------------------
# generate
# --------------------------------------------------------------------------------------


def _result(cfg, accepted: int = 5) -> RunResult:  # type: ignore[no-untyped-def]
    now = datetime.now(UTC)
    ok, bad = ("harbor_passed", "harbor_failed") if cfg.run_harbor else ("packaged", "rejected")
    tasks = [TaskRecord(task_id=f"click-0{i}-t", run_id="run_20261129_000000",
                        axis="context-envvar", title="t", difficulty="easy", target_files=[],
                        status=ok if i <= accepted else bad)
             for i in range(1, 6)]
    return RunResult(run_id="run_20261129_000000", status="completed", config=cfg, tasks=tasks,
                     started_at=now, finished_at=now)


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict:
    seen: dict = {}

    def fake_run(cfg, on_event=None, *, run_id=None, tasks_dir=None):  # type: ignore[no-untyped-def]
        seen.update(cfg=cfg, tasks_dir=tasks_dir, on_event=on_event)
        return _result(cfg, seen.get("accepted", 5))

    monkeypatch.setattr(pipeline, "run_pipeline", fake_run)
    return seen


def test_generate_maps_arguments_to_run_config(capsys, captured, tmp_path) -> None:
    code, out, _ = _run(capsys, "generate", "--repo", "pallets/click", "--commit",
                        PINNED_BASE_COMMIT, "--count", "5", "--out", str(tmp_path / "o"),
                        "--axes", "context-envvar,formatting-termui", "--axes",
                        "context-envvar", "--replay")
    assert code == 0 and out["run_id"] == "run_20261129_000000" and len(out["accepted"]) == 5
    cfg = captured["cfg"]
    assert cfg.base_commit == PINNED_BASE_COMMIT and cfg.count == 5
    assert cfg.axes == ["context-envvar", "formatting-termui"]
    assert cfg.llm_mode == "replay" and cfg.run_harbor and not cfg.run_mutations
    assert captured["tasks_dir"] == tmp_path / "o"


def test_generate_defaults(capsys, captured) -> None:
    code, _, _ = _run(capsys, "generate", "--no-harbor", "--mutations", "--resume",
                      "run_20261128_101010")
    cfg = captured["cfg"]
    assert code == 0
    assert cfg.base_commit == PINNED_BASE_COMMIT and cfg.llm_mode == "live"
    assert not cfg.run_harbor and cfg.run_mutations
    assert cfg.resume_run_id == "run_20261128_101010"
    assert captured["tasks_dir"] == pipeline.default_tasks_dir()


def test_generate_fails_when_target_not_met(capsys, captured) -> None:
    captured["accepted"] = 3
    code, out, _ = _run(capsys, "generate")
    assert code == 1 and len(out["accepted"]) == 3


@pytest.mark.parametrize("argv", [["--count", "20"], ["--count", "0"],
                                  ["--axes", "bug-fixes"], ["--commit", "abc123"]])
def test_generate_rejects_invalid_input(capsys, captured, argv) -> None:
    code, out, err = _run(capsys, "generate", *argv)
    assert code == 2 and out is None and "ConfigError" in err
    assert "cfg" not in captured


def test_generate_reports_run_failure(capsys, monkeypatch) -> None:
    from task_factory.errors import SandboxError

    def boom(*_a, **_k):  # type: ignore[no-untyped-def]
        raise SandboxError("docker unavailable")

    monkeypatch.setattr(pipeline, "run_pipeline", boom)
    code, out, err = _run(capsys, "generate")
    assert code == 1 and out is None and "SandboxError: docker unavailable" in err


# --------------------------------------------------------------------------------------
# validate
# --------------------------------------------------------------------------------------


def _outcome(task_id: str, mode: str, accepted: bool = True) -> ValidationOutcome:
    return ValidationOutcome(task_id=task_id, mode=mode, reward=0.0 if mode == "harbor_nop"
                             else 1.0, passed_feature=0, total_feature=3, passed_regression=1,
                             total_regression=1, duration_sec=1, log_path="l",
                             accepted=accepted, status="ok")


def test_validate_all_accepted(capsys, monkeypatch, sample_task_dir) -> None:
    monkeypatch.setattr(pipeline, "validate_existing", lambda d, cb: [
        _outcome("click-00-manual-sample", "harbor_nop"),
        _outcome("click-00-manual-sample", "harbor_oracle")])
    code, out, _ = _run(capsys, "validate", "--tasks", str(sample_task_dir.parent))
    assert code == 0 and out["ok"]


def test_validate_fails_on_rejection_or_missing_outcome(capsys, monkeypatch,
                                                        sample_task_dir) -> None:
    monkeypatch.setattr(pipeline, "validate_existing", lambda d, cb: [
        _outcome("click-00-manual-sample", "harbor_nop", accepted=False),
        _outcome("click-00-manual-sample", "harbor_oracle")])
    code, out, _ = _run(capsys, "validate", "--tasks", str(sample_task_dir.parent))
    assert code == 1 and not out["ok"]
    monkeypatch.setattr(pipeline, "validate_existing", lambda d, cb: [])  # invalid package
    code, out, _ = _run(capsys, "validate", "--tasks", str(sample_task_dir.parent))
    assert code == 1 and out["tasks"] == {"click-00-manual-sample": {}}


def test_validate_missing_or_empty_dir(capsys, tmp_path) -> None:
    code, _, err = _run(capsys, "validate", "--tasks", str(tmp_path / "missing"))
    assert code == 1 and "NotFound" in err
    (tmp_path / "empty").mkdir()
    code, _, err = _run(capsys, "validate", "--tasks", str(tmp_path / "empty"))
    assert code == 1 and "no task packages" in err


# --------------------------------------------------------------------------------------
# doctor / analyze / mutate / report
# --------------------------------------------------------------------------------------


def test_doctor_all_green(capsys, monkeypatch) -> None:
    def probe(args):  # type: ignore[no-untyped-def]
        return True, "harbor 0.25.3" if args[0] == "harbor" else "ok"

    monkeypatch.setattr(cli, "_probe", probe)
    monkeypatch.setattr(pipeline, "missing_dependencies", lambda cfg: [])
    code, out, err = _run(capsys, "doctor")
    assert code == 0 and out["ok"] and out["failed"] == []
    assert {c["name"] for c in out["checks"]} >= {"python", "config", "git", "docker",
                                                  "harbor", "disk", "lf-integrity"}
    assert "OK" in err


def test_doctor_reports_failures(capsys, monkeypatch, tmp_path) -> None:
    def probe(args):  # type: ignore[no-untyped-def]
        if args[0] == "docker":
            return False, "daemon not running"
        return True, "harbor 0.24.0" if args[0] == "harbor" else "ok"

    monkeypatch.setattr(cli, "_probe", probe)
    bad = tmp_path / "artifacts" / "tasks" / "click-01-x"
    bad.mkdir(parents=True)
    (bad / "test.sh").write_bytes(b"\xef\xbb\xbf#!/bin/bash\r\n")
    code, out, _ = _run(capsys, "doctor")
    assert code == 1
    assert set(out["failed"]) >= {"docker", "harbor", "lf-integrity"}
    lf = next(c for c in out["checks"] if c["name"] == "lf-integrity")
    assert "UTF-8 BOM" in lf["detail"] and "CR line endings" in lf["detail"]


def test_analyze_without_repo_analyzer(capsys, monkeypatch) -> None:
    def missing(name):  # type: ignore[no-untyped-def]
        raise pipeline.DependencyUnavailable(f"task_factory.{name} is not available yet")

    monkeypatch.setattr(pipeline, "_dep", missing)
    code, _, err = _run(capsys, "analyze")
    assert code == 1 and "task_factory.repo_analyzer is not available yet" in err


def test_analyze_prints_counts(capsys, monkeypatch) -> None:
    from types import SimpleNamespace

    from task_factory.schemas import RepoSnapshot, SymbolInfo

    snapshot = RepoSnapshot(base_commit=PINNED_BASE_COMMIT, mirror_path="m",
                            source_files=["src/click/core.py"], test_files=["tests/t.py"],
                            symbols=[SymbolInfo(qualname="click.core", kind="module",
                                                file="src/click/core.py", lineno=1)])
    fake = SimpleNamespace(ensure_mirror=lambda: Path("m"), analyze_repo=lambda m, s: snapshot)
    monkeypatch.setattr(pipeline, "_dep", lambda name: fake)
    code, out, _ = _run(capsys, "analyze")
    assert code == 0 and out["symbols"] == 1 and out["symbols_by_kind"] == {"module": 1}


def test_mutate_rejects_bad_task_dir(capsys, tmp_path) -> None:
    code, _, err = _run(capsys, "mutate", "--task", str(tmp_path / "../etc"))
    assert code == 2 and "ConfigError" in err


def test_mutate_happy_path_and_missing_dir(capsys, monkeypatch, sample_task_dir,
                                           tmp_path) -> None:
    from types import SimpleNamespace

    code, _, err = _run(capsys, "mutate", "--task", str(tmp_path / "click-99-missing"))
    assert code == 1 and "task package not found" in err

    outcomes = [
        ValidationOutcome(task_id=sample_task_dir.name, mode="mutant", reward=0.5,
                          passed_feature=3, total_feature=7, passed_regression=10,
                          total_regression=10, duration_sec=1.0, log_path="m1",
                          mutant_id="m01", accepted=True, status="ok"),
        ValidationOutcome(task_id=sample_task_dir.name, mode="mutant", reward=0.0,
                          passed_feature=0, total_feature=7, passed_regression=0,
                          total_regression=10, duration_sec=1.0, log_path="m2",
                          mutant_id="m02", accepted=False, status="error"),
        ValidationOutcome(task_id=sample_task_dir.name, mode="mutant", reward=1.0,
                          passed_feature=7, total_feature=7, passed_regression=10,
                          total_regression=10, duration_sec=1.0, log_path="m3",
                          mutant_id="m03", accepted=False, status="ok"),
    ]
    fake_tester = SimpleNamespace(run_mutations=lambda d, r, max_mutants=3: outcomes)
    monkeypatch.setattr(pipeline, "_dep", lambda name: fake_tester)
    code, out, _ = _run(capsys, "mutate", "--task", str(sample_task_dir), "--max-mutants", "3")
    assert code == 0 and out["killed"] == 1 and out["total"] == 3


def test_report_lists_runs(capsys) -> None:
    sink = pipeline.EventSink("run_20261129_010101",
                              pipeline.events_path("run_20261129_010101"))
    sink.emit("run", "started")
    (pipeline.run_dir_for("run_20261129_010101") / "run.json").write_text(
        json.dumps({"status": "completed"}), encoding="utf-8")
    code, out, _ = _run(capsys, "report")
    assert code == 0 and out["runs"][0]["run_id"] == "run_20261129_010101"
    assert out["runs"][0]["status"] == "completed"


def test_report_reindex(capsys) -> None:
    from backend import database

    code, out, _ = _run(capsys, "report", "--reindex")
    database.dispose_engines()
    assert code == 0 and out["reindexed"] == {"runs": 0, "tasks": 0, "packages": 0}


def test_doctor_and_validate_run_without_api_key(
    capsys, monkeypatch: pytest.MonkeyPatch, sample_task_dir: Path,
) -> None:
    from task_factory.config import get_settings

    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("LLM_MODE", "live")
    get_settings.cache_clear()
    monkeypatch.setattr(cli, "_probe",
                        lambda args: (True, "harbor 0.25.3" if args[0] == "harbor" else "ok"))
    monkeypatch.setattr(pipeline, "missing_dependencies", lambda _cfg: [])
    code, doc_out, _ = _run(capsys, "doctor")
    assert code == 0 and doc_out["ok"]

    monkeypatch.setattr(pipeline, "validate_existing", lambda _d, _cb: [
        _outcome(sample_task_dir.name, "harbor_nop"),
        _outcome(sample_task_dir.name, "harbor_oracle"),
    ])
    code, val_out, _ = _run(capsys, "validate", "--tasks", str(sample_task_dir.parent))
    assert code == 0 and val_out["ok"]


def test_doctor_reports_config_error(capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    from task_factory.errors import ConfigError

    monkeypatch.setattr(cli, "_probe", lambda _args: (True, "ok"))
    monkeypatch.setattr(cli, "get_settings", lambda: (_ for _ in ()).throw(ConfigError("bad env")))
    code, out, _ = _run(capsys, "doctor")
    assert code == 1 and "config" in out["failed"]
    cfg_check = next(c for c in out["checks"] if c["name"] == "config")
    assert not cfg_check["ok"] and "bad env" in cfg_check["detail"]


def test_report_tolerates_corrupt_run_json(capsys) -> None:
    run_dir = pipeline.run_dir_for("run_20261129_010102")
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text("{corrupt json", encoding="utf-8")
    code, out, _ = _run(capsys, "report")
    assert code == 0 and out["runs"][0] == {
        "run_id": "run_20261129_010102",
        "status": "unreadable",
        "kind": "generate",
        "tasks": 0,
        "statuses": [],
    }


def test_validate_propagates_harbor_error(
    capsys, monkeypatch: pytest.MonkeyPatch, sample_task_dir: Path
) -> None:
    from task_factory.errors import HarborError

    def boom(*_a, **_k):  # type: ignore[no-untyped-def]
        raise HarborError("harbor binary crashed")

    monkeypatch.setattr(pipeline, "validate_existing", boom)
    code, out, err = _run(capsys, "validate", "--tasks", str(sample_task_dir.parent))
    assert code == 1 and out is None and "HarborError: harbor binary crashed" in err


def test_main_keyboard_interrupt_returns_130(capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(*_a, **_k):  # type: ignore[no-untyped-def]
        raise KeyboardInterrupt

    monkeypatch.setattr(pipeline, "run_pipeline", interrupt)
    code = cli.main(["generate"])
    captured = capsys.readouterr()
    assert code == 130 and "interrupted" in captured.err
