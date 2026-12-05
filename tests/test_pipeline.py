"""Tests for task_factory/pipeline.py (owner: Mrityunjay).

Other members' modules (repo_analyzer, llm_client, variation_engine, synthesizer,
harbor_runner, mutation_tester) are replaced by stubs that follow the frozen signatures in
IMPLEMENTATION.md §4.4. Packaging uses the REAL harbor_writer.write_task_package() on the
sample fixture, so leak/scope guards run for real.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from task_factory import pipeline
from task_factory import sandbox_precheck as sp
from task_factory.config import PINNED_BASE_COMMIT
from task_factory.errors import (
    ConfigError,
    HarborError,
    PrecheckFailed,
    RepoStateError,
    RunConflict,
)
from task_factory.schemas import (
    ALL_AXES,
    BaselineResult,
    FeatureBlueprint,
    PrecheckResult,
    RejectedBlueprint,
    RepoSnapshot,
    RunConfig,
    SynthesizedTask,
    TaskStatus,
    ValidationOutcome,
)

SLUGS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf"]


def _blueprints() -> list[FeatureBlueprint]:
    axes = list(ALL_AXES) + ["parameter-validation", "command-routing"]
    return [
        FeatureBlueprint(task_id=f"click-{i + 1:02d}-{slug}", axis=axes[i], title=f"Add {slug}",
                         summary="s", target_files=["src/click/testing.py"],
                         target_symbols=["click.testing.Result"], difficulty="easy",
                         acceptance_criteria=["a"], non_goals=["n"])
        for i, slug in enumerate(SLUGS)
    ]


class Stubs:
    """Contract-shaped stand-ins for modules owned by other members."""

    def __init__(self, sample: SynthesizedTask) -> None:
        self.sample = sample
        self.calls: dict[str, list] = {k: [] for k in
                                       ("analyze", "propose", "synth", "harbor", "evidence",
                                        "mutate", "baseline")}
        self.evidence_blueprints: list[FeatureBlueprint] | None = None
        self.fail_synth: set[str] = set()
        self.bad_stage1: set[str] = set()
        self.harbor_reject: set[str] = set()
        self.harbor_crash: set[str] = set()
        self.lock = threading.Lock()

    def modules(self, tmp: Path) -> dict[str, SimpleNamespace]:
        mirror = tmp / ".cache" / "click-mirror"
        return {
            "repo_analyzer": SimpleNamespace(
                ensure_mirror=lambda: mirror,
                analyze_repo=self.analyze_repo,
            ),
            "llm_client": SimpleNamespace(get_llm_client=lambda mode=None: f"llm:{mode}"),
            "variation_engine": SimpleNamespace(propose_blueprints=self.propose),
            "synthesizer": SimpleNamespace(synthesize_task=self.synthesize),
            "harbor_runner": SimpleNamespace(validate_task=self.validate_task,
                                             write_evidence_summary=self.evidence),
            "mutation_tester": SimpleNamespace(run_mutations=self.mutate),
        }

    def analyze_repo(self, mirror: Path, base_commit: str) -> RepoSnapshot:
        self.calls["analyze"].append(base_commit)
        return RepoSnapshot(base_commit=base_commit, mirror_path=str(mirror),
                            source_files=["src/click/testing.py"], symbols=[],
                            test_files=["tests/test_testing.py"])

    def baseline(self, mirror: Path, base_commit: str, runs: int = 3) -> BaselineResult:
        self.calls["baseline"].append(runs)
        return BaselineResult(base_commit=base_commit, pass_to_pass=self.sample.pass_to_pass,
                              duration_sec=1.0)

    def propose(self, snapshot, axes, count, llm):  # type: ignore[no-untyped-def]
        self.calls["propose"].append((list(axes), count, llm))
        bps = _blueprints()
        rejected = [RejectedBlueprint(blueprint=bps[0].model_copy(
            update={"task_id": "click-99-dupe"}), guard="novelty", reason="exists at base")]
        return bps, rejected

    def synthesize(self, blueprint, snapshot, baseline, llm, emit):  # type: ignore[no-untyped-def]
        with self.lock:
            self.calls["synth"].append(blueprint.task_id)
        emit("info", "attempt 1")
        if blueprint.task_id in self.fail_synth:
            raise PrecheckFailed("repairs exhausted")
        ok = blueprint.task_id not in self.bad_stage1
        attempt = PrecheckResult(task_id=blueprint.task_id, patch_applies=True,
                                 fail_to_pass=self.sample.fail_to_pass, full_suite=True,
                                 base_feature_failed=True, oracle_passed=ok)
        return self.sample.model_copy(update={"blueprint": blueprint, "attempts": [attempt],
                                              "pass_to_pass": baseline.pass_to_pass})

    def validate_task(self, task_dir: Path, run_id: str, modes=("harbor_nop", "harbor_oracle")):
        task_id = Path(task_dir).name
        with self.lock:
            self.calls["harbor"].append(task_id)
        if task_id in self.harbor_crash:
            raise HarborError("harbor crashed")
        nop_ok = task_id not in self.harbor_reject
        return [
            ValidationOutcome(task_id=task_id, mode="harbor_nop", reward=0.0, passed_feature=0,
                              total_feature=7, passed_regression=2434, total_regression=2434,
                              duration_sec=1, log_path="x", accepted=nop_ok, status="ok"),
            ValidationOutcome(task_id=task_id, mode="harbor_oracle", reward=1.0,
                              passed_feature=7, total_feature=7, passed_regression=2434,
                              total_regression=2434, duration_sec=1, log_path="y",
                              accepted=True, status="ok"),
        ]

    def evidence(self, result, *, blueprints=None):  # type: ignore[no-untyped-def]
        self.calls["evidence"].append(result.run_id)
        self.evidence_blueprints = list(blueprints) if blueprints is not None else None
        return Path("artifacts/validation_evidence/summary.json")

    def mutate(self, task_dir, run_id, max_mutants=3):  # type: ignore[no-untyped-def]
        self.calls["mutate"].append(Path(task_dir).name)
        return [ValidationOutcome(task_id=Path(task_dir).name, mode="mutant", reward=0.5,
                                  passed_feature=1, total_feature=7, passed_regression=1,
                                  total_regression=1, duration_sec=1, log_path="m",
                                  mutant_id="m01", accepted=True, status="ok")]


@pytest.fixture
def stubs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sample_synthesized_task) -> Stubs:
    s = Stubs(sample_synthesized_task)
    modules = s.modules(tmp_path)

    def fake_dep(name: str):  # type: ignore[no-untyped-def]
        if name not in modules:
            raise pipeline.DependencyUnavailable(f"task_factory.{name} is not available yet")
        return modules[name]

    monkeypatch.setattr(pipeline, "_dep", fake_dep)
    monkeypatch.setattr(sp, "collect_baseline", s.baseline)
    monkeypatch.setattr(sp, "prune_worktrees", lambda mirror: None)
    monkeypatch.setattr(sp, "cleanup_run", lambda mirror, run_id: None)
    monkeypatch.setenv("SANDBOX_MAX_PARALLEL", "1")  # deterministic task order
    from task_factory.config import get_settings
    get_settings.cache_clear()
    s.modules_map = modules  # type: ignore[attr-defined]
    return s


def _cfg(**kw: object) -> RunConfig:
    return RunConfig(base_commit=PINNED_BASE_COMMIT, **kw)


def _events(run_id: str) -> list:
    return pipeline.read_events(pipeline.events_path(run_id))


# --------------------------------------------------------------------------------------


def test_happy_path_end_to_end(stubs: Stubs, tmp_path: Path) -> None:
    seen = []
    result = pipeline.run_pipeline(_cfg(), seen.append, run_id="run_20261129_100000")

    accepted = [t for t in result.tasks if t.status == TaskStatus.HARBOR_PASSED]
    assert result.status == "completed" and len(accepted) == 5
    assert {t.axis for t in accepted} == set(ALL_AXES)
    assert [t.task_id for t in accepted] == [f"click-0{i}-{s}" for i, s in
                                             zip(range(1, 6), SLUGS, strict=False)]
    rejected = [t for t in result.tasks if t.status == TaskStatus.REJECTED]
    assert [t.task_id for t in rejected] == ["click-99-dupe"]
    assert rejected[0].reject_reason.startswith("novelty:")
    # Real packages on disk, validated by harbor_writer.
    for t in accepted:
        assert (Path(t.package_path) / "task.toml").is_file()
        assert t.validations and all(v.accepted for v in t.validations)
    assert stubs.calls["propose"] == [(list(ALL_AXES), 5, "llm:live")]
    assert stubs.calls["evidence"] == ["run_20261129_100000"]
    assert result.summary_path

    events = _events("run_20261129_100000")
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert (events[0].stage, events[0].message) == ("run", "started")
    assert (events[-1].stage, events[-1].message) == ("run", "completed")
    assert seen == events
    stages = [e.stage for e in events]
    for stage in ("analyze", "baseline", "ideate", "synthesize", "precheck", "package",
                  "harbor_nop", "harbor_oracle"):
        assert stage in stages
    assert stages.index("analyze") < stages.index("baseline") < stages.index("ideate")

    run_dir = pipeline.run_dir_for("run_20261129_100000")
    meta = json.loads((run_dir / "run.json").read_text("utf-8"))
    assert meta["status"] == "completed"
    assert (run_dir / "baseline.json").is_file() and (run_dir / "result.json").is_file()
    assert (Path("artifacts/validation_evidence") / "baseline.json").is_file()
    state = json.loads((run_dir / "tasks/click-01-alpha/state.json").read_text("utf-8"))
    assert state["status"] == "harbor_passed"
    assert pipeline.active_lock() is None  # lock released


def test_select_blueprints_covers_axes_first() -> None:
    bps = _blueprints()
    reordered = [bps[5], bps[6], *bps[:5]]  # two extra param/routing first
    primary, backups = pipeline.select_blueprints(reordered, 5, list(ALL_AXES))
    # First blueprint per axis wins; the later param/routing duplicates become backups.
    assert {b.axis for b in primary} == set(ALL_AXES)
    assert {b.task_id for b in backups} == {"click-01-alpha", "click-02-bravo"}
    assert [b.task_id for b in primary] == ["click-06-foxtrot", "click-07-golf",
                                            "click-03-charlie", "click-04-delta",
                                            "click-05-echo"]  # proposal order kept
    primary, backups = pipeline.select_blueprints(bps, 2, list(ALL_AXES))
    assert [b.task_id for b in primary] == ["click-01-alpha", "click-02-bravo"]
    # Fill prefers requested axes over other blueprints.
    primary, _ = pipeline.select_blueprints(bps, 2, ["parameter-validation"])
    assert [b.task_id for b in primary] == ["click-01-alpha", "click-06-foxtrot"]


def test_failed_task_is_replaced_by_backup(stubs: Stubs) -> None:
    stubs.fail_synth.add("click-03-charlie")
    result = pipeline.run_pipeline(_cfg(), run_id="run_20261129_100001")
    by_id = {t.task_id: t for t in result.tasks}
    assert by_id["click-03-charlie"].status == TaskStatus.PRECHECK_FAILED
    assert "repairs exhausted" in by_id["click-03-charlie"].reject_reason
    passed = [t for t in result.tasks if t.status == TaskStatus.HARBOR_PASSED]
    assert len(passed) == 5 and "click-06-foxtrot" in {t.task_id for t in passed}
    events = _events("run_20261129_100001")
    assert any(e.message == "using backup blueprints" for e in events)


def test_no_false_success_without_passing_stage1(stubs: Stubs) -> None:
    stubs.bad_stage1.add("click-02-bravo")
    result = pipeline.run_pipeline(_cfg(count=2, axes=["parameter-validation",
                                                       "command-routing"]),
                                   run_id="run_20261129_100002")
    rec = {t.task_id: t for t in result.tasks}["click-02-bravo"]
    assert rec.status == TaskStatus.PRECHECK_FAILED and rec.package_path is None
    assert "click-02-bravo" not in stubs.calls["harbor"]


def test_harbor_rejection_marks_task_failed(stubs: Stubs) -> None:
    stubs.harbor_reject.add("click-01-alpha")
    result = pipeline.run_pipeline(_cfg(count=1, axes=["parameter-validation"]),
                                   run_id="run_20261129_100003")
    rec = {t.task_id: t for t in result.tasks}["click-01-alpha"]
    assert rec.status == TaskStatus.HARBOR_FAILED
    # backup (same axis) is tried and passes
    assert {t.task_id for t in result.tasks
            if t.status == TaskStatus.HARBOR_PASSED} == {"click-06-foxtrot"}
    warn = [e for e in _events("run_20261129_100003") if e.message == "target not met"]
    assert warn == []


def test_run_level_error_fails_run_and_releases_lock(stubs: Stubs) -> None:
    def broken(mirror, sha):  # type: ignore[no-untyped-def]
        raise RepoStateError("mirror dirty")

    stubs.modules_map["repo_analyzer"].analyze_repo = broken  # type: ignore[attr-defined]
    with pytest.raises(RepoStateError):
        pipeline.run_pipeline(_cfg(), run_id="run_20261129_100004")
    events = _events("run_20261129_100004")
    assert (events[-1].stage, events[-1].message, events[-1].level) == ("run", "failed", "error")
    assert pipeline.is_terminal_event(events[-1])
    meta = json.loads((pipeline.run_dir_for("run_20261129_100004") / "run.json").read_text())
    assert meta["status"] == "failed" and "mirror dirty" in meta["error"]
    assert pipeline.active_lock() is None


@pytest.fixture
def no_team_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate other members' modules not being importable (independent of repo state)."""
    real_import = pipeline.importlib.import_module
    owned_elsewhere = {f"task_factory.{n}" for n in (
        "repo_analyzer", "llm_client", "variation_engine", "synthesizer", "harbor_runner",
        "mutation_tester")}

    def fake_import(name: str, *args, **kwargs):  # type: ignore[no-untyped-def]
        if name in owned_elsewhere:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(pipeline.importlib, "import_module", fake_import)


