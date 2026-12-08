"""5-axis feature blueprint ideation with scope, novelty, upstream and diversity guards.

Owner: Alok Tiwari. Contract: ``docs/IMPLEMENTATION.md`` §4.4, ``docs/architecture.md`` §4 and §18.

:func:`propose_blueprints` asks the LLM (prompt ``prompts/ideate_v1.md``) for ``count + 2``
proposals spread over the requested axes, turns each into a frozen
:class:`~task_factory.schemas.FeatureBlueprint` (``slug`` -> ``click-NN-<slug>``) and runs the
guards in order:

1. ``schema``    - requested axis, real ``src/click`` files, resolvable target symbols, 3-8
                   acceptance criteria, unique slug.
2. ``scope``     - feature-only (no bug-fix framing), no network/credentials.
3. ``novelty``   - every new public name must not already exist at ``base_commit``.
4. ``upstream``  - not a feature that a newer click release added (``CHANGES.md`` index).
5. ``diversity`` - pairwise ``target_symbols`` Jaccard < 0.3, not the same axis + primary symbol,
                   no shared new public name.

If axes are left uncovered or too few proposals survive, one more round asks only for the
deficit. The result is at most ``count + 2`` accepted blueprints (requested axes covered first;
``pipeline.py`` uses the first ``count`` and keeps the rest as backups) plus every rejection
with its guard and reason. Repository code is only parsed with :mod:`ast`, never executed.
"""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import get_args

from pydantic import BaseModel, Field

from task_factory.errors import ConfigError
from task_factory.llm_client import LLMClient, load_prompt, render_template
from task_factory.schemas import (
    ALL_AXES,
    TASK_ID_MAX_LENGTH,
    AxisSlug,
    Difficulty,
    FeatureBlueprint,
    RejectedBlueprint,
    RepoSnapshot,
)

logger = logging.getLogger("task_factory.variation_engine")

PROMPT_NAME = "ideate_v1"
PURPOSE = "ideate"
TASK_ID_PREFIX = "click-"
SLUG_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
SLUG_MAX_LENGTH = TASK_ID_MAX_LENGTH - len("click-00-")  # 55 -> task_id <= 64 chars
MAX_TASK_NUMBER = 99
MAX_ROUNDS = 2
DIVERSITY_JACCARD_MAX = 0.3  # architecture §18: pairwise target_symbols Jaccard < 0.3
UPSTREAM_TEXT_JACCARD_MAX = 0.5
DESCRIPTION_JACCARD_MAX = 0.6  # two proposals whose title+summary words overlap this much
MIN_CRITERIA, MAX_CRITERIA = 3, 8
MAX_TARGET_FILES = 3
MAX_SYMBOL_INDEX_CHARS = 120_000
MAX_UPSTREAM_CHARS = 40_000
_MIN_NAME_LEN = 3
_DATA_TAGS = ("repository_data", "upstream_changelog", "already_proposed")

# Feature-only guard: bug-fix framing (architecture §18 guard 1). Word-bounded so that
# "prefix", "fixed-width" or "debugging" do not trigger.
_BUGFIX_RE = re.compile(
    r"\bfix(?:es|ing)?\b|\bbug(?:s|fix|fixes)?\b|\bcrash(?:es|ing)?\b|\bregressions?\b"
    r"|\bbroken\b|\bresolves?\s+(?:an?\s+|the\s+)?(?:issue|bug|problem)"
    r"|\bmake\b.{0,60}?\bwork\s+(?:correctly|properly|again)\b",
    re.IGNORECASE,
)
_NETWORK_RE = re.compile(
    r"\bnetwork\b|\binternet\b|\bhttps?://|\bhttp\s+request|\bsockets?\b|\bdownload"
    r"|\bupload|\bapi[\s_-]?keys?\b|\bcredentials?\b|\boauth\b|\bremote\s+server\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-z][a-z0-9_]+")
_STOPWORDS = frozenset(
    "the and for with that this from into when which while will have has are was were been "
    "they them their its also only than then each such more most other some like used uses "
    "using user users click option options command commands value values new now can".split()
)


class BlueprintProposal(BaseModel):
    """One LLM proposal (internal; not a cross-module contract)."""

    slug: str = Field(pattern=SLUG_PATTERN, max_length=SLUG_MAX_LENGTH)
    axis: AxisSlug
    title: str
    summary: str
    target_files: list[str]
    target_symbols: list[str]
    new_public_names: list[str] = Field(default_factory=list)
    difficulty: Difficulty
    acceptance_criteria: list[str]
    non_goals: list[str] = Field(default_factory=list)


