"""Unit tests for task_factory.repo_analyzer (owner: Alok).

Uses throwaway git repositories under ``tmp_path`` (no network). Source files are only parsed,
never imported - one test proves that.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from task_factory import repo_analyzer
from task_factory.errors import ConfigError, RepoStateError
from task_factory.repo_analyzer import (
    analyze_repo,
    ensure_mirror,
    extract_symbols,
    module_qualname,
    parse_changelog_entries,
)

CORE_PY = '''\
"""Core module of the fake click."""
import typing as t
from typing import overload

PWNED = open("PWNED_BY_IMPORT", "w")  # would create a file if this module were executed


class Context:
    """Holds state.

    More details.
    """

    def __init__(self, command, parent=None) -> None:
        """Create a context."""

    @property
    def meta(self) -> dict:
        return {}

    class Inner:
        def deep(self): ...


@overload
def make(x: int) -> int: ...
@overload
def make(x: str) -> str: ...
def make(x):
    """Real implementation."""
    def helper():  # nested: not public API
        pass
    return x


async def run_async(*args, key: str = "k", **kw) -> None:
    pass


if t.TYPE_CHECKING:
    def only_for_types() -> None: ...
else:
    def runtime_only() -> None: ...

try:
    import fastlib
except ImportError:
    def fallback() -> None:
        """Pure python fallback."""
'''

BASE_CHANGES = """\
Version 1.0.0
-------------

Released 2024-01-01

-   Initial release. :issue:`1`
-   Add ``Context.meta``.
"""

UPSTREAM_CHANGES = """\
Version 1.1.0
-------------

Unreleased

-   Add ``show_envvar_prefix`` option to commands. This
    lets help output display the prefix. :issue:`42` :pr:`43`
-   Fix crash when parent is None. :issue:`44`