@pytest.mark.usefixtures("no_team_modules")
def test_missing_dependencies_fail_fast() -> None:
    with pytest.raises(pipeline.DependencyUnavailable) as exc:
        pipeline.run_pipeline(_cfg(), run_id="run_20261129_100005")
    for name in ("repo_analyzer", "llm_client", "variation_engine", "synthesizer",
                 "harbor_runner"):
        assert f"task_factory.{name}" in str(exc.value)
    events = _events("run_20261129_100005")
    assert (events[-1].message, events[-1].level) == ("failed", "error")
    assert pipeline.active_lock() is None


@pytest.mark.usefixtures("no_team_modules")
def test_missing_dependencies_depend_on_config() -> None:
    assert "task_factory.harbor_runner" in pipeline.missing_dependencies(_cfg())
    without_harbor = pipeline.missing_dependencies(_cfg(run_harbor=False))
    assert "task_factory.harbor_runner" not in without_harbor
    assert "task_factory.synthesizer" in without_harbor


def test_dependency_import_errors_inside_module_propagate(monkeypatch) -> None:
    def fake_import(name: str, *a, **k):  # type: ignore[no-untyped-def]
        raise ModuleNotFoundError("No module named 'google'", name="google")

    monkeypatch.setattr(pipeline.importlib, "import_module", fake_import)
    with pytest.raises(ModuleNotFoundError):  # a broken dependency is not "unavailable"
        pipeline._dep("llm_client")


