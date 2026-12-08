"""Repository intelligence for pallets/click at the pinned ``base_commit``.

Owner: Alok Tiwari. Contract: ``docs/IMPLEMENTATION.md`` §4.4, ``docs/architecture.md`` §4.1/§5.

* :func:`ensure_mirror` clones (once) or verifies ``<CACHE_DIR>/click-mirror`` with
  ``core.autocrlf=false`` / ``core.eol=lf`` and leaves it checked out at ``CLICK_BASE_COMMIT``.
* :func:`analyze_repo` verifies the mirror (exact SHA, clean tree) and builds a
  :class:`RepoSnapshot`: an AST symbol map of ``src/click/**/*.py``, the test file index, and
  the upstream ``CHANGES.md`` entries added after the base commit (novelty guard input). The
  upstream side comes from the committed snapshot ``settings.upstream_changes_path``
  (``artifacts/upstream/CHANGES.md``, reproducible offline); the mirror's ``origin`` ref is the
  fallback when that file is unset or missing.

Repository code is only ever *parsed* with :mod:`ast`; it is never imported or executed.
Baseline test collection is not done here (``sandbox_precheck.collect_baseline``, Mrityunjay).
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from task_factory.config import get_settings
from task_factory.errors import ConfigError, RepoStateError
from task_factory.schemas import SHA_PATTERN, RepoSnapshot, SymbolInfo

logger = logging.getLogger("task_factory.repo_analyzer")

MIRROR_DIRNAME = "click-mirror"
UPSTREAM_CACHE_DIRNAME = "upstream_features"
SOURCE_ROOT = "src/click"
TESTS_ROOT = "tests"
CHANGELOG_FILE = "CHANGES.md"  # click >= 8.2 (pinned 8.5.1) uses MyST Markdown
UPSTREAM_REFS = ("refs/remotes/origin/HEAD", "refs/remotes/origin/main")

GIT_TIMEOUT_SEC = 120
GIT_CLONE_TIMEOUT_SEC = 900
_MAX_DOC_HEAD = 200
_UPSTREAM_CACHE_VERSION = 2

_SHA_RE = re.compile(SHA_PATTERN)
_BULLET_RE = re.compile(r"^[-*]\s+(.*\S)\s*$")
# Reference roles carry only tracker links: drop them entirely, both MyST ({pr}`3877`) and RST
# (:pr:`3877`) spellings.
_REFERENCE_ROLES = "issue|pr|ghsa|user|cve|pep"
_REFERENCE_ROLE_RE = re.compile(
    rf"\{{(?:{_REFERENCE_ROLES})\}}`[^`]*`|:(?:{_REFERENCE_ROLES}):`[^`]*`"
)
# Content roles name an API ({attr}`Parameter.spec`, :class:`~click.Option`): keep the name as
# inline code, because the upstream novelty guard matches exactly these names.
_CONTENT_ROLE_RE = re.compile(r"(?:\{[a-z]+\}|:[a-z]+(?::[a-z]+)?:)`~?([^`]*)`")
_OVERLOAD_NAMES = {"overload", "typing.overload", "t.overload", "typing_extensions.overload"}


# ---------------------------------------------------------------------- public API
def ensure_mirror() -> Path:
    """Clone or verify ``<CACHE_DIR>/click-mirror`` and check out ``CLICK_BASE_COMMIT``.

    Raises :class:`ConfigError` for an invalid SHA/URL and :class:`RepoStateError` when the
    mirror cannot be created, is not a standalone git repo, or is dirty at another commit.
    Never discards local modifications.
    """
    settings = get_settings()
    base_commit = _require_sha(str(settings.click_base_commit))
    repo_url = str(settings.click_repo_url).strip()
    if not repo_url or repo_url.startswith("-"):
        raise ConfigError(f"Invalid CLICK_REPO_URL {repo_url!r}")
    cache_dir = Path(settings.cache_dir)
    mirror = cache_dir / MIRROR_DIRNAME

    if not mirror.exists():
        _clone_mirror(repo_url, mirror)
    _require_standalone_repo(mirror)

    head = _head_sha(mirror)
    if head != base_commit:
        dirty = _dirty_entries(mirror)
        if dirty:
            raise RepoStateError(
                f"Mirror {mirror} is at {head[:12]} with local changes ({dirty[0]} ...); "
                f"refusing to check out {base_commit[:12]}. Remove the mirror to re-clone."
            )
        if not _has_commit(mirror, base_commit):
            logger.info("Base commit %s not in mirror; fetching origin", base_commit[:12])
            _git(mirror, "fetch", "--quiet", "--tags", "origin", timeout=GIT_CLONE_TIMEOUT_SEC)
            if not _has_commit(mirror, base_commit):
                raise RepoStateError(f"Base commit {base_commit} not found in {repo_url}")
        _git(mirror, "checkout", "--quiet", "--detach", base_commit)
        logger.info("Mirror checked out at %s", base_commit[:12])
    return mirror


def analyze_repo(mirror: Path, base_commit: str) -> RepoSnapshot:
    """Verify the mirror and build the :class:`RepoSnapshot` for ``base_commit``.

    Raises :class:`ConfigError` for a malformed SHA and :class:`RepoStateError` if the mirror
    is missing, not a standalone repo, at another commit, dirty, or has unparsable sources.
    """
    base_commit = _require_sha(base_commit)
    mirror = Path(mirror)
    _require_standalone_repo(mirror)

    head = _head_sha(mirror)
    if head != base_commit:
        raise RepoStateError(f"Mirror HEAD {head} does not match base_commit {base_commit}")
    dirty = _dirty_entries(mirror)
    if dirty:
        raise RepoStateError(f"Mirror {mirror} is not clean: {', '.join(dirty[:5])}")

    source_files = [p for p in _ls_files(mirror, SOURCE_ROOT) if p.endswith(".py")]
    if not source_files:
        raise RepoStateError(f"No Python sources under {SOURCE_ROOT}/ at {base_commit[:12]}")
    symbols: list[SymbolInfo] = []
    for rel in source_files:
        symbols.extend(extract_symbols(_read_source(mirror, rel), rel))

    test_files = [p for p in _ls_files(mirror, TESTS_ROOT)
                  if PurePosixPath(p).name.startswith("test_") and p.endswith(".py")]

    snapshot = RepoSnapshot(
        base_commit=base_commit,
        mirror_path=str(mirror.resolve()),
        source_files=source_files,
        symbols=symbols,
        test_files=test_files,
        upstream_features=_upstream_features(mirror, base_commit),
    )
    logger.info("Analyzed %s: %d source files, %d symbols, %d test files, %d upstream entries",
                base_commit[:12], len(source_files), len(symbols), len(test_files),
                len(snapshot.upstream_features))
    return snapshot


# ---------------------------------------------------------------------- AST symbol map
def extract_symbols(source: str, rel_path: str) -> list[SymbolInfo]:
    """Parse one module (never executing it) into module/class/function/method symbols.

    Definitions inside top-level or class-level ``if``/``try`` blocks are included (e.g.
    platform-specific helpers); ``@overload`` stubs are skipped; nested functions are not
    public API and are skipped. The first definition of a qualified name wins.
    """
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        raise RepoStateError(f"Cannot parse {rel_path}: {exc.msg} (line {exc.lineno})") from None
    module = module_qualname(rel_path)
    out: list[SymbolInfo] = [SymbolInfo(qualname=module, kind="module", file=rel_path,
                                        lineno=1, doc_head=_doc_head(tree))]
    seen = {module}
    _walk_body(tree.body, module, rel_path, in_class=False, out=out, seen=seen)
    return out


def symbol_spans(source: str, rel_path: str) -> dict[str, tuple[int, int]]:
    """``qualname -> (first_line, last_line)`` (1-based, inclusive, decorators/overloads included).

    Parse-only companion of :func:`extract_symbols` used to send exact excerpts of large files
    instead of whole files. Same traversal rules (``if``/``try`` blocks, nested classes);
    ``@overload`` stubs extend the start of the real implementation rather than hiding its body.
    """
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return {}
    spans: dict[str, tuple[int, int]] = {}
    overloads: dict[str, tuple[int, int]] = {}

    def visit(body: Iterable[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                qual = f"{prefix}.{node.name}"
                start = min([d.lineno for d in node.decorator_list] + [node.lineno])
                spans.setdefault(qual, (start, node.end_lineno or node.lineno))
                visit(node.body, qual)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}.{node.name}"
                start = min([d.lineno for d in node.decorator_list] + [node.lineno])
                end = node.end_lineno or node.lineno
                if _is_overload(node):
                    prev_start, _ = overloads.get(qual, (start, end))
                    overloads[qual] = (min(prev_start, start), end)
                    continue
                real_start = min(start, overloads.pop(qual, (start, end))[0])
                spans.setdefault(qual, (real_start, end))
            elif isinstance(node, ast.If):
                visit(node.body, prefix)
                visit(node.orelse, prefix)
            elif isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
                for block in (node.body, node.orelse, node.finalbody):  # type: ignore[attr-defined]
                    visit(block, prefix)
                for handler in node.handlers:  # type: ignore[attr-defined]
                    visit(handler.body, prefix)

    visit(tree.body, module_qualname(rel_path))
    for qual, span in overloads.items():
        spans.setdefault(qual, span)
    return spans


def module_qualname(rel_path: str) -> str:
    """``src/click/core.py`` -> ``click.core``; ``src/click/__init__.py`` -> ``click``."""
    parts = list(PurePosixPath(rel_path).with_suffix("").parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        raise RepoStateError(f"Cannot derive module name from {rel_path!r}")
    return ".".join(parts)


def _walk_body(body: Iterable[ast.stmt], prefix: str, rel_path: str, *, in_class: bool,
               out: list[SymbolInfo], seen: set[str]) -> None:
    for node in body:
        if isinstance(node, ast.ClassDef):
            qual = f"{prefix}.{node.name}"
            _add(out, seen, SymbolInfo(qualname=qual, kind="class", file=rel_path,
                                       lineno=node.lineno, signature=_class_signature(node),
                                       doc_head=_doc_head(node)))
            _walk_body(node.body, qual, rel_path, in_class=True, out=out, seen=seen)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_overload(node):
                continue
            _add(out, seen, SymbolInfo(qualname=f"{prefix}.{node.name}",
                                       kind="method" if in_class else "function",
                                       file=rel_path, lineno=node.lineno,
                                       signature=_function_signature(node),
                                       doc_head=_doc_head(node)))
        elif isinstance(node, ast.If):
            _walk_body(node.body, prefix, rel_path, in_class=in_class, out=out, seen=seen)
            _walk_body(node.orelse, prefix, rel_path, in_class=in_class, out=out, seen=seen)
        elif isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            for block in (node.body, node.orelse, node.finalbody):  # type: ignore[attr-defined]
                _walk_body(block, prefix, rel_path, in_class=in_class, out=out, seen=seen)
            for handler in node.handlers:  # type: ignore[attr-defined]
                _walk_body(handler.body, prefix, rel_path, in_class=in_class, out=out, seen=seen)


def _add(out: list[SymbolInfo], seen: set[str], symbol: SymbolInfo) -> None:
    if symbol.qualname not in seen:
        seen.add(symbol.qualname)
        out.append(symbol)


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(ast.unparse(d) in _OVERLOAD_NAMES for d in node.decorator_list)


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    sig = f"({ast.unparse(node.args)})"
    if node.returns is not None:
        sig += f" -> {ast.unparse(node.returns)}"
    return sig


def _class_signature(node: ast.ClassDef) -> str:
    bases = [ast.unparse(b) for b in node.bases] + [ast.unparse(k) for k in node.keywords]
    return f"({', '.join(bases)})" if bases else ""


def _doc_head(node: ast.AST) -> str:
    doc = ast.get_docstring(node, clean=True)  # type: ignore[arg-type]
    if not doc:
        return ""
    for line in doc.splitlines():
        if line.strip():
            return line.strip()[:_MAX_DOC_HEAD]
    return ""


# ---------------------------------------------------------------------- upstream changelog
def parse_changelog_entries(text: str) -> list[str]:
    """Return the bullet entries of a Markdown (MyST) or RST changelog as one-line strings.

    Continuation lines are joined; reference roles (``{pr}`1```, ``:issue:`2```) are removed;
    content roles (``{attr}`Parameter.spec```) become inline code (```Parameter.spec```);
    whitespace is collapsed.
    """
    entries: list[str] = []
    current: list[str] | None = None

    def flush() -> None:
        if current:
            line = " ".join(current)
            line = _REFERENCE_ROLE_RE.sub("", line)
            line = _CONTENT_ROLE_RE.sub(lambda m: f"`{m.group(1)}`", line)
            line = " ".join(line.split()).strip()
            if line:
                entries.append(line)

    for raw in text.replace("\r\n", "\n").split("\n"):
        bullet = _BULLET_RE.match(raw)
        if bullet:
            flush()
            current = [bullet.group(1)]
        elif current is not None and raw[:1] in (" ", "\t") and raw.strip():
            current.append(raw.strip())
        else:
            flush()
            current = None
    flush()
    return entries


def _upstream_features(mirror: Path, base_commit: str) -> list[str]:
    """Changelog entries present upstream but not in ``base_commit``'s ``CHANGES.md``.

    Upstream source, in order:

    1. ``settings.upstream_changes_path`` (committed ``artifacts/upstream/CHANGES.md``) when it
       is set and exists - offline and identical on every machine, so prompts and LLM cache keys
       are reproducible for replay. A cached result is reused only while the snapshot's SHA-256
       is unchanged.
    2. Otherwise the mirror's ``origin`` ref. The first result is pinned in the cache for this
       base commit and reused even if upstream later moves on.

    The result is cached in ``<CACHE_DIR>/upstream_features/<base_commit>.json``.
    """
    settings = get_settings()
    cache_file = Path(settings.cache_dir) / UPSTREAM_CACHE_DIRNAME / f"{base_commit}.json"

    snapshot_text: str | None = None
    raw_path = getattr(settings, "upstream_changes_path", None)
    if raw_path:
        snapshot_path = Path(raw_path)
        if snapshot_path.is_file():
            try:
                snapshot_text = snapshot_path.read_bytes().decode("utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise RepoStateError(f"Cannot read upstream changelog {snapshot_path}: {exc}") \
                    from None
        else:
            logger.warning("upstream_changes_path %s not found; falling back to the mirror",
                           snapshot_path)

    if snapshot_text is not None:
        source = "snapshot"
        source_id = hashlib.sha256(snapshot_text.encode("utf-8")).hexdigest()
        upstream_ref: str | None = str(raw_path)
    else:
        source, source_id = "mirror", None  # pinned: any cached mirror result is reused
    cached = _read_upstream_cache(cache_file, base_commit, source, source_id)
    if cached is not None:
        return cached

    if snapshot_text is None:
        upstream_ref, upstream_sha = _resolve_upstream(mirror)
        if upstream_sha is None:
            logger.warning("No upstream changelog snapshot and no upstream ref (%s) in mirror; "
                           "upstream novelty index is empty", ", ".join(UPSTREAM_REFS))
            return []
        snapshot_text = _show_file(mirror, upstream_sha, CHANGELOG_FILE)
        source_id = upstream_sha

    base_text = _show_file(mirror, base_commit, CHANGELOG_FILE)
    if not base_text:
        logger.warning("%s missing at base %s; every upstream entry counts as new",
                       CHANGELOG_FILE, base_commit[:12])
    base_entries = set(parse_changelog_entries(base_text))
    features: list[str] = []
    seen: set[str] = set()
    for entry in parse_changelog_entries(snapshot_text):
        if entry not in base_entries and entry not in seen:
            seen.add(entry)
            features.append(entry)

    payload = {
        "cache_format": _UPSTREAM_CACHE_VERSION,
        "base_commit": base_commit,
        "source": source,
        "source_id": source_id,
        "upstream_ref": upstream_ref,
        "features": features,
    }
    _write_json_lf(cache_file, payload)
    return features


def _read_upstream_cache(path: Path, base_commit: str, source: str,
                         source_id: str | None) -> list[str] | None:
    """Cached feature list, or ``None`` if absent, invalid, or built from another source."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("Ignoring unreadable upstream cache %s", path)
        return None
    if not isinstance(data, dict):
        return None
    features = data.get("features")
    if (data.get("cache_format") != _UPSTREAM_CACHE_VERSION
            or data.get("base_commit") != base_commit or data.get("source") != source
            or not isinstance(features, list) or not all(isinstance(f, str) for f in features)):
        return None
    if source_id is not None and data.get("source_id") != source_id:
        return None  # the committed snapshot changed: recompute
    return features