class ProposalBatch(BaseModel):
    """Structured output schema of the ideation call."""

    proposals: list[BlueprintProposal] = Field(min_length=1)


# ---------------------------------------------------------------------- name index
def normalize_name(name: str) -> str:
    """``--Envvar-Prefix`` / ``click.core.Option.envvar_prefix`` -> ``envvar_prefix``."""
    cleaned = name.strip().strip("`'\" ").removesuffix("()").lstrip("-")
    leaf = cleaned.rsplit(".", 1)[-1]
    return leaf.replace("-", "_").lower()


@dataclass
class NameIndex:
    """What already exists at ``base_commit`` (built from the snapshot + mirror sources)."""

    qualnames: set[str] = field(default_factory=set)
    existing: set[str] = field(default_factory=set)
    doc_text: str = ""

    @classmethod
    def build(cls, snapshot: RepoSnapshot) -> NameIndex:
        index = cls()
        docs: list[str] = []
        for sym in snapshot.symbols:
            index.qualnames.add(sym.qualname)
            index.existing.add(normalize_name(sym.qualname))
            if sym.doc_head:
                docs.append(sym.doc_head.lower())
            if sym.kind in ("function", "method") and sym.signature:
                index.existing.update(_signature_params(sym.signature))
        mirror = Path(snapshot.mirror_path)
        for rel in snapshot.source_files:
            try:
                source = (mirror / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                logger.warning("novelty index: cannot read %s; using symbol map only", rel)
                continue
            index.existing.update(_source_names(source, rel))
        index.existing.discard("")
        index.doc_text = "\n".join(docs)
        return index

    def resolve(self, symbol: str) -> str | None:
        """Map ``click.Option.__init__`` / ``core.Option`` to a real qualname, if unique."""
        s = symbol.strip().strip("`").removesuffix("()")
        if s in self.qualnames:
            return s
        if f"click.{s}" in self.qualnames:
            return f"click.{s}"
        tail = s.removeprefix("click.")
        matches = sorted(q for q in self.qualnames if q.endswith("." + tail))
        return matches[0] if len(matches) == 1 else None

    def suggest(self, symbol: str) -> str | None:
        """Unique leaf-method fallback when a class prefix was swapped (e.g. make_formatter)."""
        leaf = symbol.strip().strip("`").removesuffix("()").rsplit(".", 1)[-1]
        if not leaf or leaf in ("__init__",):
            return None
        matches = sorted(q for q in self.qualnames if q.endswith("." + leaf))
        return matches[0] if len(matches) == 1 else None

    def suggest_many(self, symbol: str, files: Sequence[str] = (), limit: int = 3) -> list[str]:
        """Candidate qualnames matching ``leaf`` (preferring symbols in the proposal's files)."""
        leaf = symbol.strip().strip("`").removesuffix("()").rsplit(".", 1)[-1]
        if not leaf or leaf == "__init__":
            return []
        prefixes = tuple(
            "click."
            + Path(f).with_suffix("").as_posix().removeprefix("src/click/").replace("/", ".")
            + "."
            for f in files
        )
        matches = sorted(q for q in self.qualnames if q.endswith("." + leaf))
        if prefixes:
            scoped = [q for q in matches if q.startswith(prefixes)]
            if scoped:
                matches = scoped
        return matches[:limit]

    def collisions(self, names: Iterable[str]) -> list[str]:
        hits = []
        for raw in names:
            name = normalize_name(raw)
            if len(name) < _MIN_NAME_LEN:
                continue
            in_docs = "_" in name and re.search(rf"\b{re.escape(name)}\b", self.doc_text)
            if name in self.existing or in_docs:
                hits.append(raw)
        return hits


def _signature_params(signature: str) -> set[str]:
    sig = signature.split(" -> ", 1)[0]
    try:
        func = ast.parse(f"def _f{sig}: pass").body[0]
    except SyntaxError:
        return set()
    assert isinstance(func, ast.FunctionDef)
    args = func.args
    names = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    names += [a.arg for a in (args.vararg, args.kwarg) if a is not None]
    return {n.lower() for n in names if n not in ("self", "cls")}


def _source_names(source: str, rel: str) -> set[str]:
    """Attribute names (``self.x =``), call keywords and ``--flag`` literals of one module."""
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            names.add(node.attr.lower())
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg.lower())
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
              and node.value.startswith("--") and len(node.value) > 2):
            names.add(normalize_name(node.value))
    return names