def test_base_commit_must_be_pinned(stubs: Stubs) -> None:
    with pytest.raises(ConfigError, match="pinned"):
        pipeline.run_pipeline(RunConfig(base_commit="0" * 40))


def test_concurrent_run_conflicts(stubs: Stubs) -> None:
    with pipeline.RunLock("run_20261129_100006"), pytest.raises(RunConflict):
        pipeline.run_pipeline(_cfg(), run_id="run_20261129_100007")


def test_resume_skips_completed_stages(stubs: Stubs) -> None:
    stubs.harbor_crash.add("click-03-charlie")
    with pytest.raises(HarborError):
        pipeline.run_pipeline(_cfg(), run_id="run_20261129_100008")
    assert stubs.calls["synth"] == ["click-01-alpha", "click-02-bravo", "click-03-charlie"]
    run_dir = pipeline.run_dir_for("run_20261129_100008")
    assert pipeline.load_state(run_dir, "click-03-charlie").status == TaskStatus.PACKAGED

    stubs.harbor_crash.clear()
    for key in stubs.calls:
        stubs.calls[key].clear()
    result = pipeline.run_pipeline(_cfg(resume_run_id="run_20261129_100008", llm_mode="replay"))
    assert result.run_id == "run_20261129_100008"
    assert stubs.calls["baseline"] == [] and stubs.calls["propose"] == []
    assert stubs.calls["synth"] == ["click-04-delta", "click-05-echo"]  # 1-3 not re-synthesized
    assert stubs.calls["harbor"] == ["click-03-charlie", "click-04-delta", "click-05-echo"]
    assert sum(t.status == TaskStatus.HARBOR_PASSED for t in result.tasks) == 5
    assert result.config.llm_mode == "replay"
    events = _events("run_20261129_100008")
    assert any(e.message == "resumed" for e in events)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))  # seq continues