def _resolve_upstream(mirror: Path) -> tuple[str | None, str | None]:
    for ref in UPSTREAM_REFS:
        proc = _git(mirror, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
        sha = proc.stdout.strip()
        if proc.returncode == 0 and _SHA_RE.fullmatch(sha):
            return ref, sha
    return None, None


# ---------------------------------------------------------------------- git helpers
def _git(mirror: Path | None, *args: str, timeout: int = GIT_TIMEOUT_SEC,
         check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf"]
    if mirror is not None:
        cmd += ["-C", str(mirror)]
    cmd += list(args)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                              shell=False, check=False)
    except FileNotFoundError:
        raise RepoStateError("git executable not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise RepoStateError(f"git {args[0]} timed out after {timeout}s") from None
    if check and proc.returncode != 0:
        detail = " ".join(proc.stderr.split())[:500]
        raise RepoStateError(f"git {args[0]} failed (exit {proc.returncode}): {detail}")
    return proc


def _clone_mirror(repo_url: str, mirror: Path) -> None:
    mirror.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"{MIRROR_DIRNAME}.tmp-", dir=mirror.parent))
    logger.info("Cloning %s into %s", repo_url, mirror)
    try:
        # A full checkout (not --no-checkout) keeps index == HEAD, so the fresh mirror is
        # "clean" and the regular clean-check + checkout-to-base path applies.
        _git(None, "clone", "--quiet", "-c", "core.autocrlf=false",
             "-c", "core.eol=lf", "--", repo_url, str(tmp), timeout=GIT_CLONE_TIMEOUT_SEC)
        tmp.replace(mirror)
    except BaseException:
        _rmtree(tmp)
        raise