# ---------------------------------------------------------------------- guards
def _jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _content_words(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if len(w) >= 4 and w not in _STOPWORDS}


def _upstream_tokens(entry: str) -> set[str]:
    tokens = {normalize_name(t) for t in re.findall(r"`([^`]+)`", entry)}
    tokens.update(w for w in _WORD_RE.findall(entry.lower()) if "_" in w)
    return {t for t in tokens if len(t) >= _MIN_NAME_LEN}


@dataclass
class _Accepted:
    blueprint: FeatureBlueprint
    names: set[str]
    words: set[str] = field(default_factory=set)


def _schema_problem(p: BlueprintProposal, axes: Sequence[str], snapshot: RepoSnapshot,
                    resolved: list[str | None], seen_slugs: set[str],
                    index: NameIndex | None = None) -> str | None:
    if p.slug in seen_slugs:
        return f"duplicate slug {p.slug!r}"
    if p.axis not in axes:
        return f"axis {p.axis!r} was not requested (requested: {', '.join(axes)})"
    if not p.title.strip() or not p.summary.strip():
        return "empty title or summary"
    if not 1 <= len(p.target_files) <= MAX_TARGET_FILES:
        return f"expected 1-{MAX_TARGET_FILES} target_files, got {len(p.target_files)}"
    unknown_files = [f for f in p.target_files if f not in snapshot.source_files]
    if unknown_files:
        return f"target_files not in src/click at base_commit: {unknown_files}"
    if not p.target_symbols:
        return "no target_symbols"
    unresolved = [s for s, r in zip(p.target_symbols, resolved, strict=True) if r is None]
    if unresolved:
        hints: list[str] = []
        if index:
            for s in unresolved:
                unique = index.suggest(s)
                if unique:
                    hints.append(unique)
                else:
                    hints.extend(index.suggest_many(s, p.target_files))
        hint_text = f" (did you mean: {', '.join(dict.fromkeys(hints))}?)" if hints else ""
        return f"target_symbols not found in the symbol index: {unresolved}{hint_text}"
    if not MIN_CRITERIA <= len(p.acceptance_criteria) <= MAX_CRITERIA:
        return (f"expected {MIN_CRITERIA}-{MAX_CRITERIA} acceptance_criteria, got "
                f"{len(p.acceptance_criteria)}")
    if not p.non_goals:
        return "no non_goals"
    return None


def _scope_problem(p: BlueprintProposal) -> str | None:
    text = "\n".join([p.title, p.summary, *p.acceptance_criteria])
    bug = _BUGFIX_RE.search(text)
    if bug:
        return f"bug-fix framing is out of scope (found {bug.group(0)!r})"
    net = _NETWORK_RE.search(text)
    if net:
        return f"network/credential requirement is out of scope (found {net.group(0)!r})"
    return None


def _upstream_problem(p: BlueprintProposal, upstream: list[str]) -> str | None:
    names = {normalize_name(n) for n in p.new_public_names}
    names = {n for n in names if len(n) >= _MIN_NAME_LEN}
    words = _content_words(f"{p.title} {p.summary}")
    for entry in upstream:
        hit = names & _upstream_tokens(entry)
        if hit:
            return f"{sorted(hit)} already added upstream: {entry[:200]!r}"
        entry_words = _content_words(entry)
        if len(entry_words) >= 4 and _jaccard(words, entry_words) >= UPSTREAM_TEXT_JACCARD_MAX:
            return f"matches an upstream changelog entry: {entry[:200]!r}"
    return None


def _diversity_problem(bp: FeatureBlueprint, names: set[str], words: set[str],
                       accepted: list[_Accepted]) -> str | None:
    for other in accepted:
        ob = other.blueprint
        text_score = _jaccard(words, other.words)
        if len(words) >= 4 and text_score >= DESCRIPTION_JACCARD_MAX:
            return f"describes nearly the same feature as {ob.task_id} (title/summary " \
                   f"similarity {text_score:.2f} >= {DESCRIPTION_JACCARD_MAX})"
        score = _jaccard(bp.target_symbols, ob.target_symbols)
        if score >= DIVERSITY_JACCARD_MAX:
            return f"target_symbols overlap {ob.task_id} (Jaccard {score:.2f} >= " \
                   f"{DIVERSITY_JACCARD_MAX})"
        if bp.axis == ob.axis and bp.target_symbols[0] == ob.target_symbols[0]:
            return f"same axis and primary symbol {bp.target_symbols[0]} as {ob.task_id}"
        shared = names & other.names
        if shared:
            return f"introduces the same public name(s) {sorted(shared)} as {ob.task_id}"
    return None