def test_resume_unknown_run_is_not_found(stubs: Stubs) -> None:
    from task_factory.errors import NotFound

    with pytest.raises(NotFound):
        pipeline.run_pipeline(_cfg(resume_run_id="run_20200101_000000"))


def test_without_harbor_tasks_stay_packaged(stubs: Stubs) -> None:
    result = pipeline.run_pipeline(_cfg(count=2, axes=["parameter-validation",
                                                       "command-routing"], run_harbor=False),
                                   run_id="run_20261129_100009")
    statuses = {t.status for t in result.tasks if t.task_id != "click-99-dupe"}
    assert statuses == {TaskStatus.PACKAGED}
    assert stubs.calls["harbor"] == [] and stubs.calls["evidence"] == []


def test_mutations_recorded_when_requested(stubs: Stubs) -> None:
    result = pipeline.run_pipeline(_cfg(count=1, axes=["parameter-validation"],
                                        run_mutations=True), run_id="run_20261129_100010")
    rec = {t.task_id: t for t in result.tasks}["click-01-alpha"]
    assert rec.status == TaskStatus.HARBOR_PASSED
    assert [v.mode for v in rec.validations] == ["harbor_nop", "harbor_oracle", "mutant"]


def test_existing_package_is_never_overwritten(stubs: Stubs, tmp_path: Path) -> None:
    out = tmp_path / "out"
    (out / "click-01-alpha").mkdir(parents=True)
    result = pipeline.run_pipeline(_cfg(count=1, axes=["parameter-validation"]),
                                   run_id="run_20261129_100011", tasks_dir=out)
    rec = {t.task_id: t for t in result.tasks}["click-01-alpha"]
    assert rec.status == TaskStatus.REJECTED and "refusing to overwrite" in rec.reject_reason


