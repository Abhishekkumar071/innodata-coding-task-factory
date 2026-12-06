"""Task synthesis: instruction.md + search/replace edits + feature tests, with Stage 1 repair.

Owner: Alok Tiwari. Contract: ``docs/IMPLEMENTATION.md`` §4.4, ``docs/architecture.md`` §4, §5,
§11 (T3 leak, T4 spec-test consistency, T5 patch scope, T6 anti-weakening), ADR-04.

:func:`synthesize_task` loops up to ``1 + MAX_REPAIR_ATTEMPTS`` generations:

1. ask the LLM (``prompts/synthesize_v2.md``) for ``instruction_md``, small search/replace
   ``edits`` on the exact base files, and one feature test module. The edits are applied here
   to rebuild COMPLETE files, so :class:`CandidateFiles` (full contents) is unchanged and the
   sandbox still derives ``solution.patch`` with ``git diff`` (ADR-04). Whole-file output was
   dropped because it truncated large modules (``src/click/core.py``) into SyntaxErrors;
2. blocking host-side guards - parsing only, generated code is never imported or executed
   here: edit application (unique exact match), truncation, file scope, syntax, patch
   deny-list and size, test structure, network/sleep ban, anti-weakening;
3. Stage 1 in the sandbox via ``sandbox_precheck.verify_in_worktree`` (Mrityunjay): fast mode
   first, then the full suite. Failures are fed back with the failing test names and their
   tracebacks parsed from the sandbox's ``pytest.log``;
4. instruction finalisation: section/leak/spec-test issues concern ``instruction.md`` only, so
   they do not discard a working implementation. After Stage 1 passes, the instruction alone is
   revised (``prompts/revise_instruction_v1.md``, up to ``MAX_INSTRUCTION_REVISIONS`` times);
   the task is accepted only once there are no issues left AND the package gate
   (``harbor_writer.write_task_package`` dry run, Abhishek) passes.

``solution_patch`` and ``fail_to_pass`` always come from the sandbox's :class:`PrecheckResult`,
never from the LLM. When generations are exhausted, :class:`PrecheckFailed` is raised.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import json
import logging
import re
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from task_factory import harbor_writer, repo_analyzer, sandbox_precheck
from task_factory.config import get_settings
from task_factory.errors import (
    GuardViolation,
    LLMResponseInvalid,
    PrecheckFailed,
    ScopeViolation,
)
from task_factory.llm_client import LLMClient, load_prompt, render_template
from task_factory.schemas import (
    BaselineResult,
    CandidateFiles,
    FeatureBlueprint,
    PrecheckResult,
    RepoSnapshot,
    SynthesizedTask,
)
from task_factory.variation_engine import feature_test_filename

logger = logging.getLogger("task_factory.synthesizer")

PROMPT_NAME = "synthesize_v3"
REVISE_PROMPT_NAME = "revise_instruction_v1"
PURPOSE = "synthesize"
REVISE_PURPOSE = "revise_instruction"
MAX_SOURCE_FILES = 3
MAX_EDITS = 20
MAX_INSTRUCTION_REVISIONS = 2
MIN_TESTS, MAX_TESTS = harbor_writer.F2P_MIN, harbor_writer.F2P_MAX
MAX_FEEDBACK_CHARS = 8000
MAX_PREVIOUS_DIFF_CHARS = 12000
MAX_FAILURE_DETAIL_CHARS = 1500
MAX_FAILURE_DETAILS_TOTAL = 5000
TRUNCATION_MIN_RATIO = 0.6  # a new file smaller than 60% of the original looks truncated
TRUNCATION_MIN_SIZE = 2000  # only judge files big enough for the ratio to be meaningful
EXCERPT_MIN_LINES = 500  # larger files are sent as exact excerpts around the target symbols
EXCERPT_CONTEXT = 3
HEADER_MAX_LINES = 60
CLASS_HEADER_MAX_LINES = 40
INIT_MAX_LINES = 80
MAX_OUTLINE_ENTRIES = 150
_MIN_LITERAL_LEN = 3
_DATA_TAGS = ("repository_data", "previous_attempt")
_TEST_DENY = tuple(
    (label, re.compile(rx)) for label, rx in (
        ("socket", r"\bsocket\b"), ("requests", r"\brequests\b"), ("urllib", r"\burllib\b"),
        ("http.client", r"\bhttp\.client\b"), ("subprocess", r"\bsubprocess\b"),
        ("os.system", r"\bos\.system\b"), ("time.sleep", r"\bsleep\s*\("),
        ("conftest", r"conftest"), ("/logs", r"/logs"),
    )
)
_PYTEST_SECTION_RE = re.compile(r"^_{3,} (.+?) _{3,}$", re.MULTILINE)
_PYTEST_END_RE = re.compile(r"^={3,} .*(short test summary info|passed|failed|error)",
                            re.MULTILINE)
_WORD_RE = re.compile(r"[A-Za-z0-9]+")

Emit = Callable[[str, str], None]


class SourceEdit(BaseModel):
    """One search/replace edit (``search`` must match exactly one location)."""

    path: str
    search: str
    replace: str


class SynthesisResponse(BaseModel):
    """Structured output of one synthesis generation (internal)."""

    instruction_md: str
    edits: list[SourceEdit] = Field(min_length=1)
    feature_test_code: str


class InstructionRevision(BaseModel):
    """Structured output of an instruction-only revision (internal)."""

    instruction_md: str


@dataclass(frozen=True)
class FeatureTestStrength:
    tests: int
    asserts: int


@dataclass
class _Context:
    """Per-task constants shared by the generation loop."""

    blueprint: FeatureBlueprint
    snapshot: RepoSnapshot
    baseline: BaselineResult
    llm: LLMClient
    emit: Emit
    test_filename: str
    originals: dict[str, str]
    base_names: set[str]
    importable: set[str]
    click_source: str
    blueprint_text: str


# ---------------------------------------------------------------------- public API
def synthesize_task(blueprint: FeatureBlueprint, snapshot: RepoSnapshot,
                    baseline: BaselineResult, llm: LLMClient, emit: Emit) -> SynthesizedTask:
    """Synthesize one task and prove it in the Stage 1 sandbox.

    ``emit(level, message)``: level is ``info`` | ``warn`` | ``error`` (pipeline wraps it into
    a ``RunEvent``). Raises :class:`PrecheckFailed` when all generations fail,
    :class:`ScopeViolation` for a blueprint whose target files are not in the snapshot, and
    propagates run-level errors (``LLMError`` from the provider, ``SandboxError``).
    """
    emit = _single_line(emit)  # RunEvent messages are rendered as one log line in the UI
    originals = load_originals(snapshot, blueprint)
    ctx = _Context(
        blueprint=blueprint, snapshot=snapshot, baseline=baseline, llm=llm, emit=emit,
        test_filename=feature_test_filename(blueprint.task_id), originals=originals,
        base_names=defined_names(originals.values()), importable=_importable_names(snapshot),
        click_source=_click_source_text(snapshot),
        blueprint_text=_neutralize(json.dumps(blueprint.model_dump(mode="json"), indent=2)),
    )
    max_generations = 1 + int(get_settings().max_repair_attempts)
    system, user_template = load_prompt(PROMPT_NAME)
    sources_text = _render_sources(originals, blueprint.target_symbols)

    attempts: list[PrecheckResult] = []
    feedback = ""
    previous: tuple[SynthesisResponse, dict[str, str]] | None = None
    floor: FeatureTestStrength | None = None
    f2p_floor = 0
    stage1_no = 0
    problems: list[str] = []
    proven_edits: list[SourceEdit] | None = None

    for generation in range(1, max_generations + 1):
        emit("info", f"generation {generation}/{max_generations}")
        user = render_template(user_template, {
            "blueprint": ctx.blueprint_text,
            "feature_test_filename": ctx.test_filename,
            "source_files": sources_text,
            "feedback": _feedback_block(previous, originals, feedback),
        })
        try:
            response = llm.complete_json(system=system, user=user, schema=SynthesisResponse,
                                         purpose=PURPOSE)
        except LLMResponseInvalid as exc:
            problems = [f"the reply was not valid JSON for the schema: {exc}"]
            feedback, previous = _join(problems), None
            emit("warn", "LLM reply invalid; regenerating")
            continue

        active_edits = response.edits
        candidate, problems, new_names = check_candidate(
            response, snapshot, originals, ctx.test_filename, ctx.base_names, ctx.importable,
            floor)
        if candidate is None and proven_edits is not None and response.edits != proven_edits:
            fallback_resp = response.model_copy(update={"edits": proven_edits})
            fb_cand, fb_probs, fb_names = check_candidate(
                fallback_resp, snapshot, originals, ctx.test_filename, ctx.base_names,
                ctx.importable, floor)
            if fb_cand is not None:
                candidate, problems, new_names = fb_cand, fb_probs, fb_names
                active_edits = proven_edits
                emit("info", f"generation {generation}: kept proven Oracle-passing edits while "
                             "retrying repaired tests")
        if candidate is None:
            emit("warn", f"host guards rejected generation {generation}: {problems[0][:200]}")
            files = apply_edits(response.edits, snapshot, originals)[0]
            feedback, previous = _join(problems), (response, files)
            continue
        files = candidate.source_files
        # Instruction-only issues are reported to the model but never discard working code.
        early_issues = instruction_issues(response.instruction_md, candidate.feature_test_code,
                                          new_names, ctx.click_source)

        result: PrecheckResult | None = None
        for full_suite in (False, True):
            stage1_no += 1
            emit("info", f"Stage 1 attempt {stage1_no} ({'full' if full_suite else 'fast'})")
            result = run_stage1(blueprint.task_id, stage1_no, candidate, baseline,
                                full_suite=full_suite)
            attempts.append(result)
            if not stage1_passed(result):
                break
        assert result is not None
        if result.oracle_passed and (
            result.base_summary is None or not result.base_summary.p2p_not_passed
        ):
            proven_edits = list(active_edits)
        effective, valid_f2p = _effective_strength(candidate.feature_test_code, result)
        floor = effective if floor is None else FeatureTestStrength(
            max(floor.tests, effective.tests), max(floor.asserts, effective.asserts))
        if result.fail_to_pass and len(result.fail_to_pass) < f2p_floor:
            problems = [f"weakened tests: {len(result.fail_to_pass)} collected feature tests "
                        f"< {f2p_floor} in an earlier attempt; restore the removed tests"]
            feedback, previous = _join(problems + early_issues), (response, files)
            emit("warn", problems[0])
            continue
        f2p_floor = max(f2p_floor, valid_f2p)
        if not stage1_passed(result):
            problems = [stage1_feedback(result)]
            feedback, previous = _join(problems + early_issues), (response, files)
            emit("warn", f"Stage 1 failed on attempt {result.attempt}; repairing")
            continue

        task, problems = _finalize(ctx, response.instruction_md, candidate, result, attempts,
                                   new_names, repair_attempts=generation - 1)
        if task is not None:
            emit("info", f"Stage 1 passed after {generation} generation(s) "
                         f"({len(task.fail_to_pass)} feature tests)")
            return task
        feedback, previous = _join(problems), (response, files)
        emit("warn", f"instruction/package guards still failing after revisions: "
                     f"{problems[0][:200]}")

    emit("error", f"giving up after {max_generations} generation(s)")
    raise PrecheckFailed(f"{blueprint.task_id}: no candidate passed Stage 1 and the package "
                         f"guards after {max_generations} generation(s)",
                         issues=[p[:1500] for p in problems])


MAX_EVENT_MESSAGE_CHARS = 500


def _single_line(emit: Emit) -> Emit:
    """Collapse whitespace/newlines and cap length (full details stay in the LLM feedback and
    the sandbox's ``precheck.json``)."""
    def wrapped(level: str, message: str) -> None:
        emit(level, " ".join(str(message).split())[:MAX_EVENT_MESSAGE_CHARS])
    return wrapped


def run_stage1(task_id: str, attempt: int, candidate: CandidateFiles, baseline: BaselineResult,
               *, full_suite: bool) -> PrecheckResult:
    """Indirection over Mrityunjay's sandbox (single seam for unit tests)."""
    return sandbox_precheck.verify_in_worktree(task_id, attempt, candidate, baseline,
                                               full_suite=full_suite)


def stage1_passed(result: PrecheckResult) -> bool:
    return result.patch_applies and result.base_feature_failed and result.oracle_passed


def package_gate(task: SynthesizedTask, base_commit: str) -> list[str]:
    """Dry-run ``harbor_writer.write_task_package`` in a temp dir; return its guard issues."""
    with tempfile.TemporaryDirectory(prefix="synth-gate-") as tmp:
        try:
            harbor_writer.write_task_package(task, Path(tmp), base_commit=base_commit)
        except GuardViolation as exc:
            return [f"{type(exc).__name__}: {exc}"]
    return []


# ---------------------------------------------------------------------- instruction finalisation
def instruction_issues(instruction: str, test_code: str, new_names: set[str],
                       click_source: str = "") -> list[str]:
    """Everything wrong with ``instruction.md`` alone (sections, leaks, spec-test gaps)."""
    instruction = harbor_writer.normalize_lf(instruction)
    return (instruction_problems(instruction, test_code)
            + spec_test_problems(instruction, test_code, new_names, click_source))


def _finalize(ctx: _Context, instruction: str, candidate: CandidateFiles,
              result: PrecheckResult, attempts: list[PrecheckResult], new_names: set[str], *,
              repair_attempts: int) -> tuple[SynthesizedTask | None, list[str]]:
    """Revise the instruction (code and tests stay as proven) until all guards pass."""
    instruction = harbor_writer.normalize_lf(instruction).strip() + "\n"
    issues: list[str] = []
    for revision in range(MAX_INSTRUCTION_REVISIONS + 1):
        issues = instruction_issues(instruction, candidate.feature_test_code, new_names,
                                    ctx.click_source)
        if not issues:
            task = SynthesizedTask(
                blueprint=ctx.blueprint,
                instruction_md=instruction,
                solution_patch=result.solution_patch,
                feature_test_filename=ctx.test_filename,
                feature_test_code=candidate.feature_test_code,
                fail_to_pass=sorted(result.fail_to_pass),
                pass_to_pass=sorted(set(ctx.baseline.pass_to_pass)),
                repair_attempts=repair_attempts,
                attempts=list(attempts),
            )
            issues = package_gate(task, ctx.snapshot.base_commit)
            if not issues:
                return task, []
        if revision == MAX_INSTRUCTION_REVISIONS:
            break
        ctx.emit("info", f"revising instruction only ({len(issues)} issue(s)): "
                         f"{issues[0][:160]}")
        instruction = _revise_instruction(ctx, instruction, issues, candidate.feature_test_code,
                                          result.solution_patch)
    return None, issues


def _revise_instruction(ctx: _Context, instruction: str, issues: list[str], test_code: str,
                        solution_patch: str) -> str:
    system, user_template = load_prompt(REVISE_PROMPT_NAME)
    user = render_template(user_template, {
        "blueprint": ctx.blueprint_text,
        "instruction": _neutralize(instruction),
        "issues": _neutralize(_join(issues)[:MAX_FEEDBACK_CHARS]),
        "feature_test_code": _neutralize(test_code),
        "solution_diff": _neutralize(solution_patch[:MAX_PREVIOUS_DIFF_CHARS]),
    })
    try:
        revised = ctx.llm.complete_json(system=system, user=user, schema=InstructionRevision,
                                        purpose=REVISE_PURPOSE)
    except LLMResponseInvalid:
        ctx.emit("warn", "instruction revision reply invalid; keeping the previous instruction")
        return instruction
    return harbor_writer.normalize_lf(revised.instruction_md).strip() + "\n"


# ---------------------------------------------------------------------- inputs
def load_originals(snapshot: RepoSnapshot, blueprint: FeatureBlueprint) -> dict[str, str]:
    """Exact base content of the blueprint's target files (LF-normalised)."""
    mirror = Path(snapshot.mirror_path)
    originals: dict[str, str] = {}
    for rel in blueprint.target_files:
        if rel not in snapshot.source_files:
            raise ScopeViolation(f"{blueprint.task_id}: target file {rel!r} is not a source file "
                                 "at base_commit")
        try:
            originals[rel] = harbor_writer.normalize_lf((mirror / rel).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise ScopeViolation(f"{blueprint.task_id}: cannot read {rel}: {exc}") from None
    return originals


def _importable_names(snapshot: RepoSnapshot) -> set[str]:
    names = {"click", "pytest"}
    for sym in snapshot.symbols:
        names.update(sym.qualname.split("."))
    return names


def _click_source_text(snapshot: RepoSnapshot) -> str:
    """All ``src/click`` sources at base (to recognise strings click already prints)."""
    parts = [_read_base(snapshot, rel) for rel in snapshot.source_files]
    return "\n".join(p for p in parts if p)


def _read_base(snapshot: RepoSnapshot, rel: str) -> str:
    try:
        return harbor_writer.normalize_lf(
            (Path(snapshot.mirror_path) / rel).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ""


# ---------------------------------------------------------------------- search/replace edits
def apply_edits(edits: Sequence[SourceEdit], snapshot: RepoSnapshot,
                originals: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Apply edits in order to the base files; returns ``(full new files, problems)``.

    Each ``search`` must match exactly one location of the file as changed by the previous
    edits. An exact match is required; if none exists, a match that ignores trailing
    whitespace on each line is accepted when it is unique.
    """
    files: dict[str, str] = {}
    problems: list[str] = []
    if len(edits) > MAX_EDITS:
        problems.append(f"return at most {MAX_EDITS} edits, got {len(edits)}")
    for number, edit in enumerate(edits[:MAX_EDITS], start=1):
        path = edit.path.strip()
        label = f"edit {number} ({path})"
        if path not in snapshot.source_files:
            problems.append(f"{label}: not an existing file under src/click/; only edit the files "
                            "shown")
            continue
        if path not in files:
            files[path] = originals.get(path) or _read_base(snapshot, path)
        search = harbor_writer.normalize_lf(edit.search)
        replace = harbor_writer.normalize_lf(edit.replace)
        if not search.strip():
            problems.append(f"{label}: empty search text")
            continue
        content = files[path]
        count = content.count(search)
        if count == 1:
            files[path] = content.replace(search, replace, 1)
            continue
        if count > 1:
            hints = _duplicate_hints(content, search, loose=False)
            problems.append(f"{label}: search text matches {count} locations; include more "
                            f"surrounding lines so it matches exactly one.{hints}")
            continue
        loose = _loose_replace(content, search, replace)
        if isinstance(loose, str):
            files[path] = loose
        elif loose > 1:
            hints = _duplicate_hints(content, search, loose=True)
            problems.append(f"{label}: search text matches {loose} locations; include more "
                            f"surrounding lines so it matches exactly one.{hints}")
        else:
            problems.append(f"{label}: search text not found. {_closest_hint(content, search)} "
                            "Copy the search text exactly from the file shown (indentation "
                            "included), without '...' abbreviations.")
    return files, problems


def _loose_replace(content: str, search: str, replace: str) -> str | int:
    """Unique match ignoring trailing whitespace per line -> new content, else match count."""
    lines = content.splitlines(keepends=True)
    wanted = [line.rstrip() for line in search.strip("\n").split("\n")]
    if not wanted:
        return 0
    stripped = [line.rstrip() for line in lines]
    size = len(wanted)
    hits = [i for i in range(len(lines) - size + 1) if stripped[i:i + size] == wanted]
    if len(hits) != 1:
        return len(hits)
    start = hits[0]
    block = "".join(lines[start:start + size])
    new_block = replace.strip("\n") + ("\n" if block.endswith("\n") else "")
    return "".join(lines[:start]) + new_block + "".join(lines[start + size:])


def _duplicate_hints(content: str, search: str, *, loose: bool = False) -> str:
    """Line numbers and short context snippets for duplicate search matches (up to 3)."""
    lines = content.split("\n")
    block_len = max(1, len(search.strip("\n").split("\n")))
    starts: list[int] = []
    if loose:
        wanted = [line.rstrip() for line in search.strip("\n").split("\n")]
        stripped = [line.rstrip() for line in lines]
        starts = [i for i in range(len(lines) - len(wanted) + 1)
                  if stripped[i:i + len(wanted)] == wanted]
    else:
        pos = 0
        while len(starts) < 3:
            idx = content.find(search, pos)
            if idx < 0:
                break
            starts.append(content[:idx].count("\n"))
            pos = idx + max(1, len(search))
    if not starts:
        return ""
    snippets: list[str] = []
    for start in starts[:3]:
        lo = max(0, start - 2)
        hi = min(len(lines), start + block_len + 2)
        excerpt = "\n".join(f"  {ln + 1}: {lines[ln]}" for ln in range(lo, hi))
        snippets.append(f"Match around line {start + 1}:\n{excerpt}")
    return "\n" + "\n".join(snippets)


def _closest_hint(content: str, search: str) -> str:
    first = next((line.strip() for line in search.split("\n") if line.strip()), "")
    if not first:
        return ""
    lines = content.split("\n")
    indexed = [(i, line.strip()) for i, line in enumerate(lines) if line.strip()]
    close = difflib.get_close_matches(first, [s for _, s in indexed], n=1, cutoff=0.6)
    hint = f"First search line {first[:100]!r}"
    if not close:
        return f"{hint}."
    match_idx = next(i for i, s in indexed if s == close[0])
    lo, hi = max(0, match_idx - 2), min(len(lines), match_idx + 3)
    window = "\n".join(lines[lo:hi])
    return f"{hint}; closest line in the file: {close[0][:100]!r}. Base context:\n{window}"


def truncation_problems(path: str, original: str, new: str,
                        edits: Sequence[SourceEdit]) -> list[str]:
    """Flag a rebuilt file that lost most of its size or its original ending."""
    problems: list[str] = []
    if len(original) >= TRUNCATION_MIN_SIZE and len(new) < TRUNCATION_MIN_RATIO * len(original):
        problems.append(f"{path}: the edited file is {len(new) * 100 // len(original)}% of the "
                        "original size and looks truncated; only replace the lines you change")
    tail = next((line.strip() for line in reversed(original.split("\n")) if line.strip()), "")
    searched = any(tail and tail in e.search for e in edits if e.path.strip() == path)
    if tail and not searched and tail not in new:
        problems.append(f"{path}: the end of the original file ({tail[:80]!r}) is missing; the "
                        "edit looks truncated")
    return problems


# ---------------------------------------------------------------------- host-side guards
def check_candidate(response: SynthesisResponse, snapshot: RepoSnapshot,
                    originals: dict[str, str], test_filename: str, base_names: set[str],
                    importable: set[str], floor: FeatureTestStrength | None,
                    ) -> tuple[CandidateFiles | None, list[str], set[str]]:
    """Blocking structural guards (never executes code).

    Returns ``(candidate, problems, new_public_names)``; ``candidate`` is ``None`` when any
    problem was found. Instruction-only issues are checked separately (``instruction_issues``).
    """
    files, problems = apply_edits(response.edits, snapshot, originals)
    if len(files) > MAX_SOURCE_FILES:
        problems.append(f"edit at most {MAX_SOURCE_FILES} source files, got {len(files)}")
    base_of = {p: originals.get(p) or _read_base(snapshot, p) for p in files}
    changed = {p: c for p, c in files.items() if c != base_of[p]}
    if files and not changed and not problems:
        problems.append("the edits do not change any source file")
    for path, content in changed.items():
        problems.extend(truncation_problems(path, base_of[path], content, response.edits))
        problems.extend(_syntax_problem(content, path))
    added, changed_lines = _added_lines(base_of, changed)
    if changed_lines > harbor_writer.MAX_PATCH_CHANGED_LINES:
        problems.append(f"the change has {changed_lines} changed lines > "
                        f"{harbor_writer.MAX_PATCH_CHANGED_LINES}; keep it minimal")
    for label, rx in harbor_writer.PATCH_DENY_PATTERNS:
        if any(rx.search(line) for line in added):
            problems.append(f"implementation adds forbidden token {label!r}")

    test_code = harbor_writer.normalize_lf(response.feature_test_code)
    test_problems = _syntax_problem(test_code, test_filename)
    problems.extend(test_problems)
    if not test_problems:
        problems.extend(_test_problems(test_code, importable, floor))

    new_names = defined_names(changed.values()) - base_names
    if problems:
        return None, problems, new_names
    return CandidateFiles(source_files=changed, feature_test_filename=test_filename,
                          feature_test_code=test_code), [], new_names


def _syntax_problem(code: str, label: str) -> list[str]:
    try:
        ast.parse(code, filename=label)  # parsing only; never executed on the host
    except SyntaxError as exc:
        msg = f"{label}: SyntaxError: {exc.msg} (line {exc.lineno})"
        if exc.lineno:
            lines = code.splitlines()
            lo = max(0, exc.lineno - 5)
            hi = min(len(lines), exc.lineno + 3)
            snippet = "\n".join(f"  {n + 1:>4} | {lines[n]}" for n in range(lo, hi))
            if snippet:
                msg += f"\nLines around error:\n{snippet}"
        return [msg]
    except ValueError as exc:
        return [f"{label}: cannot be parsed: {exc}"]
    return []


def _added_lines(base_of: dict[str, str], changed: dict[str, str]) -> tuple[list[str], int]:
    added: list[str] = []
    count = 0
    for path, new in changed.items():
        for line in difflib.unified_diff(base_of[path].splitlines(), new.splitlines(),
                                         lineterm="", n=0):
            if line.startswith(("+++", "---", "@@")):
                continue
            if line.startswith("+"):
                added.append(line[1:])
                count += 1
            elif line.startswith("-"):
                count += 1
    return added, count


def _count_asserts(node: ast.AST) -> int:
    """Count ``assert`` statements and ``pytest.raises`` calls inside an AST subtree."""
    return (sum(1 for n in ast.walk(node) if isinstance(n, ast.Assert))
            + sum(1 for n in ast.walk(node) if isinstance(n, ast.Call) and _is_raises(n)))


def measure_strength(test_code: str) -> FeatureTestStrength:
    """Number of top-level test functions and assertions (``assert`` + ``pytest.raises``)."""
    tree = ast.parse(test_code)
    tests = sum(1 for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name.startswith("test"))
    return FeatureTestStrength(tests, _count_asserts(tree))


def _effective_strength(test_code: str, result: PrecheckResult) -> tuple[FeatureTestStrength, int]:
    """Strength floor excluding tests that passed on base (never tested the feature)."""
    full = measure_strength(test_code)
    total_f2p = len(result.fail_to_pass)
    if result.base_summary is None or result.base_feature_failed:
        return full, total_f2p
    not_failing = {_test_name(n).split("::")[-1]
                   for n in (set(result.fail_to_pass) - set(result.base_summary.f2p_not_passed))}
    if not not_failing:
        return full, total_f2p
    tree = ast.parse(test_code)
    kept = [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name.startswith("test") and n.name not in not_failing]
    valid_asserts = sum(_count_asserts(fn) for fn in kept)
    valid_f2p = max(0, total_f2p - len(not_failing))
    return FeatureTestStrength(len(kept), valid_asserts), valid_f2p


_BUILTINS = frozenset(dir(builtins)) | {"__name__", "__file__", "__doc__", "__package__",
                                          "__spec__"}


def _target_names(target: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}


def _param_names(args: ast.arguments) -> set[str]:
    names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _scope_bindings(stmts: Sequence[ast.stmt]) -> set[str]:
    """Names bound directly in ``stmts`` without crossing into nested def/class bodies."""
    bound: set[str] = set()
    stack: list[ast.AST] = list(stmts)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif isinstance(node, ast.NamedExpr):
            bound.add(node.target.id)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        stack.extend(ast.iter_child_nodes(node))
    return bound


def _undefined_names(tree: ast.Module) -> list[str]:
    """Free variable loads guaranteed to raise NameError (e.g. missing ``import click``)."""
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
           for n in ast.walk(tree)):
        return []
    module_scope = _BUILTINS | _scope_bindings(tree.body)
    missing: list[str] = []

    def visit(node: ast.AST, scope: set[str], fn_outer: set[str]) -> None:
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id not in scope and node.id not in missing:
                missing.append(node.id)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                visit(dec, scope, fn_outer)
            for d in (*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)):
                visit(d, scope, fn_outer)
            inner = fn_outer | _param_names(node.args) | _scope_bindings(node.body)
            for stmt in node.body:
                visit(stmt, inner, inner)
            return
        if isinstance(node, ast.ClassDef):
            for item in (*node.decorator_list, *node.bases, *node.keywords):
                visit(item, scope, fn_outer)
            cls_scope = scope | _scope_bindings(node.body)
            for stmt in node.body:
                visit(stmt, cls_scope, fn_outer)
            return
        if isinstance(node, ast.Lambda):
            for d in (*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)):
                visit(d, scope, fn_outer)
            inner = fn_outer | _param_names(node.args)
            visit(node.body, inner, inner)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            comp = set(scope)
            for gen in node.generators:
                visit(gen.iter, comp, fn_outer)
                comp.update(_target_names(gen.target))
                for cond in gen.ifs:
                    visit(cond, comp, fn_outer)
            elts = (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,)
            for elt in elts:
                visit(elt, comp, fn_outer)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, scope, fn_outer)

    for stmt in tree.body:
        visit(stmt, module_scope, module_scope)
    return missing


def _test_problems(test_code: str, importable: set[str],
                   floor: FeatureTestStrength | None) -> list[str]:
    problems: list[str] = []
    tree = ast.parse(test_code)
    strength = measure_strength(test_code)
    if not MIN_TESTS <= strength.tests <= MAX_TESTS:
        problems.append(f"write {MIN_TESTS}-{MAX_TESTS} top-level test functions, got "
                        f"{strength.tests}")
    if strength.asserts < strength.tests:
        problems.append("every test function needs at least one assertion")
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "click":
            new = [a.name for a in node.names if a.name not in importable]
            if new:
                problems.append(f"module-level import of new name(s) {new}; import new symbols "
                                "inside each test function")
    missing = _undefined_names(tree)
    if missing:
        problems.append(
            f"undefined name(s) {missing} in feature tests (would raise NameError); add "
            "top-level 'import click' / 'import pytest' or import symbols inside each test"
        )
    for label, rx in _TEST_DENY:
        if rx.search(test_code):
            problems.append(f"feature tests must not use {label!r}")
    if floor is not None and (strength.tests < floor.tests or strength.asserts < floor.asserts):
        problems.append(
            f"weakened tests: {strength.tests} tests / {strength.asserts} assertions, but an "
            f"earlier attempt had {floor.tests} / {floor.asserts}; never remove tests or "
            "assertions - fix the implementation, or correct a wrong assertion instead")
    return problems


def instruction_problems(instruction: str, test_code: str = "") -> list[str]:
    """Required sections and leak tokens (same tables as ``harbor_writer.validate_package``)."""
    problems: list[str] = []
    headings = [m.group(1).strip().lower()
                for m in re.finditer(r"^#{1,6}\s+(.+?)\s*#*\s*$", instruction, re.MULTILINE)]
    for section, aliases in harbor_writer.INSTRUCTION_SECTIONS.items():
        if not any(h.startswith(alias) for h in headings for alias in aliases):
            problems.append(f"instruction is missing the section heading '## {section}'")
    lowered = instruction.lower()
    for token in harbor_writer.INSTRUCTION_BANNED_TOKENS:
        if token in lowered:
            problems.append(f"instruction leaks the banned token {token!r}")
    if test_code:
        for name in _test_function_names(test_code):
            if re.search(rf"\b{re.escape(name)}\b", instruction):
                problems.append(f"instruction mentions the test function name {name!r}")
    return problems


# ---------------------------------------------------------------------- spec-test consistency
def defined_names(sources: Iterable[str]) -> set[str]:
    """Public names a module defines: defs/classes, their parameters, ``self.x`` attributes."""
    names: set[str] = set()
    for code in sources:
        try:
            tree = ast.parse(code)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
                if not isinstance(node, ast.ClassDef):
                    args = node.args
                    names.update(a.arg for a in (*args.posonlyargs, *args.args,
                                                 *args.kwonlyargs))
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
                names.add(node.attr)
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and re.fullmatch(r"--[a-z0-9][a-z0-9-]*", node.value)):
                names.add(node.value)
    return {n for n in names if not n.startswith("_") and n not in ("self", "cls")}


def _test_identifiers(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, ast.alias):
            found.add(node.asname or node.name.split(".")[-1])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(re.findall(r"--[a-z0-9][a-z0-9-]*", node.value))
    return found


def _is_raises(node: ast.Call) -> bool:
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr == "raises"
            and isinstance(func.value, ast.Name) and func.value.id == "pytest")


_REGEX_META = frozenset("()|[]{}^$*+?.")


def _regex_fragments(pattern: str) -> list[str]:
    """Literal runs of a ``match=`` regex: escapes (``\\(``) are literal, metacharacters split.

    ``r"bad \\(value\\).*end"`` -> ``["bad (value)", "end"]``.
    """
    fragments: list[str] = []
    current: list[str] = []
    i = 0
    in_class = False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            if nxt.isalnum():  # \d, \s, \w, \b ... are classes, not literals
                fragments.append("".join(current))
                current = []
            elif not in_class:
                current.append(nxt)
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
            fragments.append("".join(current))
            current = []
        elif ch in _REGEX_META:
            if ch in "*+?{" and current:
                current.pop()  # the quantified char is optional/repeated: not a literal
            fragments.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    fragments.append("".join(current))
    return [f.strip() for f in fragments if len(f.strip()) >= _MIN_LITERAL_LEN]


def _asserted_constants(node: ast.AST, out: list[ast.Constant]) -> None:
    """String constants that an assertion compares against.

    Arguments of calls inside an ``assert`` (``runner.invoke(cli, ["--port", "9090"])``) are
    inputs, not expected values, so they are skipped.
    """
    if isinstance(node, ast.Call):
        _asserted_constants(node.func, out)
        return
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        out.append(node)
        return
    for child in ast.iter_child_nodes(node):
        _asserted_constants(child, out)


def _assert_literal_nodes(tree: ast.AST) -> list[ast.Constant]:
    nodes: list[ast.Constant] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            _asserted_constants(node.test, nodes)
    return nodes


def _meaningful(literal: str) -> str | None:
    stripped = literal.strip()
    if len(stripped) >= _MIN_LITERAL_LEN and re.search(r"[A-Za-z0-9]", stripped):
        return stripped
    return None


def _match_fragments(node: ast.Call) -> list[str]:
    fragments: list[str] = []
    for kw in node.keywords:
        if kw.arg == "match" and isinstance(kw.value, ast.Constant) \
                and isinstance(kw.value.value, str):
            fragments.extend(_regex_fragments(kw.value.value))
    return fragments


def asserted_literals(test_code: str) -> tuple[list[str], list[str]]:
    """(expected strings in ``assert``s + ``pytest.raises(match=)`` fragments, exception names)."""
    tree = ast.parse(test_code)
    literals = [str(n.value) for n in _assert_literal_nodes(tree)]
    exceptions: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_raises(node):
            if node.args:
                exc = node.args[0]
                for item in (exc.elts if isinstance(exc, ast.Tuple) else [exc]):
                    if isinstance(item, ast.Name):
                        exceptions.append(item.id)
                    elif isinstance(item, ast.Attribute):
                        exceptions.append(item.attr)
            literals.extend(_match_fragments(node))
    meaningful = [m for m in (_meaningful(lit) for lit in literals) if m]
    return list(dict.fromkeys(meaningful)), list(dict.fromkeys(exceptions))


@dataclass
class _TestInputs:
    """String material the test itself supplies (inputs, fixtures, command output templates)."""

    constants: list[str]
    templates: list[re.Pattern[str]]
    tokens: set[str]

    def explains(self, literal: str) -> bool:
        if any(literal in const for const in self.constants):
            return True
        if any(t.search(literal) for t in self.templates):
            return True
        words = [w.lower() for w in _WORD_RE.findall(literal)]
        return bool(words) and all(w in self.tokens for w in words)


def _test_inputs(tree: ast.AST) -> _TestInputs:
    """Constants outside asserted positions plus f-string templates (e.g. ``f"port: {p}"``)."""
    asserted = {id(n) for n in _assert_literal_nodes(tree)}
    constants: list[str] = []
    templates: list[re.Pattern[str]] = []
    tokens: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            literal_parts = [v.value for v in node.values
                             if isinstance(v, ast.Constant) and isinstance(v.value, str)]
            if sum(len(p.strip()) for p in literal_parts) >= _MIN_LITERAL_LEN:
                pattern = "".join(re.escape(v.value) if isinstance(v, ast.Constant) else r".+?"
                                  for v in node.values)
                templates.append(re.compile(pattern.strip()))
        elif isinstance(node, ast.Constant) and id(node) not in asserted:
            if isinstance(node.value, str):
                constants.append(node.value)
                tokens.update(w.lower() for w in _WORD_RE.findall(node.value))
            elif isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                tokens.add(str(node.value).lower())
    return _TestInputs(constants=constants, templates=templates, tokens=tokens)


def spec_test_problems(instruction: str, test_code: str, new_names: set[str],
                       click_source: str = "") -> list[str]:
    """Architecture §11 T4: every REQUIREMENT the tests check must be stated in the instruction.

    Strict (always required verbatim): ``pytest.raises`` exception names, ``match=`` message
    fragments, and new public names/flags the tests use. Context-aware: a plain string asserted
    by the tests is required only if it is not explained by the test itself (an input, fixture
    value or the test's own command-output template) and is not text click already contains at
    the base commit (e.g. ``Usage:``).
    """
    problems: list[str] = []
    flat = " ".join(instruction.split())
    tree = ast.parse(test_code)
    inputs = _test_inputs(tree)

    def stated(text: str) -> bool:
        parts = [" ".join(p.split()) for p in text.split("\n") if p.strip()]
        return all(p in flat or p.replace("\\", "\\\\") in flat for p in parts)

    def known_to_click(text: str) -> bool:
        parts = [p.strip() for p in text.split("\n") if p.strip()]
        return bool(click_source) and all(p in click_source for p in parts)

    soft = [m for m in (_meaningful(str(n.value)) for n in _assert_literal_nodes(tree)) if m]
    for literal in dict.fromkeys(soft):
        if stated(literal) or inputs.explains(literal) or known_to_click(literal):
            continue
        problems.append(f"the tests assert the output {literal[:120]!r}, which the instruction "
                        "does not state verbatim")

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_raises(node):
            for fragment in _match_fragments(node):
                if not stated(fragment):
                    problems.append(f"the tests require the error message {fragment[:120]!r} "
                                    "(pytest.raises match), which the instruction does not "
                                    "state verbatim")
    for exc in asserted_literals(test_code)[1]:
        if not re.search(rf"\b{re.escape(exc)}\b", instruction):
            problems.append(f"the tests expect exception {exc!r}, which the instruction does not "
                            "name")
    used = _test_identifiers(tree)
    for name in sorted(new_names & used):
        pattern = re.escape(name) if name.startswith("--") else rf"\b{re.escape(name)}\b"
        if not re.search(pattern, instruction):
            problems.append(f"the tests use the new public name {name!r}, which the instruction "
                            "does not document")
    return list(dict.fromkeys(problems))


def _test_function_names(test_code: str) -> list[str]:
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return []
    return [n.name for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name.startswith("test_")]


# ---------------------------------------------------------------------- Stage 1 feedback
def stage1_feedback(result: PrecheckResult) -> str:
    """Targeted repair feedback: which run failed, which tests, and their tracebacks."""
    if not result.patch_applies or (result.oracle_summary is None
                                     and result.base_summary is None):
        return result.error_summary or "Stage 1 failed without an error summary"
    log_dir = Path(result.log_dir) if result.log_dir else None
    sections: list[str] = []
    oracle = result.oracle_summary
    if not result.oracle_passed:
        failing = list(oracle.f2p_not_passed) if oracle else []
        regressions = list(oracle.p2p_not_passed) if oracle else []
        errors = f"; {'; '.join(oracle.errors)}" if oracle and oracle.errors else ""
        lines = [f"ORACLE RUN FAILED (original code + your edits; expected reward 1.0, got "
                 f"{oracle.reward if oracle else 'no result'}{errors})."]
        if failing:
            lines.append("Feature tests that FAIL with your implementation: "
                         + ", ".join(_test_name(n) for n in failing)
                         + ". Fix the implementation so they pass; if one of these tests "
                           "asserts behaviour that contradicts the blueprint, correct that "
                           "assertion (do not delete the test).")
        if regressions:
            lines.append("Existing click tests BROKEN by your edits (they must keep passing): "
                         + ", ".join(regressions[:10]))
            if len(regressions) >= 5:
                lines.append("Many existing tests broke: avoid changing default behaviour when "
                             "the new feature is not enabled.")
        lines.append(_failure_details(log_dir / "oracle" / "pytest.log" if log_dir else None,
                                      failing + regressions))
        sections.append("\n".join(line for line in lines if line))
    base = result.base_summary
    if not result.base_feature_failed:
        errors = f"; {'; '.join(base.errors)}" if base and base.errors else ""
        lines = ["BASE RUN FAILED (original code without your edits: every feature test must "
                 f"fail and every existing test must pass{errors})."]
        if result.oracle_passed:
            lines.append("YOUR CODE EDITS ALREADY PASSED 100% OF ORACLE AND REGRESSION TESTS "
                         "(reward 1.0): keep those EXACT SAME edits unchanged and ONLY fix the "
                         "base-passing tests below.")
        if base:
            not_failing = sorted(set(result.fail_to_pass) - set(base.f2p_not_passed))
            if not_failing:
                lines.append("These feature tests PASS on the original code, so they do not test "
                             "the new feature; make each one depend on the new behaviour: "
                             + ", ".join(_test_name(n) for n in not_failing)
                             + " (Option 1: DELETE these base-passing tests if at least 3 other "
                               "feature tests still fail on original click. Option 2: rewrite each "
                               "to require the new feature — e.g. record hook calls like "
                               "called.append(...) and assert called == [expected] on valid "
                               "pass-through cases, or assert the new attribute/default directly — "
                               "never leave a test that only runs unchanged click errors or "
                               "unchanged --help output).")
            if base.p2p_not_passed:
                lines.append("Existing click tests fail on the original code while your test "
                             "module is present (side effects at import time?): "
                             + ", ".join(base.p2p_not_passed[:10]))
        sections.append("\n".join(lines))
    text = "\n\n".join(sections).strip()
    return text or result.error_summary or "Stage 1 failed without an error summary"


def _test_name(node_id: str) -> str:
    return node_id.split("::", 1)[1] if "::" in node_id else node_id


def _error_headline(block: str) -> str:
    """Extract the call line, ``E ...`` assertion/exception lines, and location summary."""
    lines = block.splitlines()
    gt = next((ln.strip() for ln in lines if ln.lstrip().startswith("> ")), "")
    err = [ln.strip() for ln in lines if re.match(r"^\s*E\s+\S", ln)][-2:]
    loc = [ln.strip() for ln in lines if re.match(r"^\S+\.py:\d+:", ln)][-1:]
    parts = [p for p in (gt, *err, *loc) if p]
    return "\n".join(dict.fromkeys(parts))


def _failure_details(log_path: Path | None, node_ids: list[str]) -> str:
    """Per-test failure blocks from pytest's FAILURES section (read-only, host side)."""
    if log_path is None or not node_ids or not log_path.is_file():
        return ""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    blocks: dict[str, str] = {}
    headers = list(_PYTEST_SECTION_RE.finditer(text))
    for i, match in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        stop = _PYTEST_END_RE.search(text, match.end(), end)
        blocks[match.group(1).strip()] = text[match.end():stop.start() if stop else end].strip()
    details: list[str] = []
    total = 0
    for node_id in node_ids:
        key = _test_name(node_id).replace("::", ".")
        block = blocks.get(key)
        if not block:
            continue
        headline = _error_headline(block)
        if len(block) > 400 and headline:
            tail_budget = max(300, MAX_FAILURE_DETAIL_CHARS - len(headline) - 6)
            formatted = f"{headline}\n...\n{block[-tail_budget:]}"
        else:
            formatted = block[-MAX_FAILURE_DETAIL_CHARS:]
        if total + len(formatted) > MAX_FAILURE_DETAILS_TOTAL:
            break
        details.append(f"--- failure of {key} ---\n{formatted}")
        total += len(formatted)
    return "\n".join(details)


# ---------------------------------------------------------------------- prompt rendering
def _neutralize(text: str) -> str:
    for tag in _DATA_TAGS:
        text = text.replace(f"</{tag}>", f"<\\/{tag}>")
    return text


def _render_sources(originals: dict[str, str], target_symbols: Sequence[str] = ()) -> str:
    return "\n\n".join(file_context(path, content, target_symbols)
                       for path, content in originals.items())


def file_context(path: str, content: str, target_symbols: Sequence[str]) -> str:
    """Prompt block for one target file: the whole file, or exact excerpts of a large one.

    Files longer than ``EXCERPT_MIN_LINES`` are reduced to the import header, the full source
    of every target symbol found in the file (with its class header for methods) and an outline
    of the remaining definitions. Excerpts are verbatim, so ``search`` snippets copied from them
    still match; uniqueness is always checked against the complete file (:func:`apply_edits`).
    If no target symbol is found in the file, the whole file is sent.
    """
    text = content.rstrip()
    lines = text.split("\n")
    if len(lines) <= EXCERPT_MIN_LINES:
        return f'<repository_data path="{path}">\n{_neutralize(text)}\n</repository_data>'
    spans = repo_analyzer.symbol_spans(content, path)
    ranges = _target_ranges(spans, target_symbols)
    if not ranges:
        return f'<repository_data path="{path}">\n{_neutralize(text)}\n</repository_data>'
    first_def = min((start for start, _ in spans.values()), default=len(lines) + 1)
    ranges.append((1, min(first_def - 1, HEADER_MAX_LINES)))
    merged = _merge_ranges([(max(1, a - EXCERPT_CONTEXT), min(len(lines), b + EXCERPT_CONTEXT))
                            for a, b in ranges if b >= a])
    shown = set()
    parts = [f'<repository_data path="{path}" excerpt="true">',
             f"[{path} has {len(lines)} lines; only the excerpts below are shown. Each excerpt "
             "starts with a '<<< lines a-b >>>' marker that is NOT part of the file.]"]
    for start, end in merged:
        shown.update(range(start, end + 1))
        parts.append(f"<<< lines {start}-{end} >>>")
        parts.append(_neutralize("\n".join(lines[start - 1:end])))
    outline = [f"  {name} (line {start})" for name, (start, _) in
               sorted(spans.items(), key=lambda item: item[1][0]) if start not in shown]
    if outline:
        parts.append("<<< outline of other definitions (names only, not file text) >>>")
        parts.extend(outline[:MAX_OUTLINE_ENTRIES])
        if len(outline) > MAX_OUTLINE_ENTRIES:
            parts.append(f"  ... ({len(outline) - MAX_OUTLINE_ENTRIES} more)")
    parts.append("</repository_data>")
    return "\n".join(parts)


def _target_ranges(spans: dict[str, tuple[int, int]],
                   target_symbols: Sequence[str]) -> list[tuple[int, int]]:
    """Line ranges of the targets present in this file (+ class header for methods)."""
    ranges: list[tuple[int, int]] = []
    for symbol in target_symbols:
        qual = _resolve_span(spans, symbol)
        if qual is None:
            continue
        start, end = spans[qual]
        ranges.append((start, end))
        parent = qual.rsplit(".", 1)[0]
        if parent in spans:  # a method: show its class signature/docstring/attributes + __init__
            cls_start, cls_end = spans[parent]
            children = [s for q, (s, _) in spans.items() if q.startswith(parent + ".")]
            header_end = min(children, default=cls_end) - 1
            ranges.append((cls_start, min(header_end, cls_start + CLASS_HEADER_MAX_LINES)))
            init_qual = f"{parent}.__init__"
            if init_qual in spans and init_qual != qual:
                init_start, init_end = spans[init_qual]
                ranges.append((init_start, min(init_end, init_start + INIT_MAX_LINES)))
    return ranges


def _resolve_span(spans: dict[str, tuple[int, int]], symbol: str) -> str | None:
    s = symbol.strip().strip("`").removesuffix("()")
    if s in spans:
        return s
    tail = s.removeprefix("click.")
    matches = [q for q in spans if q == tail or q.endswith("." + tail)]
    return matches[0] if len(matches) == 1 else None


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _feedback_block(previous: tuple[SynthesisResponse, dict[str, str]] | None,
                    originals: dict[str, str], feedback: str) -> str:
    if previous is None and not feedback:
        return "(none - this is the first attempt)"
    parts = [f"Problems to fix:\n{_neutralize(feedback[:MAX_FEEDBACK_CHARS])}"]
    if previous is not None:
        response, files = previous
        diff_lines: list[str] = []
        for path, content in files.items():
            diff_lines += difflib.unified_diff(originals.get(path, "").splitlines(),
                                               content.splitlines(), fromfile=f"base/{path}",
                                               tofile=f"previous/{path}", lineterm="")
        diff = "\n".join(diff_lines)[:MAX_PREVIOUS_DIFF_CHARS] or "(no change was applied)"
        parts.append(
            "IMPORTANT: Copy every 'search' snippet verbatim ONLY from <repository_data> "
            "(ORIGINAL base files), NEVER from <previous_attempt>.\n"
            "<previous_attempt>\n"
            f"instruction_md:\n{_neutralize(response.instruction_md)}\n\n"
            "source change made by your previous edits (for reference; return search/replace "
            f"edits against the ORIGINAL files again):\n{_neutralize(diff)}"
            f"\n\nfeature_test_code:\n{_neutralize(response.feature_test_code)}\n"
            "</previous_attempt>")
    return "\n\n".join(parts)


def _join(problems: list[str]) -> str:
    return "\n".join(f"- {p}" for p in problems)


__all__ = [
    "FeatureTestStrength",
    "InstructionRevision",
    "SourceEdit",
    "SynthesisResponse",
    "apply_edits",
    "asserted_literals",
    "check_candidate",
    "defined_names",
    "instruction_issues",
    "instruction_problems",
    "load_originals",
    "measure_strength",
    "package_gate",
    "run_stage1",
    "spec_test_problems",
    "stage1_feedback",
    "stage1_passed",
    "synthesize_task",
    "truncation_problems",
]