# ---------------------------------------------------------------------- prompt rendering
def _neutralize(text: str) -> str:
    for tag in _DATA_TAGS:
        text = text.replace(f"</{tag}>", f"<\\/{tag}>")
    return text


def _axis_plan(axes: Sequence[str], counts: dict[str, int]) -> str:
    return "\n".join(f"- `{axis}`: {counts[axis]} proposal(s)" for axis in axes if counts[axis])


def round_robin_counts(axes: Sequence[str], total: int) -> dict[str, int]:
    counts = dict.fromkeys(axes, 0)
    for i in range(total):
        counts[axes[i % len(axes)]] += 1
    return counts


def compact_signature(signature: str) -> str:
    """``(self, ctx: Context, name: str | None = None) -> None`` -> ``(self, ctx, name=None)``.

    Annotations are dropped and long defaults shortened to ``...`` to save prompt tokens; a
    signature that does not parse is returned truncated.
    """
    if not signature.startswith("("):
        return signature[:80]
    params_text = signature.split(" -> ", 1)[0]
    try:
        func = ast.parse(f"def _f{params_text}: pass").body[0]
    except SyntaxError:
        return signature[:100]
    assert isinstance(func, ast.FunctionDef)
    args = func.args
    out: list[str] = []
    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    for arg, default in zip(positional, defaults, strict=True):
        out.append(arg.arg + _short_default(default))
    if args.vararg:
        out.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        out.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        out.append(arg.arg + _short_default(default))
    if args.kwarg:
        out.append(f"**{args.kwarg.arg}")
    return f"({', '.join(out)})"


def _short_default(node: ast.expr | None) -> str:
    if node is None:
        return ""
    text = ast.unparse(node)
    return f"={text}" if len(text) <= 16 else "=..."


def render_symbol_index(snapshot: RepoSnapshot, limit: int = MAX_SYMBOL_INDEX_CHARS) -> str:
    """Public classes/functions/methods grouped by file; compact, deterministic, size-capped.

    Format: a ``[src/click/core.py -> click.core]`` header per file, then one line per symbol
    without the module prefix (``Context.invoke(self, callback, *args, **kwargs) - doc``).
    ``NameIndex.resolve`` maps such short names back to fully qualified ones.
    """
    module_of = {s.file: s.qualname for s in snapshot.symbols if s.kind == "module"}
    lines: list[str] = []
    current_file = ""
    for sym in sorted(snapshot.symbols, key=lambda s: (s.file, s.lineno, s.qualname)):
        if sym.kind == "module":
            continue
        parts = sym.qualname.split(".")
        private = [p for p in parts[1:] if p.startswith("_") and p != "__init__"]
        if private:
            continue
        module = module_of.get(sym.file, "")
        if sym.file != current_file:
            current_file = sym.file
            lines.append(f"[{sym.file} -> {module}]" if module else f"[{sym.file}]")
        name = sym.qualname.removeprefix(f"{module}.") if module else sym.qualname
        sig = compact_signature(sym.signature) if sym.signature else ""
        doc = f" - {sym.doc_head[:70]}" if sym.doc_head else ""
        lines.append(f"{name}{sig}{doc}")
    out: list[str] = []
    size = 0
    for i, line in enumerate(lines):
        if size + len(line) + 1 > limit:
            out.append(f"... ({len(lines) - i} more symbols omitted)")
            break
        out.append(line)
        size += len(line) + 1
    return _neutralize("\n".join(out)) or "(no public symbols)"


def _render_upstream(upstream: list[str]) -> str:
    out: list[str] = []
    size = 0
    for i, entry in enumerate(upstream):
        line = f"- {entry}"
        if size + len(line) + 1 > MAX_UPSTREAM_CHARS:
            out.append(f"... ({len(upstream) - i} more entries omitted)")
            break
        out.append(line)
        size += len(line) + 1
    return _neutralize("\n".join(out)) or "(none)"