def test_event_sink_survives_broken_listener(tmp_path: Path) -> None:
    def boom(_event):  # type: ignore[no-untyped-def]
        raise RuntimeError("listener broke")

    sink = pipeline.EventSink("run_20261129_100012", tmp_path / "e.jsonl", boom)
    sink.emit("run", "started")
    sink.emit("analyze", "x", task_id=None, level="warn")
    events = pipeline.read_events(tmp_path / "e.jsonl")
    assert [e.seq for e in events] == [1, 2]
    (tmp_path / "e.jsonl").open("a", encoding="utf-8").write('{"seq": 3, "tor')  # torn line
    assert len(pipeline.read_events(tmp_path / "e.jsonl")) == 2
    assert [e.seq for e in pipeline.read_events(tmp_path / "e.jsonl", after_seq=1)] == [2]


def test_run_id_validation() -> None:
    assert pipeline.require_run_id("run_20261129_101500")
    for bad in ("run_1", "../run_20261129_101500", "run_20261129_101500/x", ""):
        with pytest.raises(ConfigError):
            pipeline.require_run_id(bad)
    assert pipeline.RUN_ID_RE.fullmatch(pipeline.new_run_id())


# --------------------------------------------------------------------------------------
# validate_existing (judge path B)
# --------------------------------------------------------------------------------------


def test_validate_existing(stubs: Stubs, sample_task_dir: Path) -> None:
    tasks_dir = sample_task_dir.parent
    broken = tasks_dir / "click-02-broken"
    broken.mkdir()
    (broken / "task.toml").write_text("not toml", encoding="utf-8")
    outcomes = pipeline.validate_existing(tasks_dir, run_id="run_20261129_100013")
    assert {o.task_id for o in outcomes} == {"click-00-manual-sample"}
    assert all(o.accepted for o in outcomes)
    events = _events("run_20261129_100013")
    assert any(e.task_id == "click-02-broken" and e.level == "error" for e in events)
    assert events[-1].message == "completed"


def test_validate_existing_missing_dir(tmp_path: Path) -> None:
    from task_factory.errors import NotFound

    with pytest.raises(NotFound):
        pipeline.validate_existing(tmp_path / "nope")


def test_is_pid_alive_checks_current_and_invalid_pids() -> None:
    import os

    assert pipeline._is_pid_alive(os.getpid()) is True
    for bad in (0, -1, None, True, "1234"):
        assert pipeline._is_pid_alive(bad) is False


def test_stale_lock_dead_pid_is_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = pipeline.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"run_id": "run_20261129_000001", "pid": 99999999,
                                "started_at": "2026-11-29T00:00:00+00:00"}), encoding="utf-8")
    monkeypatch.setattr(pipeline, "_is_pid_alive", lambda pid: pid != 99999999)

    assert pipeline.active_lock() is None
    assert not lock.exists()

    lock.write_text(json.dumps({"run_id": "run_20261129_000001", "pid": 99999999}),
                    encoding="utf-8")
    with pipeline.RunLock("run_20261129_000002"):
        info = pipeline.active_lock()
        assert info is not None and info["run_id"] == "run_20261129_000002"
    assert not lock.exists()