""" + BASE_CHANGES


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "user.name=t", "-c", "user.email=t@e.x",
         "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture()
def upstream(tmp_path: Path) -> SimpleNamespace:
    """A fake click 'upstream' repo: commit A (base) then commit B (newer upstream)."""
    repo = tmp_path / "upstream"
    repo.mkdir()
    git(repo, "init", "-q")
    write(repo / "src/click/__init__.py", '"""Fake click."""\nfrom .core import Context\n')
    write(repo / "src/click/core.py", CORE_PY)
    write(repo / "src/click/py.typed", "")
    write(repo / "tests/test_basic.py", "def test_x():\n    pass\n")
    write(repo / "tests/conftest.py", "")
    write(repo / "tests/helpers/test_nested.py", "def test_y():\n    pass\n")
    write(repo / "CHANGES.rst", BASE_CHANGES)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    write(repo / "CHANGES.rst", UPSTREAM_CHANGES)
    git(repo, "commit", "-q", "-am", "upstream")
    return SimpleNamespace(repo=repo, base=base, newer=git(repo, "rev-parse", "HEAD"),
                           cache=tmp_path / "cache")


@pytest.fixture()
def settings(monkeypatch, upstream) -> SimpleNamespace:
    cfg = SimpleNamespace(click_base_commit=upstream.base, click_repo_url=str(upstream.repo),
                          cache_dir=upstream.cache)
    monkeypatch.setattr(repo_analyzer, "get_settings", lambda: cfg)
    return cfg


@pytest.fixture()
def mirror(settings) -> Path:
    return ensure_mirror()


# ----------------------------------------------------------------- ensure_mirror
def test_ensure_mirror_clones_and_checks_out_base(mirror, upstream):
    assert mirror == upstream.cache / "click-mirror"
    assert git(mirror, "rev-parse", "HEAD") == upstream.base
    assert git(mirror, "config", "--local", "core.autocrlf") == "false"
    assert git(mirror, "status", "--porcelain") == ""
    assert not list(upstream.cache.glob("click-mirror.tmp-*"))


def test_ensure_mirror_is_idempotent(mirror):
    assert ensure_mirror() == mirror


def test_ensure_mirror_moves_clean_mirror_to_base(mirror, upstream):
    git(mirror, "checkout", "-q", "--detach", upstream.newer)
    ensure_mirror()
    assert git(mirror, "rev-parse", "HEAD") == upstream.base


def test_ensure_mirror_refuses_dirty_mirror_at_other_commit(mirror, upstream):
    git(mirror, "checkout", "-q", "--detach", upstream.newer)
    write(mirror / "src/click/core.py", "# local edit\n")
    with pytest.raises(RepoStateError, match="local changes"):
        ensure_mirror()
    assert (mirror / "src/click/core.py").read_text(encoding="utf-8") == "# local edit\n"


def test_ensure_mirror_unknown_commit(settings, upstream):
    settings.click_base_commit = "f" * 40
    with pytest.raises(RepoStateError, match="not found"):
        ensure_mirror()


@pytest.mark.parametrize("sha", ["", "abc", "A" * 40, "g" * 40, "0" * 39])
def test_ensure_mirror_rejects_invalid_sha(settings, sha):
    settings.click_base_commit = sha
    with pytest.raises(ConfigError):
        ensure_mirror()


@pytest.mark.parametrize("url", ["", "--upload-pack=evil"])
def test_ensure_mirror_rejects_unsafe_url(settings, url):
    settings.click_repo_url = url
    with pytest.raises(ConfigError):
        ensure_mirror()


def test_ensure_mirror_clone_failure_leaves_no_partial_dir(settings, upstream, tmp_path):
    settings.click_repo_url = str(tmp_path / "does-not-exist")
    with pytest.raises(RepoStateError):
        ensure_mirror()
    assert not (upstream.cache / "click-mirror").exists()
    assert not list(upstream.cache.glob("click-mirror.tmp-*"))


def test_ensure_mirror_rejects_non_repo_folder(settings, upstream):
    (upstream.cache / "click-mirror").mkdir(parents=True)
    with pytest.raises(RepoStateError, match="not a git repository"):
        ensure_mirror()


# ----------------------------------------------------------------- analyze_repo
def test_analyze_repo_builds_snapshot(mirror, upstream):
    snap = analyze_repo(mirror, upstream.base)
    assert snap.base_commit == upstream.base
    assert Path(snap.mirror_path) == mirror.resolve()
    assert snap.source_files == ["src/click/__init__.py", "src/click/core.py"]
    assert snap.test_files == ["tests/helpers/test_nested.py", "tests/test_basic.py"]

    by_name = {s.qualname: s for s in snap.symbols}
    assert by_name["click"].kind == "module"
    assert by_name["click.core"].doc_head == "Core module of the fake click."
    ctx = by_name["click.core.Context"]
    assert (ctx.kind, ctx.file, ctx.doc_head) == ("class", "src/click/core.py", "Holds state.")
    init = by_name["click.core.Context.__init__"]
    assert init.kind == "method"
    assert init.signature == "(self, command, parent=None) -> None"
    assert init.doc_head == "Create a context."
    assert by_name["click.core.Context.meta"].kind == "method"
    assert by_name["click.core.Context.Inner"].kind == "class"
    assert by_name["click.core.Context.Inner.deep"].kind == "method"
    assert by_name["click.core.run_async"].signature == "(*args, key: str='k', **kw) -> None"


def test_analyze_repo_overloads_and_conditional_defs(mirror, upstream):
    names = [s.qualname for s in analyze_repo(mirror, upstream.base).symbols]
    assert names.count("click.core.make") == 1
    make = next(s for s in analyze_repo(mirror, upstream.base).symbols
                if s.qualname == "click.core.make")
    assert make.doc_head == "Real implementation."
    for qual in ("click.core.only_for_types", "click.core.runtime_only", "click.core.fallback"):
        assert qual in names
    assert "click.core.make.helper" not in names and "click.core.helper" not in names


def test_analyze_repo_never_executes_repository_code(mirror, upstream, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    analyze_repo(mirror, upstream.base)
    assert not (tmp_path / "PWNED_BY_IMPORT").exists()
    assert not (mirror / "PWNED_BY_IMPORT").exists()


def test_analyze_repo_upstream_features_are_only_newer_entries(mirror, upstream):
    feats = analyze_repo(mirror, upstream.base).upstream_features
    assert feats == [
        "Add ``show_envvar_prefix`` option to commands. This lets help output display the prefix.",
        "Fix crash when parent is None.",
    ]


def test_upstream_index_is_cached_and_pinned_per_base(mirror, upstream):
    analyze_repo(mirror, upstream.base)
    cache_file = upstream.cache / "upstream_features" / f"{upstream.base}.json"
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert data["upstream_sha"] == upstream.newer
    assert b"\r" not in cache_file.read_bytes()
    data["features"] = ["pinned entry"]
    cache_file.write_text(json.dumps(data), encoding="utf-8")
    assert analyze_repo(mirror, upstream.base).upstream_features == ["pinned entry"]


def test_invalid_upstream_cache_is_recomputed(mirror, upstream):
    cache_file = upstream.cache / "upstream_features" / f"{upstream.base}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("{broken", encoding="utf-8")
    assert len(analyze_repo(mirror, upstream.base).upstream_features) == 2


def test_no_upstream_ref_gives_empty_index(mirror, upstream):
    git(mirror, "remote", "remove", "origin")
    assert analyze_repo(mirror, upstream.base).upstream_features == []


def test_analyze_repo_sha_mismatch(mirror, upstream):
    with pytest.raises(RepoStateError, match="does not match"):
        analyze_repo(mirror, upstream.newer)


@pytest.mark.parametrize("dirt", ["modified", "untracked"])
def test_analyze_repo_requires_clean_tree(mirror, upstream, dirt):
    if dirt == "modified":
        write(mirror / "src/click/core.py", "x = 1\n")
    else:
        write(mirror / "src/click/new.py", "x = 1\n")
    with pytest.raises(RepoStateError, match="not clean"):
        analyze_repo(mirror, upstream.base)


def test_analyze_repo_rejects_invalid_sha(mirror):
    with pytest.raises(ConfigError):
        analyze_repo(mirror, "HEAD")


def test_analyze_repo_rejects_missing_dir(tmp_path, upstream):
    with pytest.raises(RepoStateError):
        analyze_repo(tmp_path / "nope", upstream.base)


def test_analyze_repo_refuses_folder_inside_another_repo(upstream):
    """Safety: a plain folder inside a repo must never be treated as the mirror."""
    inner = upstream.repo / "src"
    with pytest.raises(RepoStateError):
        analyze_repo(inner, upstream.base)


def test_analyze_repo_unparsable_source(tmp_path, monkeypatch):
    repo = tmp_path / "bad"
    repo.mkdir()
    git(repo, "init", "-q")
    write(repo / "src/click/core.py", "def broken(:\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "bad")
    monkeypatch.setattr(repo_analyzer, "get_settings",
                        lambda: SimpleNamespace(cache_dir=tmp_path / "c"))
    with pytest.raises(RepoStateError, match="Cannot parse src/click/core.py"):
        analyze_repo(repo, git(repo, "rev-parse", "HEAD"))


def test_analyze_repo_without_sources(tmp_path, monkeypatch):
    repo = tmp_path / "empty"
    repo.mkdir()
    git(repo, "init", "-q")
    write(repo / "README.md", "x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "empty")
    monkeypatch.setattr(repo_analyzer, "get_settings",
                        lambda: SimpleNamespace(cache_dir=tmp_path / "c"))
    with pytest.raises(RepoStateError, match="No Python sources"):
        analyze_repo(repo, git(repo, "rev-parse", "HEAD"))


# ----------------------------------------------------------------- pure helpers
@pytest.mark.parametrize("path,expected", [
    ("src/click/core.py", "click.core"),
    ("src/click/__init__.py", "click"),
    ("src/click/sub/mod.py", "click.sub.mod"),
])
def test_module_qualname(path, expected):
    assert module_qualname(path) == expected


def test_extract_symbols_class_signature_and_empty_module():
    syms = extract_symbols("class A(Base, metaclass=M):\n    pass\n", "src/click/a.py")
    assert [s.qualname for s in syms] == ["click.a", "click.a.A"]
    assert syms[1].signature == "(Base, metaclass=M)"
    assert syms[0].doc_head == ""


def test_parse_changelog_entries_handles_bullets_and_continuations():
    text = (
        "Version 2\n---------\n\n"
        "-   First entry\n    continues here. :pr:`9`\n"
        "*   Star bullet\n"
        "-   \n"
        "Plain paragraph is ignored.\n"
        "-   Last :issue:`1`\r\n"
    )
    assert parse_changelog_entries(text) == [
        "First entry continues here.", "Star bullet", "Last",
    ]


def test_parse_changelog_entries_ignores_heading_underlines():
    assert parse_changelog_entries("Version 1\n---------\n") == []