def _require_standalone_repo(mirror: Path) -> None:
    """The mirror must be its own git repo, never a folder inside another repository.

    Without this check, ``git -C <mirror>`` on a non-repo folder under ``.cache/`` would act on
    the enclosing *project* repository.
    """
    if not mirror.is_dir() or not (mirror / ".git").exists():
        raise RepoStateError(f"Mirror {mirror} is not a git repository")
    top = _git(mirror, "rev-parse", "--show-toplevel").stdout.strip()
    if os.path.normcase(str(Path(top).resolve())) != os.path.normcase(str(mirror.resolve())):
        raise RepoStateError(f"Mirror {mirror} is not the root of its git repository ({top})")


def _head_sha(mirror: Path) -> str:
    return _git(mirror, "rev-parse", "HEAD").stdout.strip()


def _has_commit(mirror: Path, sha: str) -> bool:
    return _git(mirror, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0


def _dirty_entries(mirror: Path) -> list[str]:
    out = _git(mirror, "status", "--porcelain", "--untracked-files=all").stdout
    return [line for line in out.splitlines() if line.strip()]


def _ls_files(mirror: Path, root: str) -> list[str]:
    out = _git(mirror, "ls-files", "-z", "--", root).stdout
    return sorted(p for p in out.split("\0") if p)


def _show_file(mirror: Path, rev: str, rel: str) -> str:
    proc = _git(mirror, "show", f"{rev}:{rel}", check=False)
    return proc.stdout if proc.returncode == 0 else ""


def _read_source(mirror: Path, rel: str) -> str:
    try:
        return (mirror / rel).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RepoStateError(f"Cannot read {rel}: {exc}") from None


def _require_sha(sha: str) -> str:
    if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
        raise ConfigError(f"Invalid base commit {sha!r}: expected 40 lowercase hex characters")
    return sha


def _write_json_lf(path: Path, payload: dict) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _rmtree(path: Path) -> None:
    """Remove a pipeline-owned scratch dir; clears read-only bits (git objects on Windows)."""
    def _onerror(func, target, _exc):  # type: ignore[no-untyped-def]
        os.chmod(target, stat.S_IWRITE)
        func(target)

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)