def test_unreadable_lock_respects_grace_period(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import time

    lock = pipeline.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("{partial", encoding="utf-8")
    # Fresh unreadable lock is treated as active (writer may still be flushing JSON).
    assert pipeline.active_lock() == {"run_id": None, "pid": None}
    with pytest.raises(RunConflict):
        pipeline.RunLock("run_20261129_000003").acquire()

    old = time.time() - (pipeline._UNREADABLE_LOCK_GRACE_SEC + 5.0)
    os.utime(lock, (old, old))
    assert pipeline.active_lock() is None
    with pipeline.RunLock("run_20261129_000004"):
        assert lock.is_file()


def test_resume_continues_after_backup_wave_interruption(stubs: Stubs) -> None:
    stubs.fail_synth.add("click-01-alpha")
    stubs.harbor_crash.add("click-06-foxtrot")
    with pytest.raises(HarborError):
        pipeline.run_pipeline(_cfg(), run_id="run_20261129_100014")
    run_dir = pipeline.run_dir_for("run_20261129_100014")
    assert pipeline.load_state(run_dir, "click-01-alpha").status == TaskStatus.PRECHECK_FAILED
    assert pipeline.load_state(run_dir, "click-06-foxtrot").status == TaskStatus.PACKAGED

    stubs.harbor_crash.clear()
    for key in stubs.calls:
        stubs.calls[key].clear()
    result = pipeline.run_pipeline(_cfg(resume_run_id="run_20261129_100014"))
    assert result.status == "completed"
    assert sum(t.status == TaskStatus.HARBOR_PASSED for t in result.tasks) == 5
    assert stubs.calls["synth"] == []
    assert stubs.calls["harbor"] == ["click-06-foxtrot"]


def test_mutate_one_validates_package_and_emits_events(stubs: Stubs, sample_task_dir: Path,
                                                      tmp_path: Path) -> None:
    sink = pipeline.EventSink("run_20261202_010000", tmp_path / "events.jsonl")
    outcomes = pipeline.mutate_one(sample_task_dir, run_id="run_20261202_010000",
                                   max_mutants=2, sink=sink)
    assert len(outcomes) == 1 and stubs.calls["mutate"] == [sample_task_dir.name]
    events = pipeline.read_events(tmp_path / "events.jsonl")
    assert events[-1].stage == "mutate" and events[-1].data == {"killed": 1, "total": 1}

    # Crashed mutant (reward=0.0, accepted=False) must NOT count as killed.
    crashed = ValidationOutcome(task_id=sample_task_dir.name, mode="mutant", reward=0.0,
                                passed_feature=0, total_feature=7, passed_regression=0,
                                total_regression=1, duration_sec=1, log_path="m2",
                                mutant_id="m02", accepted=False, status="error")
    stubs.modules_map["mutation_tester"].run_mutations = lambda *_a, **_k: [crashed]  # type: ignore[attr-defined]
    pipeline.mutate_one(sample_task_dir, run_id="run_20261202_010000", sink=sink)
    events = pipeline.read_events(tmp_path / "events.jsonl")
    assert events[-1].stage == "mutate" and events[-1].data == {"killed": 0, "total": 1}

    broken = tmp_path / "click-02-broken"
    broken.mkdir()
    (broken / "task.toml").write_text("not toml", encoding="utf-8")
    from task_factory.errors import ScopeViolation

    with pytest.raises(ScopeViolation):
        pipeline.mutate_one(broken, run_id="run_20261202_010000")


def test_validate_existing_requires_no_api_key(stubs: Stubs, sample_task_dir: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from task_factory.config import get_settings

    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("LLM_MODE", "live")
    get_settings.cache_clear()
    stubs.modules_map["llm_client"].get_llm_client = lambda *_a, **_k: pytest.fail(  # type: ignore[attr-defined]
        "validate_existing must not initialize llm_client"
    )
    outcomes = pipeline.validate_existing(sample_task_dir.parent, run_id="run_20261202_010001")
    assert len(outcomes) == 2 and all(o.accepted for o in outcomes)


def test_evidence_summary_receives_blueprints_and_writes_diversity(
    stubs: Stubs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from task_factory import harbor_runner

    distinct_bps = [
        bp.model_copy(update={"target_symbols": [f"click.mod{i}.sym{i}"]})
        for i, bp in enumerate(_blueprints()[:5])
    ]
    stubs.modules_map["variation_engine"].propose_blueprints = (  # type: ignore[attr-defined]
        lambda *_a: (distinct_bps, [])
    )

    result = pipeline.run_pipeline(_cfg(), run_id="run_20261129_100020")
    assert stubs.evidence_blueprints is not None
    assert [bp.task_id for bp in stubs.evidence_blueprints] == [
        f"click-0{i}-{s}" for i, s in zip(range(1, 6), SLUGS, strict=False)
    ]

    monkeypatch.setattr(harbor_runner, "_probe", lambda _cmd: "stubbed")
    harbor_runner.write_evidence_summary(result, blueprints=stubs.evidence_blueprints)
    diversity_path = Path("artifacts/validation_evidence/diversity.json")
    assert diversity_path.is_file()
    report = json.loads(diversity_path.read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert set(report["axis_counts"]) == set(ALL_AXES)

    # Legacy 1-argument write_evidence_summary implementations remain compatible.
    stubs.modules_map["harbor_runner"].write_evidence_summary = (  # type: ignore[attr-defined]
        lambda res: Path(f"legacy/{res.run_id}.json")
    )
    legacy_res = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"]),
        run_id="run_20261129_100021",
        tasks_dir=tmp_path / "legacy_tasks",
    )
    assert Path(legacy_res.summary_path) == Path("legacy/run_20261129_100021.json")


def test_replay_produces_byte_identical_task_packages(
    stubs: Stubs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from pydantic import BaseModel

    from task_factory.config import get_settings
    from task_factory.llm_client import LLMClient

    class _ReplayBlob(BaseModel):
        tag: str

    cache_dir = tmp_path / "llm_cache"
    primed = LLMClient(
        provider="groq",
        model="llama-3.3-70b-versatile",
        mode="record",
        cache_dir=cache_dir,
        transport_factory=lambda: lambda *_a, **_k: json.dumps({"tag": "deterministic"}),
    )
    primed.complete_json(system="sys", user="propose", schema=_ReplayBlob, purpose="ideate")
    primed.complete_json(system="sys", user="synth", schema=_ReplayBlob, purpose="synthesize")

    monkeypatch.delenv("LLM_API_KEY", raising=False)
    get_settings.cache_clear()
    stubs.modules_map["llm_client"].get_llm_client = (  # type: ignore[attr-defined]
        lambda mode=None: LLMClient(
            provider="groq",
            model="llama-3.3-70b-versatile",
            mode="replay" if mode is None else mode,
            cache_dir=cache_dir,
        )
    )

    def replay_propose(snapshot, axes, count, llm):  # type: ignore[no-untyped-def]
        blob = llm.complete_json(system="sys", user="propose", schema=_ReplayBlob, purpose="ideate")
        assert blob.tag == "deterministic"
        return _blueprints()[:1], []

    def replay_synth(blueprint, snapshot, baseline, llm, emit):  # type: ignore[no-untyped-def]
        blob = llm.complete_json(
            system="sys", user="synth", schema=_ReplayBlob, purpose="synthesize"
        )
        assert blob.tag == "deterministic"
        return stubs.synthesize(blueprint, snapshot, baseline, llm, emit)

    stubs.modules_map["variation_engine"].propose_blueprints = replay_propose  # type: ignore[attr-defined]
    stubs.modules_map["synthesizer"].synthesize_task = replay_synth  # type: ignore[attr-defined]

    out_a = tmp_path / "tasks_a"
    out_b = tmp_path / "tasks_b"
    res_a = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"], llm_mode="replay", run_harbor=False),
        run_id="run_20261129_100022",
        tasks_dir=out_a,
    )
    res_b = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"], llm_mode="replay", run_harbor=False),
        run_id="run_20261129_100023",
        tasks_dir=out_b,
    )
    assert [t.task_id for t in res_a.tasks] == [t.task_id for t in res_b.tasks]

    files_a = sorted(p.relative_to(out_a) for p in out_a.rglob("*") if p.is_file())
    files_b = sorted(p.relative_to(out_b) for p in out_b.rglob("*") if p.is_file())
    assert files_a and files_a == files_b
    for rel in files_a:
        assert (out_a / rel).read_bytes() == (out_b / rel).read_bytes(), f"diff in {rel}"


def test_resume_mismatched_base_commit_raises_config_error(stubs: Stubs) -> None:
    pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"]), run_id="run_20261129_100030"
    )
    with pytest.raises(ConfigError, match="base_commit differs"):
        pipeline._load_or_init_config(
            RunConfig(base_commit="b" * 40, resume_run_id="run_20261129_100030"), None
        )


def test_ideate_empty_or_duplicate_and_run_harbor_false(stubs: Stubs) -> None:
    from task_factory.errors import FactoryError

    stubs.modules_map["variation_engine"].propose_blueprints = (  # type: ignore[attr-defined]
        lambda *_a: ([], [])
    )
    with pytest.raises(FactoryError, match="no guard-accepted blueprints"):
        pipeline.run_pipeline(
            _cfg(count=1, axes=["parameter-validation"]), run_id="run_20261129_100032"
        )

    bps = _blueprints()[:2]
    dupe = bps[0].model_copy()
    stubs.modules_map["variation_engine"].propose_blueprints = (  # type: ignore[attr-defined]
        lambda *_a: ([bps[0], dupe, bps[1]], [])
    )
    result = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"], run_harbor=False),
        run_id="run_20261129_100033",
    )
    assert [t.status for t in result.tasks] == [TaskStatus.PACKAGED]
    assert stubs.calls["harbor"] == []
    events = _events("run_20261129_100033")
    assert any("duplicate task_id" in e.message and e.level == "warn" for e in events)
    assert any(
        e.message == "evidence summary not written (run_harbor=false)" and e.level == "warn"
        for e in events
    )