def _render_avoid(accepted: list[_Accepted], rejected: list[RejectedBlueprint]) -> str:
    lines: list[str] = []
    for a in accepted:
        bp = a.blueprint
        slug = bp.task_id.split("-", 2)[2] if bp.task_id.count("-") >= 2 else bp.task_id
        syms = ", ".join(bp.target_symbols)
        lines.append(f"- [accepted] {bp.title} (slug: {slug}; axis: {bp.axis}; "
                     f"used target_symbols: {syms})")
    for r in rejected:
        why = " ".join(r.reason.split())[:180]
        lines.append(f"- [rejected by {r.guard} guard] {r.blueprint.title} (reason: {why})")
    return _neutralize("\n".join(lines)) or "(none)"


# ---------------------------------------------------------------------- public API
def propose_blueprints(snapshot: RepoSnapshot, axes: list[AxisSlug], count: int,
                       llm: LLMClient) -> tuple[list[FeatureBlueprint], list[RejectedBlueprint]]:
    """Propose and guard feature blueprints.

    Returns ``(accepted, rejected)``: at most ``count + 2`` accepted blueprints ordered so the
    requested axes are covered first, and every rejected proposal with its guard and reason.
    Raises :class:`ConfigError` for invalid ``axes``/``count`` and propagates
    :class:`~task_factory.errors.LLMError` from the client.
    """
    valid_axes = set(get_args(AxisSlug)) or set(ALL_AXES)
    requested = list(dict.fromkeys(axes))
    if not requested or any(a not in valid_axes for a in requested):
        raise ConfigError(f"invalid axes {axes!r}")
    if not 1 <= count <= 15:
        raise ConfigError(f"count must be 1-15, got {count}")
    target = count + 2

    index = NameIndex.build(snapshot)
    system, user_template = load_prompt(PROMPT_NAME)
    symbol_index = render_symbol_index(snapshot)
    upstream_text = _render_upstream(snapshot.upstream_features)

    accepted: list[_Accepted] = []
    rejected: list[RejectedBlueprint] = []
    seen_slugs: set[str] = set()
    number = 0

    for round_no in range(1, MAX_ROUNDS + 1):
        counts = _round_counts(requested, target, accepted)
        total = sum(counts.values())
        if total == 0:
            break
        user = render_template(user_template, {
            "total_count": str(total),
            "axis_plan": _axis_plan(requested, counts),
            "symbol_index": symbol_index,
            "upstream_features": upstream_text,
            "avoid_list": _render_avoid(accepted, rejected),
        })
        batch = llm.complete_json(system=system, user=user, schema=ProposalBatch,
                                  purpose=PURPOSE)
        logger.info("ideation round %d: %d proposals for %d requested", round_no,
                    len(batch.proposals), total)
        for proposal in batch.proposals:
            if number >= MAX_TASK_NUMBER:
                logger.warning("task number limit %d reached; ignoring further proposals",
                               MAX_TASK_NUMBER)
                break
            number += 1
            _evaluate(proposal, number, requested, snapshot, index, accepted, rejected,
                      seen_slugs)

    ordered = _order_for_coverage([a.blueprint for a in accepted], requested)
    if len(ordered) > target:
        logger.info("dropping %d surplus accepted blueprints (cap count + 2 = %d)",
                    len(ordered) - target, target)
    result = ordered[:target]
    missing = [a for a in requested if a not in {bp.axis for bp in result}]
    if missing:
        logger.warning("ideation left axes uncovered: %s", ", ".join(missing))
    return result, rejected


def _round_counts(axes: list[str], target: int, accepted: list[_Accepted]) -> dict[str, int]:
    """Round 1: ``target`` spread over the axes. Later rounds: only the deficit."""
    if not accepted:
        return round_robin_counts(axes, target)
    covered = {a.blueprint.axis for a in accepted}
    counts = {axis: (0 if axis in covered else 1) for axis in axes}
    remaining = target - len(accepted) - sum(counts.values())
    for axis, extra in round_robin_counts(axes, max(0, remaining)).items():
        counts[axis] += extra
    return counts


