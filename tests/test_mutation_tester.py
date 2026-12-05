"""mutation_tester tests: no Docker, Harbor or LLM (fake screener / fake Harbor runner).

Candidate and mutant code is only ever parsed with ``ast`` or applied with ``git apply`` to
temporary text files here; nothing is imported or executed.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from task_factory import mutation_tester as mt
from task_factory import sandbox_precheck
from task_factory.config import get_settings
from task_factory.errors import ConfigError
from task_factory.schemas import MutantSpec, ValidationOutcome, VerifierSummary
from tests.conftest import SAMPLE_TASK_ID

RUN_ID = "run_20261203_100000"
FOO = "src/click/foo.py"
BASE_FOO = '''def existing(value):
    if value > 5:
        raise RuntimeError("base")
    helper(value)
    return value == 1
'''
ADDED_FOO = '''

def check(value, items):
    """Docstring is never mutated."""
    if value > 3:
        raise ValueError("too big")
    validate(value)
    while value in items:
        value -= 1
    return value == 2
'''
PATCHED_FOO = BASE_FOO + ADDED_FOO
FOO_PATCH = mt.unified_diff(FOO, BASE_FOO, PATCHED_FOO)
BASE_LINES = len(BASE_FOO.splitlines())


def _sample_base_text(patch: str) -> str:
    """A parseable click-like testing.py whose hunk context sits at line 309, like upstream."""
    context = [line[1:] for line in patch.split("\n")
               if line.startswith((" ", "-")) and not line.startswith("--- ")]
    return ("class Result:\n" + "    # filler\n" * 305 + "    def stderr(self):\n"
            "        return self.x.replace(\n" + "\n".join(context) + "\n")


@pytest.fixture
def sample_reader(sample_task_dir: Path):
    patch = (sample_task_dir / "solution" / "solution.patch").read_text(encoding="utf-8")
    base = _sample_base_text(patch)
    return lambda path: base if path == "src/click/testing.py" else None


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


# --------------------------------------------------------------------------------------
# Patch helpers
# --------------------------------------------------------------------------------------


def test_added_lines_match_changed_lines():
    expected = set(range(BASE_LINES + 1, len(PATCHED_FOO.splitlines()) + 1)) - {BASE_LINES + 1,
                                                                                 BASE_LINES + 2}
    assert mt.added_lines(FOO_PATCH)[FOO] >= expected
    assert mt.changed_lines(BASE_FOO, PATCHED_FOO) >= expected
    assert not any(n <= BASE_LINES for n in mt.changed_lines(BASE_FOO, PATCHED_FOO))
    assert mt.patch_files(FOO_PATCH) == [FOO]


def test_unified_diff_round_trips_including_no_newline_at_eof():
    old, new = "a = 1\nb = 2", "a = 1\nb = 3"
    patch = mt.unified_diff(FOO, old, new)
    assert "\\ No newline at end of file" in patch
    assert mt.apply_patch({FOO: old}, patch) == {FOO: new}
    created = mt.unified_diff("src/click/new.py", None, "x = 1\n")
    assert "new file mode" in created and "--- /dev/null" in created
    assert mt.apply_patch({"src/click/new.py": None}, created) == {"src/click/new.py": "x = 1\n"}
    assert mt.unified_diff(FOO, "same\n", "same\n") == ""


def test_apply_patch_returns_none_when_it_does_not_apply():
    assert mt.apply_patch({FOO: "something else entirely\n"}, FOO_PATCH) is None


def test_apply_patch_output_is_lf_even_with_global_autocrlf():
    result = mt.apply_patch({FOO: BASE_FOO}, FOO_PATCH)
    assert result == {FOO: PATCHED_FOO} and "\r" not in result[FOO]


# --------------------------------------------------------------------------------------
# Mutant generation
# --------------------------------------------------------------------------------------


def test_generate_covers_all_six_operators_on_added_lines_only():
    mutants = mt.generate_mutants({FOO: BASE_FOO}, {FOO: PATCHED_FOO}, FOO_PATCH)
    assert [m.mutant_id for m in mutants] == ["c01", "c02", "c03", "c04", "c05", "c06"]
    assert {m.operator for m in mutants} == set(mt.OPERATORS)
    for m in mutants:
        assert m.file == FOO and m.line > BASE_LINES  # never a pre-existing line
        assert m.patch != FOO_PATCH and mt.patch_files(m.patch) == [FOO]
        mutated = mt.apply_patch({FOO: BASE_FOO}, m.patch)
        assert mutated is not None
        ast.parse(mutated[FOO])  # still valid Python (parsed, never executed)
        assert mutated[FOO].startswith(BASE_FOO)  # base code untouched
        assert '"""Docstring is never mutated."""' in mutated[FOO]
    assert len({m.patch for m in mutants}) == len(mutants)


@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        ("negate_condition", "if not (value > 3):"),
        ("drop_raise", '        pass\n    validate(value)'),
        ("early_return", "return None"),
        ("off_by_one", "if value > 4:"),
        ("swap_comparison", "if value >= 3:"),
        ("drop_call", '        raise ValueError("too big")\n    pass\n'),
    ],
)
def test_each_operator_rewrite(operator, expected):
    mutants = mt.generate_mutants({FOO: BASE_FOO}, {FOO: PATCHED_FOO}, FOO_PATCH, limit=50)
    first = next(m for m in mutants if m.operator == operator)
    assert expected in mt.apply_patch({FOO: BASE_FOO}, first.patch)[FOO]


def test_find_sites_special_cases():
    source = ("def f(x, flag=True):\n"
              "    if not x:\n"
              "        return None\n"
              "    return x in (1, 2)\n")
    sites = mt.find_sites(source, {1, 2, 3, 4})
    assert sites["negate_condition"][0].replacement == "x"  # drops the existing `not`
    assert [s.line for s in sites["early_return"]] == [4]  # `return None` (line 3) not mutated
    assert [s.replacement for s in sites["off_by_one"]] == ["2", "3"]  # bool True not mutated
    assert sites["swap_comparison"][0].replacement == "x not in (1, 2)"


@pytest.mark.parametrize(
    "patched",
    [
        BASE_FOO + "\n# only a comment\n",
        BASE_FOO + '\nCONSTANT_NAME = "text"\n',
    ],
)
def test_nothing_mutable_returns_empty(patched):
    patch = mt.unified_diff(FOO, BASE_FOO, patched)
    assert mt.generate_mutants({FOO: BASE_FOO}, {FOO: patched}, patch) == []


def test_non_click_files_are_ignored():
    path = "tests/helper.py"
    patch = mt.unified_diff(path, BASE_FOO, PATCHED_FOO)
    assert mt.generate_mutants({path: BASE_FOO}, {path: PATCHED_FOO}, patch) == []


def test_sample_task_patch_produces_mutants(sample_task_dir, sample_reader):
    patch = (sample_task_dir / "solution" / "solution.patch").read_text(encoding="utf-8")
    base = {"src/click/testing.py": sample_reader("src/click/testing.py")}
    patched = mt.apply_patch(base, patch)
    assert patched is not None
    mutants = mt.generate_mutants(base, patched, patch)
    assert len(mutants) == mt.MAX_CANDIDATES
    assert {"negate_condition", "early_return", "swap_comparison", "drop_call"} <= {
        m.operator for m in mutants}
    added = mt.changed_lines(base["src/click/testing.py"], patched["src/click/testing.py"])
    assert all(m.line in added for m in mutants)


# --------------------------------------------------------------------------------------
# Screening classification
# --------------------------------------------------------------------------------------


def _summary(**overrides) -> VerifierSummary:
    data = {"status": "ok", "reward": 0.0, "f2p_total": 7, "f2p_passed": 0, "p2p_total": 10,
            "p2p_passed": 10}
    data.update(overrides)
    return VerifierSummary(**data)


@pytest.mark.parametrize(
    ("summary", "collection_error", "verdict", "meaningful"),
    [
        (None, False, "broken", False),
        (_summary(status="error"), False, "broken", False),
        (_summary(reward=0.0), True, "broken", False),
        (_summary(reward=1.0, f2p_passed=7), False, "survived", False),
        (_summary(reward=0.4, f2p_passed=3), False, "killed", True),
        (_summary(reward=0.0, p2p_passed=9), False, "killed", False),
    ],
)
def test_classify_screen(summary, collection_error, verdict, meaningful):
    result = mt.classify_screen(summary, collection_error)
    assert (result.verdict, result.meaningful) == (verdict, meaningful)


# --------------------------------------------------------------------------------------
# run_mutations (fake screener + fake Harbor)
# --------------------------------------------------------------------------------------


def _outcome(mid: str, *, reward: float | None, accepted: bool, status: str = "ok",
             p2p: tuple[int, int] = (2434, 2434),
             f2p: tuple[int, int] = (3, 7)) -> ValidationOutcome:
    return ValidationOutcome(task_id=SAMPLE_TASK_ID, mode="mutant", reward=reward,
                             passed_feature=f2p[0], total_feature=f2p[1],
                             passed_regression=p2p[0], total_regression=p2p[1],
                             duration_sec=30.0, log_path="x/pytest.log", accepted=accepted,
                             status=status, mutant_id=mid)  # type: ignore[arg-type]


class FakeHarbor:
    def __init__(self, task_dir: Path, results: dict[str, ValidationOutcome]) -> None:
        self.task_dir = task_dir
        self.results = results
        self.calls: list[dict] = []

    def __call__(self, task_dir: Path, *, mode, out_dir, evidence_dir, mutant_id, task_id):  # type: ignore[no-untyped-def]
        settings = get_settings()
        expected = (Path(settings.cache_dir) / "mutants" / SAMPLE_TASK_ID / mutant_id
                    / SAMPLE_TASK_ID)
        assert Path(task_dir).resolve() == expected.resolve() and Path(task_dir).is_dir()
        assert mode == "mutant" and task_id == SAMPLE_TASK_ID
        assert Path(out_dir) == (Path(settings.artifacts_dir) / "harbor_runs" / RUN_ID
                                 / SAMPLE_TASK_ID / f"mutant_{mutant_id}")
        assert Path(out_dir).is_dir() and not any(Path(out_dir).iterdir())
        assert Path(evidence_dir) == (Path(settings.artifacts_dir) / "validation_evidence"
                                      / SAMPLE_TASK_ID / f"mutant_{mutant_id}")
        patch = (Path(task_dir) / "solution" / "solution.patch").read_bytes()
        original = (self.task_dir / "solution" / "solution.patch").read_bytes()
        assert patch != original and b"\r" not in patch
        self.calls.append({"mutant_id": mutant_id, "patch": patch.decode()})
        return self.results[mutant_id]


def _screener(verdicts: list[mt.ScreenResult]):
    queue = list(verdicts)
    seen: list[str] = []

    def screen(mutant: MutantSpec) -> mt.ScreenResult:
        seen.append(mutant.mutant_id)
        return queue.pop(0)

    screen.seen = seen  # type: ignore[attr-defined]
    return screen


BROKEN = mt.ScreenResult("broken", detail="collection error (import broken)")
SURVIVED = mt.ScreenResult("survived", reward=1.0)
KILLED_MEANINGFUL = mt.ScreenResult("killed", meaningful=True, reward=0.4)
KILLED_OTHER = mt.ScreenResult("killed", meaningful=False, reward=0.0)


def test_run_mutations_confirms_in_isolated_copies_and_reports(sample_task_dir, sample_reader):
    settings = get_settings()
    evidence = Path(settings.artifacts_dir) / "validation_evidence" / SAMPLE_TASK_ID
    stale = evidence / "mutant_m09"
    stale.mkdir(parents=True)
    (stale / "outcome.json").write_text("{}", encoding="utf-8")
    before = _tree_digest(sample_task_dir)

    screen = _screener([BROKEN, SURVIVED, KILLED_OTHER, SURVIVED, KILLED_MEANINGFUL,
                        KILLED_MEANINGFUL])
    harbor = FakeHarbor(sample_task_dir, {
        "m01": _outcome("m01", reward=0.4286, accepted=True),
        "m02": _outcome("m02", reward=0.0, accepted=True, p2p=(2000, 2434), f2p=(0, 7)),
        "m03": _outcome("m03", reward=0.0, accepted=False, status="error"),
    })
    outcomes = mt.run_mutations(sample_task_dir, RUN_ID, max_mutants=3, read_base=sample_reader,
                                screen=screen, harbor=harbor)

    assert [o.mutant_id for o in outcomes] == ["m01", "m02", "m03"]
    assert sum(o.accepted for o in outcomes) == 2  # the crashed m03 never counts as killed
    assert screen.seen == ["c01", "c02", "c03", "c04", "c05", "c06"]
    assert [c["mutant_id"] for c in harbor.calls] == ["m01", "m02", "m03"]
    assert _tree_digest(sample_task_dir) == before  # original package untouched
    assert not (Path(settings.cache_dir) / "mutants" / SAMPLE_TASK_ID / "m01").exists()
    assert not stale.exists()  # stale evidence from an older run removed

    report = json.loads((evidence / "mutants.json").read_text(encoding="utf-8"))
    assert (report["killed"], report["meaningful_kills"], report["total"]) == (2, 1, 3)
    assert report["kill_rate"] == pytest.approx(0.6667)
    assert report["screening"] == {"candidates": 6, "screened": 6, "killed": 3, "survived": 2,
                                   "broken": 1}
    # Ranking: meaningful kills (c05, c06) first, then the other kill (c03).
    assert [m["screen"]["meaningful"] for m in report["mutants"]] == [True, True, False]
    assert [m["screen"]["verdict"] for m in report["mutants"]] == ["killed"] * 3
    assert [m["outcome"]["meaningful_kill"] for m in report["mutants"]] == [True, False, False]
    assert {n["candidate_id"] for n in report["not_confirmed"]} == {"c01", "c02", "c04"}
    for mid in ("m01", "m02", "m03"):
        mutant_patch = (evidence / f"mutant_{mid}" / "mutant.patch").read_bytes()
        assert b"\r" not in mutant_patch and mutant_patch.startswith(b"diff --git")
    assert b"\r" not in (evidence / "mutants.json").read_bytes()


def test_run_mutations_includes_survivors_when_kills_are_scarce(sample_task_dir, sample_reader):
    screen = _screener([BROKEN, SURVIVED, KILLED_OTHER, SURVIVED, BROKEN, BROKEN])
    harbor = FakeHarbor(sample_task_dir, {
        "m01": _outcome("m01", reward=0.0, accepted=True, p2p=(10, 2434)),
        "m02": _outcome("m02", reward=1.0, accepted=False, f2p=(7, 7)),
        "m03": _outcome("m03", reward=1.0, accepted=False, f2p=(7, 7)),
    })
    outcomes = mt.run_mutations(sample_task_dir, RUN_ID, read_base=sample_reader,
                                screen=screen, harbor=harbor)
    assert [o.accepted for o in outcomes] == [True, False, False]  # true kill rate 1/3
    evidence = (Path(get_settings().artifacts_dir) / "validation_evidence" / SAMPLE_TASK_ID)
    report = json.loads((evidence / "mutants.json").read_text(encoding="utf-8"))
    assert [m["screen"]["verdict"] for m in report["mutants"]] == ["killed", "survived",
                                                                     "survived"]
    assert report["kill_rate"] == pytest.approx(0.3333)


def test_screening_stops_after_enough_meaningful_kills(sample_task_dir, sample_reader):
    screen = _screener([KILLED_MEANINGFUL] * 6)
    harbor = FakeHarbor(sample_task_dir, {
        f"m0{i}": _outcome(f"m0{i}", reward=0.5, accepted=True) for i in (1, 2)})
    outcomes = mt.run_mutations(sample_task_dir, RUN_ID, max_mutants=2, read_base=sample_reader,
                                screen=screen, harbor=harbor)
    assert len(outcomes) == 2 and screen.seen == ["c01", "c02"]


def test_all_broken_mutants_skip_harbor(sample_task_dir, sample_reader):
    def harbor(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("Harbor must not run when every mutant is broken")

    outcomes = mt.run_mutations(sample_task_dir, RUN_ID, read_base=sample_reader,
                                screen=_screener([BROKEN] * 6), harbor=harbor)
    assert outcomes == []
    report = json.loads((Path(get_settings().artifacts_dir) / "validation_evidence"
                         / SAMPLE_TASK_ID / "mutants.json").read_text(encoding="utf-8"))
    assert report["total"] == 0 and report["kill_rate"] is None
    assert report["screening"]["broken"] == 6


def test_nothing_mutable_returns_empty_without_screening(sample_task_dir, sample_reader,
                                                         monkeypatch):
    monkeypatch.setattr(mt, "generate_mutants", lambda *a, **k: [])

    def never(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("must not be called")

    assert mt.run_mutations(sample_task_dir, RUN_ID, read_base=sample_reader, screen=never,
                            harbor=never) == []
    report = json.loads((Path(get_settings().artifacts_dir) / "validation_evidence"
                         / SAMPLE_TASK_ID / "mutants.json").read_text(encoding="utf-8"))
    assert report["screening"]["candidates"] == 0 and report["mutants"] == []


def test_patch_that_does_not_apply_is_config_error(sample_task_dir):
    with pytest.raises(ConfigError, match="does not apply"):
        mt.run_mutations(sample_task_dir, RUN_ID, read_base=lambda _p: "unrelated\n",
                         screen=_screener([]), harbor=lambda **_k: None)


@pytest.mark.parametrize("run_id", ["", "../x", "a/b", ".."])
def test_invalid_run_id(sample_task_dir, run_id):
    with pytest.raises(ConfigError):
        mt.run_mutations(sample_task_dir, run_id)


@pytest.mark.parametrize("max_mutants", [0, -1, True, "3", 1.5])
def test_invalid_max_mutants(sample_task_dir, max_mutants):
    with pytest.raises(ConfigError, match="max_mutants"):
        mt.run_mutations(sample_task_dir, RUN_ID, max_mutants=max_mutants)


def test_invalid_task_dir(tmp_path, sample_task_dir):
    with pytest.raises(ConfigError, match="not found"):
        mt.run_mutations(tmp_path / "click-07-missing", RUN_ID)
    bad = tmp_path / "Not_A_Task"
    shutil.copytree(sample_task_dir, bad)
    with pytest.raises(ConfigError, match="invalid task_id"):
        mt.run_mutations(bad, RUN_ID)


# --------------------------------------------------------------------------------------
# Default sandbox screener (sandbox helpers faked; no Docker)
# --------------------------------------------------------------------------------------


def _fake_sandbox(monkeypatch, base_files: dict[str, str], *, results: dict, summary: dict):
    seen: dict = {"specs": [], "removed": []}

    def add_worktree(mirror, path, base_commit):  # type: ignore[no-untyped-def]
        for rel, content in base_files.items():
            target = Path(path) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode())
        return Path(path)

    def run_container(spec):  # type: ignore[no-untyped-def]
        seen["specs"].append(spec)
        mounts = {m.target: Path(m.source) for m in spec.mounts}
        seen["applied"] = (mounts["/app"] / "src/click/testing.py").read_text(encoding="utf-8")
        seen["payload"] = sorted(p.name for p in mounts["/tests"].iterdir())
        logs = mounts["/logs/verifier"]
        (logs / "verifier_summary.json").write_text(json.dumps(summary), encoding="utf-8")
        (logs / "test_results.json").write_text(json.dumps({"results": results}),
                                                encoding="utf-8")
        return sandbox_precheck.ContainerResult(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr(sandbox_precheck, "require_mirror", lambda mirror, sha: Path("mirror"))
    monkeypatch.setattr(sandbox_precheck, "ensure_sandbox_image", lambda sha: "img:test")
    monkeypatch.setattr(sandbox_precheck, "add_worktree", add_worktree)
    monkeypatch.setattr(sandbox_precheck, "remove_worktree",
                        lambda mirror, path: seen["removed"].append(Path(path)))
    monkeypatch.setattr(sandbox_precheck, "run_container", run_container)
    return seen


def _screen_one(sample_task_dir, sample_reader, monkeypatch, *, results, summary):
    patch = (sample_task_dir / "solution" / "solution.patch").read_text(encoding="utf-8")
    base = {"src/click/testing.py": sample_reader("src/click/testing.py")}
    mutant = mt.generate_mutants(base, mt.apply_patch(base, patch), patch)[0]
    seen = _fake_sandbox(monkeypatch, base, results=results, summary=summary)
    screener = mt.SandboxScreener(
        task_id=SAMPLE_TASK_ID, base_commit="0" * 40, feature_name="test_feature_x.py",
        feature_code="def test_x():\n    pass\n", fail_to_pass=["tests/test_feature_x.py::test_x"],
        pass_to_pass=["tests/test_basic.py::test_a"])
    return mutant, screener(mutant), seen


def test_sandbox_screener_runs_test_sh_in_network_none_container(sample_task_dir, sample_reader,
                                                                 monkeypatch):
    summary = {"status": "ok", "reward": 0.0, "f2p_total": 1, "f2p_passed": 0, "p2p_total": 1,
               "p2p_passed": 1}
    mutant, result, seen = _screen_one(sample_task_dir, sample_reader, monkeypatch,
                                       results={"tests/test_basic.py::test_a": "passed"},
                                       summary=summary)
    assert (result.verdict, result.meaningful) == ("killed", True)
    spec = seen["specs"][0]
    assert spec.command == ("bash", "/tests/test.sh") and spec.env["FAST_MODE"] == "1"
    argv = sandbox_precheck.build_docker_run_argv(spec)
    assert argv[argv.index("--network") + 1] == "none"
    assert "if not (lines[-1] == \"\"):" in seen["applied"]  # mutant applied in the worktree
    assert {"test.sh", "test_feature_x.py", "fail_to_pass.json", "pass_to_pass.json",
            "verifier"} <= set(seen["payload"])
    root = Path(get_settings().cache_dir) / "mutants" / SAMPLE_TASK_ID / "screen"
    assert seen["removed"] and not (root / mutant.mutant_id).exists()  # cleaned up


def test_sandbox_screener_marks_collection_errors_broken(sample_task_dir, sample_reader,
                                                         monkeypatch):
    summary = {"status": "ok", "reward": 0.0, "f2p_total": 1, "f2p_passed": 0, "p2p_total": 1,
               "p2p_passed": 0}
    _mutant, result, _seen = _screen_one(
        sample_task_dir, sample_reader, monkeypatch,
        results={"<collection-error>::tests/test_basic.py": "error"}, summary=summary)
    assert result.verdict == "broken"


# --------------------------------------------------------------------------------------
# Mirror reader (real git, temporary repository)
# --------------------------------------------------------------------------------------


def test_mirror_reader_reads_files_at_base_commit(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "mirror"
    (repo / "src" / "click").mkdir(parents=True)
    (repo / "src" / "click" / "core.py").write_bytes(b"x = 1\n")

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=false", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    sha = git("rev-parse", "HEAD")
    monkeypatch.setattr(sandbox_precheck, "require_mirror", lambda mirror, base: repo)
    read = mt.mirror_reader(sha)
    assert read("src/click/core.py") == "x = 1\n"
    assert read("src/click/missing.py") is None