def test_stage1_problem_guards(sample_synthesized_task: SynthesizedTask) -> None:
    baseline = BaselineResult(
        base_commit=PINNED_BASE_COMMIT,
        pass_to_pass=sample_synthesized_task.pass_to_pass,
        duration_sec=1.0,
    )
    passing_attempt = PrecheckResult(
        task_id=sample_synthesized_task.blueprint.task_id,
        patch_applies=True,
        fail_to_pass=sample_synthesized_task.fail_to_pass,
        full_suite=True,
        base_feature_failed=True,
        oracle_passed=True,
    )
    valid_task = sample_synthesized_task.model_copy(update={"attempts": [passing_attempt]})
    assert pipeline._stage1_problem(valid_task, baseline) is None

    assert "no Stage 1 attempts" in (
        pipeline._stage1_problem(sample_synthesized_task, baseline) or ""
    )

    failed_oracle = valid_task.model_copy(
        update={"attempts": [passing_attempt.model_copy(update={"oracle_passed": False})]}
    )
    assert "did not pass" in (pipeline._stage1_problem(failed_oracle, baseline) or "")

    not_full = valid_task.model_copy(
        update={"attempts": [passing_attempt.model_copy(update={"full_suite": False})]}
    )
    assert "full suite" in (pipeline._stage1_problem(not_full, baseline) or "")

    bad_p2p = valid_task.model_copy(update={"pass_to_pass": ["tests/test_other.py::a"]})
    assert "pass_to_pass differs" in (pipeline._stage1_problem(bad_p2p, baseline) or "")

    bad_f2p = valid_task.model_copy(
        update={"fail_to_pass": ["tests/test_feature_sample.py::test_other"]}
    )
    assert "fail_to_pass differs" in (pipeline._stage1_problem(bad_f2p, baseline) or "")


