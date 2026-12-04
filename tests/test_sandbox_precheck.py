"""Tests for task_factory/sandbox_precheck.py (owner: Mrityunjay).

Unit tests use a real temporary git mirror (real ``git worktree``/``diff``/``apply``) and a
fake container runner, so no Docker daemon is needed and no candidate code is executed.
Tests marked ``docker`` need a running Docker daemon (excluded from CI by default).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from task_factory import sandbox_precheck as sp
from task_factory.errors import ConfigError, RepoStateError, SandboxError
from task_factory.schemas import BaselineResult, CandidateFiles

RUN_ID = "run_20261129_120000"
TASK_ID = "click-01-result-lines"
FEATURE = "tests/test_feature_result_lines.py"
P2P = ["tests/test_testing.py::test_existing"]
F2P = [f"{FEATURE}::test_a", f"{FEATURE}::test_b", f"{FEATURE}::test_c"]
MARKER = "FEATURE_MARKER"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "core.autocrlf=false", "-C", str(repo), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def mirror(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / ".cache" / "click-mirror"
    (repo / "src" / "click").mkdir(parents=True)
    (repo / "tests").mkdir()
    # LF bytes, like the real mirror (cloned with core.autocrlf=false).
    (repo / "src" / "click" / "__init__.py").write_bytes(b"VERSION = 1\n")
    (repo / "src" / "click" / "testing.py").write_bytes(b"def run():\n    return 1\n")
    (repo / "tests" / "test_testing.py").write_bytes(b"def test_existing():\n    pass\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _candidate(**overrides: object) -> CandidateFiles:
    values: dict = {
        "source_files": {
            "src/click/testing.py": f"def run():\n    return 2  # {MARKER}\n",
            "src/click/lines.py": "def lines(text):\n    return text.split('\\n')\n",
        },
        "feature_test_filename": FEATURE,
        "feature_test_code": "def test_a():\n    pass\n\ndef test_b():\n    pass\n\n"
                             "def test_c():\n    pass\n",
    }
    values.update(overrides)
    return CandidateFiles(**values)


def _summary(reward: float, f2p_passed: int, *, status: str = "ok", p2p_ok: bool = True,
             fast: bool = False) -> dict:
    return {"schema_version": 1, "status": status, "reward": reward, "errors": [],
            "fast_mode": fast, "pytest_exit_code": 0 if reward == 1.0 else 1,
            "f2p_total": 3, "f2p_passed": f2p_passed, "p2p_total": 1,
            "p2p_passed": 1 if p2p_ok else 0, "f2p_not_passed": [],
            "p2p_not_passed": [] if p2p_ok else P2P}


class FakeDocker:
    """Simulates the sandbox container: collection output and test.sh verifier summaries."""

    def __init__(self, *, collected: list[str] | None = None, oracle: dict | None = None,
                 base: dict | None = None, timeout_on: str | None = None) -> None:
        self.collected = F2P if collected is None else collected
        self.oracle = oracle or _summary(1.0, 3)
        self.base = base or _summary(0.0, 0)
        self.timeout_on = timeout_on
        self.specs: list[sp.ContainerSpec] = []
        self.payloads: list[dict] = []

    def __call__(self, spec: sp.ContainerSpec) -> sp.ContainerResult:
        self.specs.append(spec)
        mounts = {m.target: Path(m.source) for m in spec.mounts}
        if "--collect-only" in spec.command:
            return sp.ContainerResult(exit_code=0, stdout="\n".join(self.collected) + "\n\n3 "
                                      "tests collected\n", stderr="")
        patched = MARKER in (mounts["/app"] / "src/click/testing.py").read_text("utf-8")
        mode = "oracle" if patched else "base"
        payload = mounts["/tests"]
        self.payloads.append({
            "mode": mode,
            "files": sorted(p.relative_to(payload).as_posix()
                            for p in payload.rglob("*") if p.is_file()),
            "f2p": json.loads((payload / "fail_to_pass.json").read_text("utf-8")),
            "env": dict(spec.env),
            "new_file_present": (mounts["/app"] / "src/click/lines.py").exists(),
        })
        if self.timeout_on == mode:
            return sp.ContainerResult(exit_code=None, stdout="", stderr="", timed_out=True)
        logs = mounts["/logs/verifier"]
        summary = self.oracle if patched else self.base
        (logs / "verifier_summary.json").write_text(json.dumps(summary), encoding="utf-8")
        (logs / "pytest.log").write_text(f"{mode} log\n", encoding="utf-8")
        return sp.ContainerResult(exit_code=0, stdout="", stderr="")


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mirror: tuple[Path, str]):
    monkeypatch.setattr(sp, "ensure_sandbox_image", lambda sha: f"click-sandbox:{sha[:12]}")
    attempts = tmp_path / "artifacts" / "runs" / RUN_ID / "tasks"
    sp.set_run_context(RUN_ID, attempts)
    yield attempts
    sp.clear_run_context()


def _baseline(sha: str) -> BaselineResult:
    return BaselineResult(base_commit=sha, pass_to_pass=P2P, duration_sec=0.0)


# --------------------------------------------------------------------------------------
# Docker argv / isolation
# --------------------------------------------------------------------------------------


def test_docker_argv_always_isolated(tmp_path: Path) -> None:
    spec = sp.ContainerSpec(
        image="click-sandbox:abc", command=("bash", "/tests/test.sh"),
        mounts=(sp.Mount(tmp_path / "wt", "/app"), sp.Mount(tmp_path / "p", "/tests", True)),
        env={"Z": "1", "A": "2"}, name="tf-x",
    )
    argv = sp.build_docker_run_argv(spec)
    assert argv[:3] == ["docker", "run", "--rm"]
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--cpus") + 1] == "2"
    assert argv[argv.index("--memory") + 1] == "2g"
    assert argv[argv.index("--pids-limit") + 1] == "512"
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert mounts[0].endswith("target=/app") and mounts[1].endswith("target=/tests,readonly")
    envs = [argv[i + 1] for i, a in enumerate(argv) if a == "--env"]
    assert envs == ["A=2", "Z=1"]
    assert argv[-3:] == ["click-sandbox:abc", "bash", "/tests/test.sh"]


def test_run_container_kills_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[list[str]] = []

    def fake_run(argv, **_kw):  # type: ignore[no-untyped-def]
        if argv[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(argv, 1)
        killed.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(sp.subprocess, "run", fake_run)
    result = sp.run_container(sp.ContainerSpec(image="i", command=("true",), name="tf-t",
                                               timeout_sec=1))
    assert result.timed_out and result.exit_code is None
    assert killed == [["docker", "rm", "-f", "tf-t"]]


def test_run_container_kills_on_keyboard_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[list[str]] = []

    def fake_run(argv, **_kw):  # type: ignore[no-untyped-def]
        if argv[:2] == ["docker", "run"]:
            raise KeyboardInterrupt
        killed.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(sp.subprocess, "run", fake_run)
    with pytest.raises(KeyboardInterrupt):
        sp.run_container(sp.ContainerSpec(image="i", command=("true",), name="tf-int",
                                          timeout_sec=1))
    assert killed == [["docker", "rm", "-f", "tf-int"]]


def test_run_container_without_docker_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_a, **_kw):  # type: ignore[no-untyped-def]
        raise FileNotFoundError

    monkeypatch.setattr(sp.subprocess, "run", missing)
    with pytest.raises(SandboxError, match="docker executable not found"):
        sp.run_container(sp.ContainerSpec(image="i", command=("true",)))


# --------------------------------------------------------------------------------------
# Sandbox image
# --------------------------------------------------------------------------------------


SHA = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"


def _fake_cli(calls: list[list[str]], *, labels: dict | None, build_rc: int = 0):
    def fake(args: list[str], *, timeout: float):  # type: ignore[no-untyped-def]
        calls.append(args)
        if args[:2] == ["image", "inspect"]:
            if labels is None:
                return subprocess.CompletedProcess(args, 1, "", "No such image")
            return subprocess.CompletedProcess(args, 0, json.dumps(labels), "")
        return subprocess.CompletedProcess(args, build_rc, "", "build broke")
    return fake


def test_ensure_image_builds_from_rendered_dockerfile(monkeypatch: pytest.MonkeyPatch,
                                                       tmp_path: Path) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(sp, "_docker_cli", _fake_cli(calls, labels=None))
    assert sp.ensure_sandbox_image(SHA) == "click-sandbox:cf19179e8e2f"
    build = calls[-1]
    assert build[0] == "build" and "click-sandbox:cf19179e8e2f" in build
    context = Path(build[-1])
    rendered = sp.render_dockerfile(SHA)
    assert (context / "Dockerfile").read_bytes() == rendered.encode("utf-8")
    label = build[build.index("--label") + 1]
    assert label.startswith(sp.DOCKERFILE_LABEL + "=")


def test_ensure_image_reuses_up_to_date_image(monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    digest = hashlib.sha256(sp.render_dockerfile(SHA).encode()).hexdigest()
    calls: list[list[str]] = []
    monkeypatch.setattr(sp, "_docker_cli", _fake_cli(calls, labels={sp.DOCKERFILE_LABEL: digest}))
    sp.ensure_sandbox_image(SHA)
    assert [c[0] for c in calls] == ["image"]


def test_ensure_image_build_failure_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sp, "_docker_cli", _fake_cli([], labels={"x": "stale"}, build_rc=1))
    with pytest.raises(SandboxError, match="docker build"):
        sp.ensure_sandbox_image(SHA)


def test_ensure_image_rejects_bad_sha() -> None:
    with pytest.raises(ConfigError):
        sp.ensure_sandbox_image("main")


# --------------------------------------------------------------------------------------
# Candidate validation / helpers
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [
    "src/click/../evil.py", "tests/test_x.py", "src/click/conftest.py", "/src/click/a.py",
    "src\\click\\a.py", "src/click/a.txt", "src/a.py", "src/click/./a.py", "C:/src/click/a.py",
    "pyproject.toml",
])
def test_validate_candidate_rejects_out_of_scope_paths(path: str) -> None:
    issues = sp.validate_candidate(_candidate(source_files={path: "x = 1\n"}))
    assert any("not allowed" in i for i in issues)


def test_validate_candidate_parses_but_never_executes(tmp_path: Path) -> None:
    sentinel = tmp_path / "executed"
    code = f"open({str(sentinel)!r}, 'w').write('x')\n"
    assert sp.validate_candidate(_candidate(source_files={"src/click/a.py": code})) == []
    assert not sentinel.exists()


def test_validate_candidate_reports_syntax_errors_and_missing_tests() -> None:
    issues = sp.validate_candidate(_candidate(
        source_files={"src/click/a.py": "def broken(:\n"},
        feature_test_code="def helper():\n    pass\n",
    ))
    assert any("SyntaxError" in i for i in issues)
    assert any("defines no test functions" in i for i in issues)
    assert sp.validate_candidate(_candidate(source_files={})) == [
        "candidate changes no source files under src/click/"]


def test_aggregate_baseline_classifies_outcomes() -> None:
    runs = [
        {"t::ok": "passed", "t::skip": "skipped", "t::flaky": "passed", "t::bad": "failed"},
        {"t::ok": "passed", "t::skip": "skipped", "t::flaky": "failed", "t::bad": "failed"},
        {"t::ok": "passed", "t::skip": "skipped", "t::flaky": "passed", "t::bad": "failed"},
    ]
    stable, excluded = sp.aggregate_baseline(runs)
    assert stable == ["t::ok"]
    assert excluded == {"t::skip": "skipped", "t::flaky": "flaky", "t::bad": "failed"}


def test_acceptance_rules_match_task_interface() -> None:
    from task_factory.schemas import VerifierSummary

    assert sp.base_accepted(VerifierSummary.model_validate(_summary(0.0, 0)))
    assert not sp.base_accepted(VerifierSummary.model_validate(_summary(0.0, 0, status="error")))
    assert not sp.base_accepted(VerifierSummary.model_validate(_summary(0.0, 0, p2p_ok=False)))
    assert not sp.base_accepted(VerifierSummary.model_validate(_summary(0.3333, 1)))
    assert sp.oracle_accepted(VerifierSummary.model_validate(_summary(1.0, 3)))
    assert not sp.oracle_accepted(VerifierSummary.model_validate(_summary(1.0, 3,
                                                                          status="error")))
    assert not sp.oracle_accepted(None)


def test_scratch_guard_refuses_paths_outside_cache(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="outside"):
        sp.add_worktree(tmp_path, tmp_path / "elsewhere", SHA)


def test_require_mirror_refuses_non_root_repo(tmp_path: Path, mirror: tuple[Path, str]) -> None:
    repo, sha = mirror
    nested = repo / "src"  # inside a repo but not its root
    with pytest.raises(RepoStateError):
        sp.require_mirror(nested, sha)
    assert sp.require_mirror(repo, sha) == repo.resolve()


# --------------------------------------------------------------------------------------
# verify_in_worktree
# --------------------------------------------------------------------------------------


def test_verify_in_worktree_happy_path(monkeypatch, sandbox, mirror) -> None:
    _repo, sha = mirror
    fake = FakeDocker()
    monkeypatch.setattr(sp, "run_container", fake)

    result = sp.verify_in_worktree(TASK_ID, 1, _candidate(), _baseline(sha), full_suite=True)

    assert result.patch_applies and result.oracle_passed and result.base_feature_failed
    assert result.fail_to_pass == F2P
    assert result.error_summary == ""
    assert "diff --git a/src/click/lines.py b/src/click/lines.py" in result.solution_patch
    assert "diff --git a/src/click/testing.py b/src/click/testing.py" in result.solution_patch
    assert "tests/" not in result.solution_patch  # feature test is never part of the patch
    # Order: collect -> oracle (patched) -> base (clean, new file removed).
    assert [p["mode"] for p in fake.payloads] == ["oracle", "base"]
    assert fake.payloads[0]["new_file_present"] and not fake.payloads[1]["new_file_present"]
    for payload in fake.payloads:
        assert payload["f2p"] == F2P
        assert payload["env"] == {}  # full suite: no FAST_MODE / PYTEST_TARGETS
        assert {"test.sh", "verifier/reward_plugin.py", "verifier/compute_reward.py",
                "fail_to_pass.json", "pass_to_pass.json",
                "test_feature_result_lines.py"} <= set(payload["files"])
    for spec in fake.specs:
        argv = sp.build_docker_run_argv(spec)
        assert argv[argv.index("--network") + 1] == "none"
    log_dir = Path(result.log_dir)
    assert json.loads((log_dir / "precheck.json").read_text("utf-8"))["oracle_passed"] is True
    # Passing attempt: worktree removed.
    assert not sp.worktree_path(RUN_ID, TASK_ID, 1).exists()


def test_verify_in_worktree_fast_mode_targets(monkeypatch, sandbox, mirror) -> None:
    _repo, sha = mirror
    fake = FakeDocker()
    monkeypatch.setattr(sp, "run_container", fake)
    sp.verify_in_worktree(TASK_ID, 1, _candidate(), _baseline(sha), full_suite=False)
    env = fake.payloads[0]["env"]
    assert env["FAST_MODE"] == "1"
    assert env["PYTEST_TARGETS"].split() == [FEATURE, "tests/test_testing.py"]


def test_verify_in_worktree_oracle_failure_is_data(monkeypatch, sandbox, mirror) -> None:
    _repo, sha = mirror
    fake = FakeDocker(oracle=_summary(0.6667, 2))
    monkeypatch.setattr(sp, "run_container", fake)
    result = sp.verify_in_worktree(TASK_ID, 2, _candidate(), _baseline(sha), full_suite=True)
    assert result.patch_applies and not result.oracle_passed and result.base_feature_failed
    assert "oracle run" in result.error_summary and "oracle log" in result.error_summary
    assert len(result.error_summary) <= sp.MAX_ERROR_SUMMARY_CHARS + 40
    assert sp.worktree_path(RUN_ID, TASK_ID, 2).exists()  # kept for debugging until run end
    sp.cleanup_run(mirror[0], RUN_ID)
    assert not sp.worktree_path(RUN_ID, TASK_ID, 2).exists()


def test_verify_in_worktree_base_must_fail_feature_tests(monkeypatch, sandbox, mirror) -> None:
    _repo, sha = mirror
    monkeypatch.setattr(sp, "run_container", FakeDocker(base=_summary(0.3333, 1)))
    result = sp.verify_in_worktree(TASK_ID, 1, _candidate(), _baseline(sha), full_suite=True)
    assert result.oracle_passed and not result.base_feature_failed
    assert "base run" in result.error_summary


def test_verify_in_worktree_invalid_candidate_never_runs(monkeypatch, sandbox, mirror) -> None:
    _repo, sha = mirror
    fake = FakeDocker()
    monkeypatch.setattr(sp, "run_container", fake)
    bad = _candidate(source_files={"tests/conftest.py": "x = 1\n"})
    result = sp.verify_in_worktree(TASK_ID, 1, bad, _baseline(sha), full_suite=True)
    assert not result.patch_applies and "not allowed" in result.error_summary
    assert fake.specs == []


@pytest.mark.parametrize("collected", [F2P[:2], [f"{FEATURE}::t{i}" for i in range(11)]])
def test_verify_in_worktree_f2p_count_bounds(monkeypatch, sandbox, mirror, collected) -> None:
    _repo, sha = mirror
    fake = FakeDocker(collected=collected)
    monkeypatch.setattr(sp, "run_container", fake)
    result = sp.verify_in_worktree(TASK_ID, 1, _candidate(), _baseline(sha), full_suite=True)
    assert "expected 3-10" in result.error_summary and not result.oracle_passed
    assert fake.payloads == []  # no verifier runs after a bad collection


def test_verify_in_worktree_identical_files_give_empty_patch(monkeypatch, sandbox,
                                                            mirror) -> None:
    _repo, sha = mirror
    monkeypatch.setattr(sp, "run_container", FakeDocker())
    same = _candidate(source_files={"src/click/testing.py": "def run():\n    return 1\n"})
    result = sp.verify_in_worktree(TASK_ID, 1, same, _baseline(sha), full_suite=True)
    assert "empty patch" in result.error_summary and not result.patch_applies


def test_verify_in_worktree_timeout_recorded(monkeypatch, sandbox, mirror) -> None:
    _repo, sha = mirror
    monkeypatch.setattr(sp, "run_container", FakeDocker(timeout_on="oracle"))
    result = sp.verify_in_worktree(TASK_ID, 1, _candidate(), _baseline(sha), full_suite=True)
    assert not result.oracle_passed and "timed out" in result.error_summary


def test_verify_in_worktree_rejects_bad_task_id(sandbox, mirror) -> None:
    with pytest.raises(ConfigError):
        sp.verify_in_worktree("../escape", 1, _candidate(), _baseline(mirror[1]),
                              full_suite=True)


# --------------------------------------------------------------------------------------
# collect_baseline
# --------------------------------------------------------------------------------------


def _baseline_docker(results_per_run: list[dict], exit_code: int = 1):
    calls: list[sp.ContainerSpec] = []

    def fake(spec: sp.ContainerSpec) -> sp.ContainerResult:
        calls.append(spec)
        logs = next(Path(m.source) for m in spec.mounts if m.target == "/logs/verifier")
        payload = {"exitstatus": exit_code, "results": results_per_run[len(calls) - 1]}
        (logs / "test_results.json").write_text(json.dumps(payload), encoding="utf-8")
        return sp.ContainerResult(exit_code=exit_code, stdout="", stderr="")

    return fake, calls


def test_collect_baseline_keeps_stable_passes(monkeypatch, sandbox, mirror) -> None:
    repo, sha = mirror
    runs = [{"a::1": "passed", "a::2": "skipped", "a::3": "passed"},
            {"a::1": "passed", "a::2": "skipped", "a::3": "failed"},
            {"a::1": "passed", "a::2": "skipped", "a::3": "passed"}]
    fake, calls = _baseline_docker(runs)
    monkeypatch.setattr(sp, "run_container", fake)
    result = sp.collect_baseline(repo, sha, runs=3)
    assert result.pass_to_pass == ["a::1"]
    assert result.excluded == {"a::2": "skipped", "a::3": "flaky"}
    assert len(calls) == 3
    spec = calls[0]
    assert spec.env["PYTHONPATH"] == "/tests/verifier" and spec.env["COLUMNS"] == "80"
    assert "reward_plugin" in spec.command and "--continue-on-collection-errors" in spec.command


def test_collect_baseline_not_green_raises(monkeypatch, sandbox, mirror) -> None:
    repo, sha = mirror
    fake, _ = _baseline_docker([{"a::1": "passed", "a::bad": "failed"}] * 3)
    monkeypatch.setattr(sp, "run_container", fake)
    with pytest.raises(RepoStateError, match="not 100% green"):
        sp.collect_baseline(repo, sha, runs=3)


def test_collect_baseline_pytest_crash_raises(monkeypatch, sandbox, mirror) -> None:
    repo, sha = mirror
    fake, _ = _baseline_docker([{"a::1": "passed"}] * 3, exit_code=2)
    monkeypatch.setattr(sp, "run_container", fake)
    with pytest.raises(SandboxError, match="exit code 2"):
        sp.collect_baseline(repo, sha, runs=3)


def test_collect_baseline_error_paths(
    monkeypatch: pytest.MonkeyPatch, sandbox, mirror
) -> None:
    repo, sha = mirror
    with pytest.raises(ConfigError, match="runs must be >= 1"):
        sp.collect_baseline(repo, sha, runs=0)

    def _timeout(spec: sp.ContainerSpec) -> sp.ContainerResult:
        return sp.ContainerResult(exit_code=None, stdout="", stderr="", timed_out=True)

    monkeypatch.setattr(sp, "run_container", _timeout)
    with pytest.raises(SandboxError, match="timed out"):
        sp.collect_baseline(repo, sha, runs=1)

    def _missing_json(spec: sp.ContainerSpec) -> sp.ContainerResult:
        return sp.ContainerResult(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr(sp, "run_container", _missing_json)
    with pytest.raises(SandboxError, match="test_results.json missing"):
        sp.collect_baseline(repo, sha, runs=1)

    def _bad_json(spec: sp.ContainerSpec) -> sp.ContainerResult:
        logs = next(Path(m.source) for m in spec.mounts if m.target == "/logs/verifier")
        (logs / "test_results.json").write_text("{corrupt", encoding="utf-8")
        return sp.ContainerResult(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr(sp, "run_container", _bad_json)
    with pytest.raises(SandboxError, match="unreadable test_results.json"):
        sp.collect_baseline(repo, sha, runs=1)

    def _non_dict(spec: sp.ContainerSpec) -> sp.ContainerResult:
        logs = next(Path(m.source) for m in spec.mounts if m.target == "/logs/verifier")
        (logs / "test_results.json").write_text(json.dumps({"results": ["x"]}), encoding="utf-8")
        return sp.ContainerResult(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr(sp, "run_container", _non_dict)
    with pytest.raises(SandboxError, match="no results mapping"):
        sp.collect_baseline(repo, sha, runs=1)

    fake, _ = _baseline_docker([{"a::1": "skipped"}])
    monkeypatch.setattr(sp, "run_container", fake)
    with pytest.raises(RepoStateError, match="no passing tests"):
        sp.collect_baseline(repo, sha, runs=1)


def test_verify_in_worktree_patch_apply_and_collection_failures(
    monkeypatch: pytest.MonkeyPatch, sandbox, mirror
) -> None:
    _repo, sha = mirror
    real_git = sp._git

    def fail_apply_check(repo: Path, *args: str, check: bool = True):  # type: ignore[no-untyped-def]
        if args[:2] == ("apply", "--check"):
            return subprocess.CompletedProcess(["git"], 1, stdout="", stderr="hunk failed")
        return real_git(repo, *args, check=check)

    monkeypatch.setattr(sp, "_git", fail_apply_check)
    monkeypatch.setattr(sp, "run_container", FakeDocker())
    result = sp.verify_in_worktree(TASK_ID, 1, _candidate(), _baseline(sha), full_suite=True)
    assert not result.patch_applies and "does not apply" in result.error_summary

    monkeypatch.setattr(sp, "_git", real_git)

    def collect_crash(spec: sp.ContainerSpec) -> sp.ContainerResult:
        if "--collect-only" in spec.command:
            return sp.ContainerResult(exit_code=2, stdout="", stderr="SyntaxError in feature test")
        raise AssertionError("verifier must not run after collection error")

    monkeypatch.setattr(sp, "run_container", collect_crash)
    result2 = sp.verify_in_worktree(TASK_ID, 2, _candidate(), _baseline(sha), full_suite=True)
    assert result2.patch_applies and not result2.oracle_passed
    assert "collection" in result2.error_summary.lower() or "exit 2" in result2.error_summary


def test_ensure_sandbox_image_stale_rebuild_and_build_failure(
    monkeypatch: pytest.MonkeyPatch, mirror
) -> None:
    _repo, sha = mirror
    calls: list[list[str]] = []

    def fake_cli(args: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                args, 0, stdout=json.dumps({"click_task_factory.dockerfile_sha256": "stale"})
            )
        return subprocess.CompletedProcess(args, 0, stdout="built", stderr="")

    monkeypatch.setattr(sp, "_docker_cli", fake_cli)
    tag = sp.ensure_sandbox_image(sha)
    assert tag.endswith(sha[:12])
    assert any(c[0] == "build" for c in calls)

    def fail_build(args: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="not found")
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="apt-get failed")

    monkeypatch.setattr(sp, "_docker_cli", fail_build)
    with pytest.raises(SandboxError, match="docker build"):
        sp.ensure_sandbox_image(sha)


def test_cleanup_run_and_remove_worktree_retry_edges(
    monkeypatch: pytest.MonkeyPatch, sandbox, mirror, tmp_path: Path
) -> None:
    repo, _ = mirror
    with pytest.raises(ConfigError, match="invalid run_id"):
        sp.cleanup_run(repo, "../escape")

    # Non-existent run directory is a safe no-op.
    sp.cleanup_run(repo, "run_20261129_999999")

    # Exhausting OSError retries on worktree removal logs warning cleanly without crashing.
    wt = tmp_path / ".cache" / "worktrees" / "locked-wt"
    wt.mkdir(parents=True)
    monkeypatch.setattr(sp.time, "sleep", lambda _sec: None)
    monkeypatch.setattr(sp, "_rmtree", lambda _p: (_ for _ in ()).throw(OSError("busy")))
    sp.remove_worktree(repo, wt)


# --------------------------------------------------------------------------------------
# Real Docker (local only: pytest -m docker)
# --------------------------------------------------------------------------------------


@pytest.mark.docker
def test_docker_sandbox_has_no_network() -> None:
    image = sp.ensure_sandbox_image(SHA)
    result = sp.run_container(sp.ContainerSpec(
        image=image, timeout_sec=120, name="tf-network-probe",
        command=("python", "-c", "import socket; socket.create_connection(('1.1.1.1', 53), 3)"),
    ))
    assert result.exit_code not in (0, None)
