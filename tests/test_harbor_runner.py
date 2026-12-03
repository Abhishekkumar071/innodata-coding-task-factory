"""harbor_runner tests. Default CI never needs Docker or the Harbor CLI: a fake ``harbor``
replays the recorded Gate 1 jobs in tests/fixtures/harbor_output/."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from task_factory import harbor_runner as hr
from task_factory.config import PINNED_BASE_COMMIT, get_settings
from task_factory.errors import ConfigError, HarborError
from task_factory.schemas import (
    FeatureBlueprint,
    RunConfig,
    RunResult,
    TaskRecord,
    TaskStatus,
    ValidationOutcome,
    VerifierSummary,
)
from tests.conftest import REPO_ROOT, SAMPLE_TASK_ID

HARBOR_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "harbor_output"
RUN_ID = "run_20261129_100000"
# Captured before the autouse settings fixture clears env vars (live smoke test only).
_LIVE_HARBOR_BIN = os.environ.get("HARBOR_BIN") or shutil.which("harbor")

EVIDENCE_FILES = {
    "reward.txt",
    "verifier_summary.json",
    "test_results.json",
    "pytest.log",
    "test-stdout.txt",
    "trial.log",
    "trial_result.json",
    "job_result.json",
    "job.log",
    "harbor_cli.log",
    "outcome.json",
}


class FakeHarbor:
    """Stands in for ``subprocess.run``: answers ``--version`` and replays recorded jobs."""

    def __init__(self) -> None:
        self.version = "0.25.0"
        self.returncode = 0
        self.produce_output = True
        self.run_error: BaseException | None = None
        self.version_error: BaseException | None = None
        self.mutators: dict[str, Callable[[Path], None]] = {}
        self.delay = 0.0
        self.calls: list[list[str]] = []
        self.run_kwargs: list[dict] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if len(cmd) == 2 and cmd[1] == "--version":
            if self.version_error:
                raise self.version_error
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.version}\n", stderr="")
        if len(cmd) < 2 or cmd[1] != "run":  # best-effort probes (docker, git): "unavailable"
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unavailable")
        self.run_kwargs.append(kwargs)
        if self.run_error:
            raise self.run_error
        if self.delay:
            time.sleep(self.delay)
        agent = cmd[cmd.index("-a") + 1]
        out_dir = Path(cmd[cmd.index("-o") + 1])
        if self.produce_output:
            (job,) = [d for d in (HARBOR_FIXTURE / agent).iterdir() if d.is_dir()]
            shutil.copytree(job, out_dir / job.name)
            (trial,) = [d for d in (out_dir / job.name).iterdir() if d.is_dir()]
            if agent in self.mutators:
                self.mutators[agent](trial)
        return subprocess.CompletedProcess(cmd, self.returncode, stdout="harbor ok\n", stderr="")


@pytest.fixture(autouse=True)
def fresh_harbor_state():
    hr.reset_harbor_state()
    yield
    hr.reset_harbor_state()


@pytest.fixture
def fake_harbor(monkeypatch) -> FakeHarbor:
    fake = FakeHarbor()
    monkeypatch.setattr(hr.subprocess, "run", fake)
    return fake


def _evidence_dir(mode: str) -> Path:
    return get_settings().artifacts_dir / "validation_evidence" / SAMPLE_TASK_ID / mode


def _outcome_json(mode: str) -> dict:
    return json.loads((_evidence_dir(mode) / "outcome.json").read_text(encoding="utf-8"))


def _edit_summary(trial: Path, **changes) -> None:
    path = trial / "verifier" / "verifier_summary.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")
    if "reward" in changes:
        _set_rewards(trial, changes["reward"])


def _set_rewards(trial: Path, reward: float) -> None:
    (trial / "verifier" / "reward.txt").write_text(f"{reward}\n", encoding="utf-8")
    result_path = trial / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["verifier_result"]["rewards"]["reward"] = reward
    result_path.write_text(json.dumps(result), encoding="utf-8")


def _edit_trial_result(trial: Path, **changes) -> None:
    path = trial / "result.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")


# --------------------------------------------------------------------------------------
# Happy path on the recorded Gate 1 jobs
# --------------------------------------------------------------------------------------


def test_recorded_fixture_is_valid_harbor_output():
    for mode in ("nop", "oracle"):
        (job,) = [d for d in (HARBOR_FIXTURE / mode).iterdir() if d.is_dir()]
        (trial,) = [d for d in job.iterdir() if d.is_dir()]
        assert trial.name.startswith(f"{SAMPLE_TASK_ID}__")
        summary_path = trial / "verifier" / "verifier_summary.json"
        VerifierSummary.model_validate_json(summary_path.read_text(encoding="utf-8"))
        result = json.loads((trial / "result.json").read_text(encoding="utf-8"))
        assert result["exception_info"] is None
        assert result["verifier_environment_mode"] == "shared"
        for path in job.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf"), path


def test_validate_task_happy_path(sample_task_dir, fake_harbor):
    outcomes = hr.validate_task(sample_task_dir, RUN_ID)

    assert [o.mode for o in outcomes] == ["harbor_nop", "harbor_oracle"]
    nop, oracle = outcomes
    assert (nop.accepted, nop.status, nop.reward) == (True, "ok", 0.0)
    assert (nop.passed_feature, nop.total_feature) == (0, 7)
    assert (nop.passed_regression, nop.total_regression) == (2434, 2434)
    assert (oracle.accepted, oracle.status, oracle.reward) == (True, "ok", 1.0)
    assert (oracle.passed_feature, oracle.total_feature) == (7, 7)
    assert (oracle.passed_regression, oracle.total_regression) == (2434, 2434)
    assert nop.task_id == oracle.task_id == SAMPLE_TASK_ID
    assert nop.mutant_id is None and nop.duration_sec >= 0

    settings = get_settings()
    for outcome in outcomes:
        evidence = _evidence_dir(outcome.mode)
        assert {p.name for p in evidence.iterdir()} == EVIDENCE_FILES
        for path in evidence.iterdir():
            data = path.read_bytes()
            assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf"), path
        assert outcome.log_path == (evidence / "pytest.log").as_posix()
        out_dir = settings.artifacts_dir / "harbor_runs" / RUN_ID / SAMPLE_TASK_ID / outcome.mode
        assert len([d for d in out_dir.iterdir() if d.is_dir()]) == 1
        assert _outcome_json(outcome.mode)["errors"] == []


def test_harbor_command_shape(sample_task_dir, fake_harbor):
    hr.validate_task(sample_task_dir, RUN_ID)
    runs = [c for c in fake_harbor.calls if c[1] == "run"]
    assert len(runs) == 2
    pairs = (("nop", "harbor_nop"), ("oracle", "harbor_oracle"))
    for cmd, (agent, mode) in zip(runs, pairs, strict=True):
        out_dir = (
            get_settings().artifacts_dir / "harbor_runs" / RUN_ID / SAMPLE_TASK_ID / mode
        ).resolve()
        assert cmd == [
            "harbor", "run", "-p", str(sample_task_dir.resolve()), "-a", agent, "-k", "1",
            "-o", str(out_dir), "--no-delete", "-y", "-q",
        ]
    for kwargs in fake_harbor.run_kwargs:
        assert kwargs["shell"] is False and kwargs["capture_output"] is True
        assert kwargs["timeout"] == get_settings().harbor_timeout_sec
    assert sum(1 for c in fake_harbor.calls if c[1:] == ["--version"]) == 1  # cached


def test_revalidation_resets_stale_output_and_evidence(sample_task_dir, fake_harbor):
    hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_nop",))
    stale = _evidence_dir("harbor_nop") / "stale.txt"
    stale.write_text("old", encoding="utf-8")
    (outcome,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_nop",))
    assert outcome.accepted is True
    assert not stale.exists()


# --------------------------------------------------------------------------------------
# ADR-11 crash defense: never accept on reward alone
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "expected_status"),
    [
        (lambda t: _edit_summary(t, status="error", errors=["pytest exit code 2"]), "error"),
        (lambda t: _edit_summary(t, p2p_passed=2433), "ok"),
        (lambda t: _edit_summary(t, f2p_passed=1), "ok"),
        (lambda t: _edit_trial_result(t, exception_info={"type": "RuntimeError"}), "error"),
        (lambda t: (t / "verifier" / "reward.txt").write_text("1.0\n"), "error"),
    ],
    ids=[
        "status-error",
        "regression-failed",
        "feature-passed",
        "harbor-exception",
        "reward-mismatch",
    ],
)
def test_nop_zero_reward_is_not_enough(sample_task_dir, fake_harbor, mutate, expected_status):
    fake_harbor.mutators["nop"] = mutate
    (nop,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_nop",))
    assert nop.accepted is False
    assert nop.status == expected_status


@pytest.mark.parametrize(
    ("mutate", "expected_status"),
    [
        (lambda t: _edit_summary(t, reward=0.5, f2p_passed=3), "ok"),
        (lambda t: _edit_summary(t, status="error", errors=["setup: cannot cd /app"]), "error"),
        (lambda t: _edit_summary(t, p2p_passed=2000), "ok"),
    ],
    ids=["partial-reward", "status-error", "regression-failed"],
)
def test_oracle_rejections(sample_task_dir, fake_harbor, mutate, expected_status):
    fake_harbor.mutators["oracle"] = mutate
    (oracle,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_oracle",))
    assert oracle.accepted is False
    assert oracle.status == expected_status
    assert oracle.reward is not None


def test_container_crash_without_verifier_output(sample_task_dir, fake_harbor):
    def crash(trial: Path) -> None:
        (trial / "verifier" / "reward.txt").unlink()
        (trial / "verifier" / "verifier_summary.json").unlink()

    fake_harbor.mutators["nop"] = crash
    (nop,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_nop",))
    assert (nop.reward, nop.status, nop.accepted) == (None, "error", False)
    assert (nop.total_feature, nop.total_regression) == (7, 2434)  # from the package JSONs
    assert (nop.passed_feature, nop.passed_regression) == (0, 0)
    assert any("verifier_summary.json missing" in e for e in _outcome_json("harbor_nop")["errors"])


def test_harbor_nonzero_exit_without_output(sample_task_dir, fake_harbor):
    fake_harbor.produce_output = False
    fake_harbor.returncode = 1
    (oracle,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_oracle",))
    assert (oracle.reward, oracle.status, oracle.accepted) == (None, "error", False)
    errors = _outcome_json("harbor_oracle")["errors"]
    assert "harbor run exited 1" in errors
    assert any("expected exactly 1 Harbor job dir" in e for e in errors)
    assert oracle.log_path == _evidence_dir("harbor_oracle").as_posix()


def test_nonzero_exit_with_good_output_is_still_not_accepted(sample_task_dir, fake_harbor):
    fake_harbor.returncode = 1
    (nop,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_nop",))
    assert nop.reward == 0.0 and nop.status == "error" and nop.accepted is False


def test_timeout_is_recorded_not_raised(sample_task_dir, fake_harbor):
    fake_harbor.run_error = subprocess.TimeoutExpired(["harbor"], 900, output=b"partial out")
    (nop,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_nop",))
    assert (nop.reward, nop.status, nop.accepted) == (None, "error", False)
    cli_log = (_evidence_dir("harbor_nop") / "harbor_cli.log").read_text(encoding="utf-8")
    assert "exit_code: timeout" in cli_log and "partial out" in cli_log
    assert any("timed out" in e for e in _outcome_json("harbor_nop")["errors"])


def test_ambiguous_trial_dirs_are_an_error(sample_task_dir, fake_harbor):
    def duplicate(trial: Path) -> None:
        shutil.copytree(trial, trial.parent / f"{SAMPLE_TASK_ID}__extra")

    fake_harbor.mutators["oracle"] = duplicate
    (oracle,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_oracle",))
    assert oracle.accepted is False and oracle.reward is None
    assert any("found 2" in e for e in _outcome_json("harbor_oracle")["errors"])


def test_invalid_summary_schema_is_an_error(sample_task_dir, fake_harbor):
    fake_harbor.mutators["nop"] = lambda t: (t / "verifier" / "verifier_summary.json").write_text(
        '{"status": "ok"}', encoding="utf-8"
    )
    (nop,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_nop",))
    assert (nop.reward, nop.status, nop.accepted) == (None, "error", False)


# --------------------------------------------------------------------------------------
# PR #10 review findings: strict trial result.json parsing
# --------------------------------------------------------------------------------------


def _rewrite_trial_result(trial: Path, mutate: Callable[[dict], None]) -> None:
    path = trial / "result.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")  # json.dumps writes NaN for nan


def _set_trial_reward(value: object) -> Callable[[Path], None]:
    def mutate(trial: Path) -> None:
        _rewrite_trial_result(trial, lambda d: d["verifier_result"]["rewards"].update(reward=value))

    return mutate


def _assert_rejected_with(mode: str, outcome: ValidationOutcome, needle: str) -> None:
    assert outcome.accepted is False
    assert outcome.status == "error"
    errors = _outcome_json(mode)["errors"]
    assert any(needle in e for e in errors), errors


@pytest.mark.parametrize("mode", ["harbor_nop", "harbor_oracle"])
def test_missing_exception_info_key_is_not_exception_free(sample_task_dir, fake_harbor, mode):
    agent = hr.HARBOR_AGENT_FOR_MODE[mode]
    fake_harbor.mutators[agent] = lambda t: _rewrite_trial_result(
        t, lambda d: d.pop("exception_info")
    )
    (outcome,) = hr.validate_task(sample_task_dir, RUN_ID, modes=(mode,))
    _assert_rejected_with(mode, outcome, "trial result.json missing 'exception_info' field")
    assert outcome.reward is not None  # the verifier still ran; only Harbor metadata is broken


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (
            lambda d: d.pop("verifier_result"),
            "'verifier_result' is missing or not an object (got NoneType)",
        ),
        (
            lambda d: d.update(verifier_result="bad"),
            "'verifier_result' is missing or not an object (got str)",
        ),
        (
            lambda d: d.update(verifier_result=[1.0]),
            "'verifier_result' is missing or not an object (got list)",
        ),
        (
            lambda d: d.update(verifier_result={}),
            "'verifier_result.rewards.reward' is missing",
        ),
        (
            lambda d: d.update(verifier_result={"rewards": "bad"}),
            "'verifier_result.rewards.reward' is missing",
        ),
        (
            lambda d: d.update(verifier_result={"rewards": {}}),
            "'verifier_result.rewards.reward' is missing",
        ),
        (
            lambda d: d.update(verifier_result={"rewards": {"reward": None}}),
            "'verifier_result.rewards.reward' is invalid: None",
        ),
    ],
    ids=[
        "verifier-result-missing",
        "verifier-result-str",
        "verifier-result-list",
        "rewards-missing",
        "rewards-str",
        "reward-key-missing",
        "reward-null",
    ],
)
def test_missing_or_malformed_verifier_result_is_an_error(
    sample_task_dir, fake_harbor, mutate, needle
):
    fake_harbor.mutators["oracle"] = lambda t: _rewrite_trial_result(t, mutate)
    (oracle,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_oracle",))
    _assert_rejected_with("harbor_oracle", oracle, needle)


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        ("not-a-number", "is not numeric: 'not-a-number'"),
        (True, "is invalid: True"),
        (False, "is invalid: False"),
        ({"x": 1}, "is not numeric"),
        ([1.0], "is not numeric"),
        (float("nan"), "is not finite"),
        ("nan", "is not finite"),
        (float("inf"), "is not finite"),
        ("-Infinity", "is not finite"),
    ],
    ids=["str", "true", "false", "dict", "list", "nan", "nan-str", "inf", "neg-inf-str"],
)
def test_malformed_harbor_reward_never_raises(sample_task_dir, fake_harbor, value, needle):
    fake_harbor.mutators["oracle"] = _set_trial_reward(value)
    (oracle,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_oracle",))
    _assert_rejected_with("harbor_oracle", oracle, needle)


@pytest.mark.parametrize("value", [1, "1.0", 1.0])
def test_numeric_harbor_reward_variants_are_accepted(sample_task_dir, fake_harbor, value):
    fake_harbor.mutators["oracle"] = _set_trial_reward(value)
    (oracle,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_oracle",))
    assert oracle.accepted is True and oracle.status == "ok"
    assert _outcome_json("harbor_oracle")["errors"] == []


def test_harbor_reward_mismatch_is_still_detected(sample_task_dir, fake_harbor):
    fake_harbor.mutators["oracle"] = _set_trial_reward(0.5)
    (oracle,) = hr.validate_task(sample_task_dir, RUN_ID, modes=("harbor_oracle",))
    _assert_rejected_with("harbor_oracle", oracle, "Harbor reward (0.5) != verifier_summary (1.0)")


# --------------------------------------------------------------------------------------
# Harbor CLI availability and input validation
# --------------------------------------------------------------------------------------


def test_missing_harbor_binary_on_run_raises(sample_task_dir, fake_harbor):
    fake_harbor.run_error = FileNotFoundError("harbor")
    with pytest.raises(HarborError, match="not found"):
        hr.validate_task(sample_task_dir, RUN_ID)


def test_check_harbor_reports_missing_binary(fake_harbor):
    fake_harbor.version_error = FileNotFoundError("harbor")
    with pytest.raises(HarborError, match="not found"):
        hr.check_harbor()


@pytest.mark.parametrize("version", ["0.24.9", "1.0.0", "unknown"])
def test_check_harbor_rejects_unsupported_versions(fake_harbor, version):
    fake_harbor.version = version
    with pytest.raises(HarborError):
        hr.check_harbor()


def test_check_harbor_returns_version(fake_harbor):
    assert hr.check_harbor() == "0.25.0"


def test_invalid_task_id_dir_rejected(tmp_path, sample_task_dir, fake_harbor):
    bad = tmp_path / "Bad_Task"
    shutil.copytree(sample_task_dir, bad)
    with pytest.raises(ConfigError, match="invalid task_id"):
        hr.validate_task(bad, RUN_ID)
    assert not [c for c in fake_harbor.calls if c[1] == "run"]


@pytest.mark.parametrize(
    "run_id", ["", "..", "../escape", "a/b", "a\\b", "run..x", ".hidden", "x" * 200]
)
def test_invalid_run_id_rejected(sample_task_dir, fake_harbor, run_id):
    with pytest.raises(ConfigError, match="invalid run_id"):
        hr.validate_task(sample_task_dir, run_id)


@pytest.mark.parametrize("modes", [(), ("mutant",), ("stage1_base",), ("harbor_nop", "bogus")])
def test_invalid_modes_rejected(sample_task_dir, fake_harbor, modes):
    with pytest.raises(ConfigError):
        hr.validate_task(sample_task_dir, RUN_ID, modes=modes)


def test_missing_task_dir_rejected(tmp_path, fake_harbor):
    with pytest.raises(ConfigError, match="not found"):
        hr.validate_task(tmp_path / SAMPLE_TASK_ID, RUN_ID)


def test_reset_dir_refuses_paths_outside_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    for bad in (root, tmp_path / "other", root / ".." / "other"):
        with pytest.raises(ConfigError):
            hr._reset_dir(bad, root=root)


# --------------------------------------------------------------------------------------
# run_single_harbor for mutants (reused by mutation_tester.py)
# --------------------------------------------------------------------------------------


def test_run_single_harbor_mutant_killed(tmp_path, sample_task_dir, fake_harbor):
    fake_harbor.mutators["oracle"] = lambda t: _edit_summary(t, reward=0.4286, f2p_passed=3)
    outcome = hr.run_single_harbor(
        sample_task_dir,
        mode="mutant",
        mutant_id="m01",
        out_dir=tmp_path / "runs" / "mutant_m01",
        evidence_dir=tmp_path / "evidence" / "mutant_m01",
    )
    assert outcome.mode == "mutant" and outcome.mutant_id == "m01"
    assert outcome.accepted is True and outcome.reward == 0.4286  # killed: reward < 1.0
    run_cmd = [c for c in fake_harbor.calls if c[1] == "run"][0]
    assert run_cmd[run_cmd.index("-a") + 1] == "oracle"


def test_run_single_harbor_mutant_survived(tmp_path, sample_task_dir, fake_harbor):
    outcome = hr.run_single_harbor(
        sample_task_dir, mode="mutant", mutant_id="m02",
        out_dir=tmp_path / "o", evidence_dir=tmp_path / "e",
    )
    assert outcome.reward == 1.0 and outcome.accepted is False


def test_run_single_harbor_argument_validation(tmp_path, sample_task_dir, fake_harbor):
    kwargs = {"out_dir": tmp_path / "o", "evidence_dir": tmp_path / "e"}
    with pytest.raises(ConfigError):
        hr.run_single_harbor(sample_task_dir, mode="mutant", **kwargs)  # mutant_id required
    with pytest.raises(ConfigError):
        hr.run_single_harbor(sample_task_dir, mode="mutant", mutant_id="../x", **kwargs)
    with pytest.raises(ConfigError):
        hr.run_single_harbor(sample_task_dir, mode="harbor_nop", mutant_id="m01", **kwargs)
    with pytest.raises(ConfigError):
        hr.run_single_harbor(sample_task_dir, mode="stage1_base", **kwargs)
    (tmp_path / "o").mkdir()
    (tmp_path / "o" / "old").mkdir()
    with pytest.raises(ConfigError, match="must be empty"):
        hr.run_single_harbor(sample_task_dir, mode="harbor_nop", **kwargs)


def test_evidence_folder_names():
    assert hr.evidence_folder_name("harbor_nop") == "harbor_nop"
    assert hr.evidence_folder_name("mutant", "m03") == "mutant_m03"
    with pytest.raises(ConfigError):
        hr.evidence_folder_name("stage1_oracle")


# --------------------------------------------------------------------------------------
# Acceptance rule matrix
# --------------------------------------------------------------------------------------


def _summary(**overrides) -> VerifierSummary:
    data = {"status": "ok", "reward": 0.0, "f2p_total": 7, "f2p_passed": 0, "p2p_total": 10,
            "p2p_passed": 10}
    data.update(overrides)
    return VerifierSummary(**data)


@pytest.mark.parametrize(
    ("mode", "summary", "exception_free", "expected"),
    [
        ("harbor_nop", _summary(), True, True),
        ("harbor_nop", _summary(), False, False),
        ("harbor_nop", _summary(status="error"), True, False),
        ("harbor_nop", _summary(p2p_passed=9), True, False),
        ("harbor_nop", _summary(f2p_passed=1, reward=0.0), True, False),
        ("harbor_oracle", _summary(reward=1.0, f2p_passed=7), True, True),
        ("harbor_oracle", _summary(reward=0.5, f2p_passed=3), True, False),
        ("harbor_oracle", _summary(reward=1.0, f2p_passed=6), True, False),
        ("harbor_oracle", _summary(reward=1.0, f2p_passed=7, p2p_passed=9), True, False),
        ("mutant", _summary(reward=0.5), True, True),
        ("mutant", _summary(reward=1.0, f2p_passed=7), True, False),
        ("mutant", _summary(reward=0.0, status="error"), True, False),
        ("harbor_nop", None, True, False),
        ("stage1_base", _summary(), True, False),
    ],
)
def test_is_accepted_matrix(mode, summary, exception_free, expected):
    assert hr.is_accepted(mode, summary, exception_free) is expected


# --------------------------------------------------------------------------------------
# Concurrency: warm-first + bounded parallelism
# --------------------------------------------------------------------------------------


def test_gate_warm_first_then_bounded_parallelism():
    gate = hr.HarborGate(2)
    lock = threading.Lock()
    inside, max_inside, order = [0], [0], []
    first_entered, release_first = threading.Event(), threading.Event()
    release_others = threading.Event()

    def worker(name: str, hold: threading.Event) -> None:
        with gate.slot():
            with lock:
                inside[0] += 1
                max_inside[0] = max(max_inside[0], inside[0])
                order.append(f"enter:{name}")
            if name == "first":
                first_entered.set()
            hold.wait(5)
            with lock:
                inside[0] -= 1
                order.append(f"exit:{name}")

    first = threading.Thread(target=worker, args=("first", release_first))
    first.start()
    assert first_entered.wait(5)
    others = [threading.Thread(target=worker, args=(f"w{i}", release_others)) for i in range(3)]
    for t in others:
        t.start()
    time.sleep(0.3)
    with lock:
        assert order == ["enter:first"]  # nobody else may enter while the warm-up runs
    assert not gate.warmed

    release_first.set()
    first.join(5)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with lock:
            if inside[0] == 2:
                break
        time.sleep(0.01)
    time.sleep(0.2)
    with lock:
        assert inside[0] == 2  # parallel after warm-up, bounded by max_parallel=2
    assert gate.warmed
    release_others.set()
    for t in others:
        t.join(5)
    assert max_inside[0] == 2
    assert order.index("exit:first") < min(order.index(f"enter:w{i}") for i in range(3))


def test_gate_warms_even_if_first_run_fails():
    gate = hr.HarborGate(1)
    with pytest.raises(RuntimeError), gate.slot():
        raise RuntimeError("image build failed")
    assert gate.warmed
    with gate.slot():
        pass


def test_validate_task_runs_harbor_inside_the_gate(sample_task_dir, fake_harbor, monkeypatch):
    entered: list[bool] = []

    class RecordingGate(hr.HarborGate):
        def slot(self):
            entered.append(True)
            return super().slot()

    monkeypatch.setattr(hr, "_gate", RecordingGate(2))
    hr.validate_task(sample_task_dir, RUN_ID)
    assert len(entered) == 2


# --------------------------------------------------------------------------------------
# write_evidence_summary
# --------------------------------------------------------------------------------------


def _outcome(mode, reward, accepted, *, mutant_id=None, f2p=(0, 7), p2p=(2434, 2434), sec=10.0):
    return ValidationOutcome(
        task_id=SAMPLE_TASK_ID, mode=mode, reward=reward, passed_feature=f2p[0],
        total_feature=f2p[1], passed_regression=p2p[0], total_regression=p2p[1],
        duration_sec=sec, log_path="x/pytest.log", accepted=accepted, status="ok",
        mutant_id=mutant_id,
    )


def _run_result() -> RunResult:
    accepted = TaskRecord(
        task_id=SAMPLE_TASK_ID, run_id=RUN_ID, axis="testing-completion",
        title="Line | oriented output", difficulty="easy", target_files=["src/click/testing.py"],
        status=TaskStatus.HARBOR_PASSED, repair_attempts=1, package_path="artifacts/tasks/x",
        validations=[
            _outcome("harbor_nop", 0.0, True, sec=28.0),
            _outcome("harbor_oracle", 1.0, True, f2p=(7, 7), sec=34.0),
            _outcome("mutant", 0.4286, True, mutant_id="m01", f2p=(3, 7)),
            _outcome("mutant", 1.0, False, mutant_id="m02", f2p=(7, 7)),
            _outcome("mutant", 0.0, True, mutant_id="m03"),
        ],
    )
    rejected = TaskRecord(
        task_id="click-02-group-alias", run_id=RUN_ID, axis="command-routing",
        title="Group aliases", difficulty="medium", target_files=["src/click/core.py"],
        status=TaskStatus.PRECHECK_FAILED, repair_attempts=3,
        reject_reason="precheck: feature tests pass on base",
    )
    return RunResult(
        run_id=RUN_ID, status="completed", config=RunConfig(base_commit=PINNED_BASE_COMMIT),
        tasks=[accepted, rejected],
        started_at=datetime(2026, 11, 29, 10, 0, tzinfo=UTC),
        finished_at=datetime(2026, 11, 29, 10, 5, tzinfo=UTC),
    )


def test_write_evidence_summary(monkeypatch):
    secret = "AIza-TEST-SECRET-KEY-0001"
    monkeypatch.setenv("LLM_API_KEY", secret)
    get_settings.cache_clear()
    probes = {"docker": "29.1.3", "harbor": "0.25.0", "git": "a" * 40}
    monkeypatch.setattr(hr, "_probe", lambda cmd: probes.get(Path(cmd[0]).name))

    path = hr.write_evidence_summary(_run_result())
    root = get_settings().artifacts_dir / "validation_evidence"
    assert path == root / "summary.json"

    for name in ("summary.json", "summary.md", "environment.json"):
        data = (root / name).read_bytes()
        assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf"), name
        assert secret.encode() not in data, name

    summary = json.loads(path.read_text(encoding="utf-8"))
    assert summary["run_id"] == RUN_ID and summary["status"] == "completed"
    assert summary["counts"] == {
        "proposed": 2,
        "accepted": 1,
        "rejected": 1,
        "by_status": {"harbor_passed": 1, "precheck_failed": 1},
        "rejected_by_reason": {"precheck: feature tests pass on base": 1},
    }
    assert summary["durations_sec"] == {
        "run_wall_clock": 300.0,
        "by_mode": {"harbor_nop": 28.0, "harbor_oracle": 34.0, "mutant": 30.0},
    }
    first, second = summary["tasks"]
    assert first == {
        "task_id": SAMPLE_TASK_ID, "axis": "testing-completion", "title": "Line | oriented output",
        "difficulty": "easy", "status": "harbor_passed", "reject_reason": None,
        "repair_attempts": 1, "target_files": ["src/click/testing.py"],
        "package_path": "artifacts/tasks/x", "nop_reward": 0.0, "nop_accepted": True,
        "oracle_reward": 1.0, "oracle_accepted": True, "f2p_total": 7, "p2p_total": 2434,
        "mutant_killed": 2, "mutant_total": 3,
    }
    assert second["nop_reward"] is None and second["f2p_total"] is None
    assert second["mutant_total"] == 0

    md = (root / "summary.md").read_text(encoding="utf-8")
    assert (
        "| Task ID | Axis | `fail_to_pass` Count | `pass_to_pass` Count | Repair Retries "
        "| Harbor `nop` Reward | Harbor `oracle` Reward | Mutants Killed |"
    ) in md
    assert (
        f"| `{SAMPLE_TASK_ID}` | testing-completion | 7 | 2434 | 1 | `0.0` ✓ | `1.0` ✓ | 2/3 |"
    ) in md
    assert "| `click-02-group-alias` | command-routing | — | — | 3 | — | — | — |" in md
    assert "1 accepted" in md and "precheck: feature tests pass on base: 1" in md

    env = json.loads((root / "environment.json").read_text(encoding="utf-8"))
    assert env["docker_version"] == "29.1.3" and env["harbor_version"] == "0.25.0"
    assert env["factory_git_sha"] == "a" * 40
    assert env["click_base_commit"] == PINNED_BASE_COMMIT and env["click_release_tag"] == "8.5.1"
    assert env["sandbox_image"] == "click-sandbox:cf19179e8e2f"
    assert (env["llm_provider"], env["llm_model"]) == ("groq", "llama-3.3-70b-versatile")
    assert env["llm_fallback_enabled"] is False
    assert env["llm_fallback_provider"] is None and env["llm_fallback_model"] is None
    assert not any("key" in k.lower() for k in env)


def test_environment_json_reports_enabled_fallback_without_keys(monkeypatch):
    primary, fallback = "gsk-TEST-PRIMARY-0001", "AIza-TEST-FALLBACK-0002"
    monkeypatch.setenv("LLM_API_KEY", primary)
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "true")
    monkeypatch.setenv("LLM_FALLBACK_API_KEY", fallback)
    get_settings.cache_clear()
    monkeypatch.setattr(hr, "_probe", lambda cmd: None)

    hr.write_evidence_summary(_run_result())
    root = get_settings().artifacts_dir / "validation_evidence"
    env = json.loads((root / "environment.json").read_text(encoding="utf-8"))
    assert env["llm_fallback_enabled"] is True
    assert env["llm_fallback_provider"] == "google-genai"
    assert env["llm_fallback_model"] == "gemini-2.5-flash"
    assert not any("key" in k.lower() for k in env)
    for name in ("summary.json", "summary.md", "environment.json"):
        data = (root / name).read_text(encoding="utf-8")
        assert primary not in data and fallback not in data, name


def test_write_evidence_summary_tolerates_missing_tools(fake_harbor):
    hr.write_evidence_summary(_run_result())
    env = json.loads(
        (get_settings().artifacts_dir / "validation_evidence" / "environment.json").read_text()
    )
    assert env["docker_version"] is None and env["factory_git_sha"] is None
    assert env["harbor_version"] == "0.25.0"


def test_probe_never_raises(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("no such tool")

    monkeypatch.setattr(hr.subprocess, "run", boom)
    assert hr._probe(["definitely-not-a-tool"]) is None


# --------------------------------------------------------------------------------------
# Live smoke test (excluded by default; run with `pytest -m harbor`)
# --------------------------------------------------------------------------------------


@pytest.mark.harbor
def test_live_harbor_validates_sample_task(sample_task_dir, monkeypatch):
    if not _LIVE_HARBOR_BIN:
        pytest.skip("harbor CLI not found (set HARBOR_BIN)")
    monkeypatch.setenv("HARBOR_BIN", _LIVE_HARBOR_BIN)
    get_settings.cache_clear()
    hr.reset_harbor_state()
    nop, oracle = hr.validate_task(sample_task_dir, "live_smoke")
    assert nop.accepted and nop.reward == 0.0
    assert oracle.accepted and oracle.reward == 1.0


# --------------------------------------------------------------------------------------
# diversity.json (variation_engine.diversity_report persisted by the evidence writer)
# --------------------------------------------------------------------------------------


def _blueprint(task_id: str, axis: str, symbols: list[str]) -> FeatureBlueprint:
    return FeatureBlueprint(task_id=task_id, axis=axis, title=f"Title {task_id}",  # type: ignore[arg-type]
                            summary="s", target_files=["src/click/core.py"],
                            target_symbols=symbols, difficulty="medium",
                            acceptance_criteria=["a"], non_goals=["n"])


BLUEPRINTS = [
    _blueprint("click-01-alpha", "parameter-validation", ["click.types.IntRange"]),
    _blueprint("click-02-beta", "command-routing", ["click.core.Group.resolve_command"]),
    _blueprint("click-03-gamma", "formatting-termui", ["click.formatting.HelpFormatter"]),
]


def test_write_diversity_report_default_path_and_schema():
    path = hr.write_diversity_report(BLUEPRINTS)
    assert path == get_settings().artifacts_dir / "validation_evidence" / "diversity.json"
    data = path.read_bytes()
    assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf")
    report = json.loads(data)
    assert {"threshold", "max_jaccard", "pairs", "axis_counts", "ok", "tasks"} <= set(report)
    assert report["tasks"] == [bp.task_id for bp in BLUEPRINTS]
    assert len(report["pairs"]) == 3 and report["ok"] is True and report["max_jaccard"] == 0.0
    assert report["axis_counts"] == {"command-routing": 1, "formatting-termui": 1,
                                     "parameter-validation": 1}


def test_write_diversity_report_custom_path_flags_overlap(tmp_path):
    overlapping = [*BLUEPRINTS,
                   _blueprint("click-04-delta", "parameter-validation", ["click.types.IntRange"])]
    path = hr.write_diversity_report(overlapping, tmp_path / "custom" / "div.json")
    report = json.loads(path.read_text(encoding="utf-8"))
    assert path == tmp_path / "custom" / "div.json"
    assert report["ok"] is False and report["max_jaccard"] == 1.0


def test_write_evidence_summary_writes_diversity_only_with_blueprints(monkeypatch):
    monkeypatch.setattr(hr, "_probe", lambda cmd: None)
    root = get_settings().artifacts_dir / "validation_evidence"
    hr.write_evidence_summary(_run_result())
    assert not (root / "diversity.json").exists()  # existing callers unchanged
    hr.write_evidence_summary(_run_result(), blueprints=BLUEPRINTS)
    report = json.loads((root / "diversity.json").read_text(encoding="utf-8"))
    assert report["tasks"] == [bp.task_id for bp in BLUEPRINTS]
    assert {"summary.json", "summary.md", "environment.json", "diversity.json"} <= {
        p.name for p in root.iterdir()}