def test_mutate_resilience_validate_existing_error_and_corrupt_state(
    stubs: Stubs, sample_task_dir: Path, tmp_path: Path
) -> None:
    # Missing mutation_tester or run_mutations FactoryError never blocks task acceptance.
    saved_tester = stubs.modules_map.pop("mutation_tester")  # type: ignore[attr-defined]
    res1 = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"], run_mutations=True),
        run_id="run_20261129_100034",
        tasks_dir=tmp_path / "mut_t1",
    )
    assert res1.tasks[0].status == TaskStatus.HARBOR_PASSED
    assert any(
        "mutation testing skipped" in e.message and e.level == "warn"
        for e in _events("run_20261129_100034")
    )

    def _boom(*_a, **_k):  # type: ignore[no-untyped-def]
        raise HarborError("mutant runner exploded")

    stubs.modules_map["mutation_tester"] = saved_tester  # type: ignore[attr-defined]
    stubs.modules_map["mutation_tester"].run_mutations = _boom  # type: ignore[attr-defined]
    res2 = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"], run_mutations=True),
        run_id="run_20261129_100035",
        tasks_dir=tmp_path / "mut_t2",
    )
    assert res2.tasks[0].status == TaskStatus.HARBOR_PASSED
    assert any(
        "mutation testing failed: HarborError" in e.message and e.level == "error"
        for e in _events("run_20261129_100035")
    )

    # Corrupt state.json is skipped cleanly by load_run_records.
    corrupt_dir = pipeline.run_dir_for("run_20261129_100035") / "tasks" / "click-99-corrupt"
    corrupt_dir.mkdir(parents=True)
    (corrupt_dir / "state.json").write_text("{corrupt", encoding="utf-8")
    loaded = pipeline.load_run_records(pipeline.run_dir_for("run_20261129_100035"))
    assert "click-99-corrupt" not in loaded

    # Run-level HarborError during validate_existing fails the run and records run.json error.
    stubs.modules_map["harbor_runner"].validate_task = _boom  # type: ignore[attr-defined]
    with pytest.raises(HarborError, match="mutant runner exploded"):
        pipeline.validate_existing(sample_task_dir.parent, run_id="run_20261129_100036")
    meta = json.loads((pipeline.run_dir_for("run_20261129_100036") / "run.json").read_text())
    assert meta["status"] == "failed" and "mutant runner exploded" in meta["error"]


def test_reuses_cached_baseline_and_tracks_precheck_repair_attempts(
    stubs: Stubs, tmp_path: Path
) -> None:
    res1 = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"]),
        run_id="run_20261129_100037",
        tasks_dir=tmp_path / "cached_t1",
    )
    assert len(stubs.calls["baseline"]) == 1
    assert res1.tasks[0].status == TaskStatus.HARBOR_PASSED

    stubs.calls["baseline"].clear()

    def failing_synth(blueprint, snapshot, baseline, llm, emit):  # type: ignore[no-untyped-def]
        emit("info", "generation 1/4")
        emit("warn", "Stage 1 failed on attempt 1; repairing")
        emit("info", "generation 2/4")
        emit("warn", "Stage 1 failed on attempt 2; repairing")
        emit("info", "generation 3/4")
        raise PrecheckFailed("repairs exhausted")

    stubs.modules_map["synthesizer"].synthesize_task = failing_synth  # type: ignore[attr-defined]
    res2 = pipeline.run_pipeline(
        _cfg(count=1, axes=["parameter-validation"]),
        run_id="run_20261129_100038",
        tasks_dir=tmp_path / "cached_t2",
    )
    assert stubs.calls["baseline"] == []
    assert any("baseline reused for pinned commit" in e.message
               for e in _events("run_20261129_100038"))
    assert res2.tasks[0].status == TaskStatus.PRECHECK_FAILED
    assert res2.tasks[0].repair_attempts == 2