def _evaluate(p: BlueprintProposal, number: int, axes: list[str], snapshot: RepoSnapshot,
              index: NameIndex, accepted: list[_Accepted], rejected: list[RejectedBlueprint],
              seen_slugs: set[str]) -> None:
    resolved = [index.resolve(s) for s in p.target_symbols]
    task_id = f"{TASK_ID_PREFIX}{number:02d}-{p.slug}"
    blueprint = FeatureBlueprint(
        task_id=task_id,
        axis=p.axis,
        title=p.title.strip(),
        summary=p.summary.strip(),
        target_files=list(dict.fromkeys(p.target_files)),
        target_symbols=list(dict.fromkeys(r or s for r, s in zip(resolved, p.target_symbols,
                                                                    strict=True))),
        difficulty=p.difficulty,
        acceptance_criteria=[c.strip() for c in p.acceptance_criteria if c.strip()],
        non_goals=[g.strip() for g in p.non_goals if g.strip()],
    )

    def reject(guard: str, reason: str) -> None:
        logger.info("blueprint %s rejected by %s guard: %s", task_id, guard, reason)
        rejected.append(RejectedBlueprint(blueprint=blueprint, guard=guard, reason=reason))

    problem = _schema_problem(p, axes, snapshot, resolved, seen_slugs, index=index)
    seen_slugs.add(p.slug)
    if problem:
        return reject("schema", problem)
    problem = _scope_problem(p)
    if problem:
        return reject("scope", problem)
    collisions = index.collisions(p.new_public_names)
    if collisions:
        return reject("novelty", f"name(s) already exist at base_commit: {collisions}")
    problem = _upstream_problem(p, snapshot.upstream_features)
    if problem:
        return reject("upstream", problem)
    names = {normalize_name(n) for n in p.new_public_names}
    names = {n for n in names if len(n) >= _MIN_NAME_LEN}
    words = _content_words(f"{p.title} {p.summary}")
    problem = _diversity_problem(blueprint, names, words, accepted)
    if problem:
        return reject("diversity", problem)
    accepted.append(_Accepted(blueprint=blueprint, names=names, words=words))
    return None


def _order_for_coverage(blueprints: list[FeatureBlueprint],
                        axes: list[str]) -> list[FeatureBlueprint]:
    """First accepted blueprint of each requested axis (in axis order), then the rest."""
    first: list[int] = []
    for axis in axes:
        for i, bp in enumerate(blueprints):
            if bp.axis == axis and i not in first:
                first.append(i)
                break
    rest = [i for i in range(len(blueprints)) if i not in first]
    return [blueprints[i] for i in first + rest]


def diversity_report(blueprints: list[FeatureBlueprint]) -> dict:
    """Pairwise diversity of accepted blueprints, for ``validation_evidence/diversity.json``.

    Pure data (JSON-serialisable, deterministic order); persisting it belongs to the evidence
    writer. ``ok`` is true when every pair is below ``DIVERSITY_JACCARD_MAX`` and no two
    blueprints share both axis and primary target symbol.
    """
    pairs = []
    for i, a in enumerate(blueprints):
        for b in blueprints[i + 1:]:
            score = round(_jaccard(a.target_symbols, b.target_symbols), 4)
            same_primary = (a.axis == b.axis and bool(a.target_symbols) and bool(b.target_symbols)
                            and a.target_symbols[0] == b.target_symbols[0])
            pairs.append({"a": a.task_id, "b": b.task_id, "target_symbols_jaccard": score,
                          "same_axis_and_primary_symbol": same_primary,
                          "below_threshold": score < DIVERSITY_JACCARD_MAX and not same_primary})
    axes: dict[str, int] = {}
    for bp in blueprints:
        axes[bp.axis] = axes.get(bp.axis, 0) + 1
    return {
        "threshold": DIVERSITY_JACCARD_MAX,
        "tasks": [bp.task_id for bp in blueprints],
        "axis_counts": dict(sorted(axes.items())),
        "max_jaccard": max((p["target_symbols_jaccard"] for p in pairs), default=0.0),
        "pairs": pairs,
        "ok": all(p["below_threshold"] for p in pairs),
    }


def feature_test_filename(task_id: str) -> str:
    """``click-03-envvar-prefix-map`` -> ``tests/test_feature_envvar_prefix_map.py``."""
    slug = task_id.split("-", 2)[2] if task_id.count("-") >= 2 else task_id
    return f"tests/test_feature_{slug.replace('-', '_')}.py"


__all__ = [
    "BlueprintProposal",
    "NameIndex",
    "ProposalBatch",
    "diversity_report",
    "feature_test_filename",
    "normalize_name",
    "propose_blueprints",
    "render_symbol_index",
    "round_robin_counts",
]
