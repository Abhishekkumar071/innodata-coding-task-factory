"""Command-line interface: ``python -m task_factory <command>`` (ADR-06).

Owner: Mrityunjay Pandey. Commands (``docs/architecture.md`` §3, §12.1):

* ``doctor``    environment self-check (judge path A, no API key)
* ``analyze``   mirror + AST symbol map summary for the pinned commit
* ``generate``  full pipeline (judge paths C ``--replay`` and D)
* ``validate``  Harbor nop/oracle for shipped packages (judge path B, no API key)
* ``mutate``    mutation testing for one package (P1)
* ``report``    list runs; ``--reindex`` rebuilds the SQLite index from ``artifacts/``

The CLI never implements pipeline logic: it parses arguments and calls ``pipeline.py``.
Progress events go to stderr; the final machine-readable result goes to stdout as JSON.
Exit codes: 0 success, 1 run/validation failure, 2 usage or configuration error.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from task_factory import __version__ as factory_version
from task_factory import pipeline
from task_factory.config import get_settings
from task_factory.errors import ConfigError, FactoryError
from task_factory.schemas import ALL_AXES, RunConfig, RunEvent

logger = logging.getLogger("task_factory.cli")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
MIN_FREE_DISK_GB = 5.0


# --------------------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------------------


def _print_event(event: RunEvent) -> None:
    where = f" {event.task_id}" if event.task_id else ""
    level = "" if event.level == "info" else f" {event.level.upper()}"
    print(f"[{event.seq:>4}] {event.stage:<13}{level}{where}: {event.message}", file=sys.stderr)


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _error(exc: BaseException) -> int:
    print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
    return EXIT_USAGE if isinstance(exc, ConfigError) else EXIT_FAILED


def _parse_axes(raw: list[str] | None) -> list[str] | None:
    if not raw:
        return None
    axes: list[str] = []
    for chunk in raw:
        for axis in (a.strip() for a in chunk.split(",")):
            if not axis:
                continue
            if axis not in ALL_AXES:
                raise ConfigError(f"unknown axis {axis!r}; expected one of {', '.join(ALL_AXES)}")
            if axis not in axes:
                axes.append(axis)
    return axes


# --------------------------------------------------------------------------------------
# doctor
# --------------------------------------------------------------------------------------


def _probe(args: list[str]) -> tuple[bool, str]:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=30, shell=False,
                              check=False, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return False, "not found on PATH"
    except subprocess.TimeoutExpired:
        return False, "timed out"
    text = (proc.stdout or proc.stderr).strip().splitlines()
    return proc.returncode == 0, text[0] if text else f"exit {proc.returncode}"


def scan_line_endings(root: Path) -> list[str]:
    """Files under ``root`` containing a UTF-8 BOM or CR bytes (architecture §13.6)."""
    problems: list[str] = []
    if not root.is_dir():
        return problems
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        data = path.read_bytes()
        rel = path.relative_to(root).as_posix()
        if data.startswith(b"\xef\xbb\xbf"):
            problems.append(f"{rel}: UTF-8 BOM")
        if b"\r" in data:
            problems.append(f"{rel}: CR line endings")
    return problems


def doctor_checks() -> list[dict[str, Any]]:
    """Return check rows ``{name, ok, required, detail}``."""
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, required: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "required": required, "detail": detail})

    py_ok = sys.version_info >= (3, 11)
    add("python", py_ok, sys.version.split()[0] + ("" if py_ok else " (need >= 3.11)"))
    try:
        settings = get_settings()
        add("config", True, f"base_commit={settings.click_base_commit} "
            f"tag={settings.click_release_tag}")
    except ConfigError as exc:
        add("config", False, str(exc))
        return checks
    add("git", *_probe(["git", "--version"]))
    ok, detail = _probe(["docker", "info", "--format", "{{.ServerVersion}}"])
    add("docker", ok, f"daemon {detail}" if ok else f"daemon unavailable ({detail})")
    ok, detail = _probe([settings.harbor_bin, "--version"])
    version_ok = ok and "0.25." in detail
    add("harbor", version_ok, detail if version_ok else f"need harbor 0.25.x ({detail})")
    usage = shutil.disk_usage(Path.cwd())
    free_gb = usage.free / 1e9
    add("disk", free_gb >= MIN_FREE_DISK_GB, f"{free_gb:.1f} GB free (need "
        f">= {MIN_FREE_DISK_GB:.0f} GB)")
    tasks_root = pipeline.default_tasks_dir()
    problems = scan_line_endings(tasks_root)
    add("lf-integrity", not problems,
        f"{tasks_root}: " + ("clean" if not problems else "; ".join(problems[:10])))
    missing = pipeline.missing_dependencies(RunConfig(base_commit=settings.click_base_commit))
    add("modules", not missing, "all pipeline modules importable" if not missing
        else "missing: " + ", ".join(missing), required=False)
    return checks


def cmd_doctor(_args: argparse.Namespace) -> int:
    checks = doctor_checks()
    for row in checks:
        mark = "OK  " if row["ok"] else ("FAIL" if row["required"] else "WARN")
        print(f"{mark} {row['name']:<13} {row['detail']}", file=sys.stderr)
    failed = [c["name"] for c in checks if c["required"] and not c["ok"]]
    _emit_json({"ok": not failed, "failed": failed, "checks": checks})
    return EXIT_FAILED if failed else EXIT_OK


# --------------------------------------------------------------------------------------
# analyze / generate / validate / mutate / report
# --------------------------------------------------------------------------------------


def cmd_analyze(_args: argparse.Namespace) -> int:
    analyzer = pipeline._dep("repo_analyzer")
    settings = get_settings()
    mirror = analyzer.ensure_mirror()
    snapshot = analyzer.analyze_repo(mirror, settings.click_base_commit)
    kinds: dict[str, int] = {}
    for symbol in snapshot.symbols:
        kinds[symbol.kind] = kinds.get(symbol.kind, 0) + 1
    _emit_json({"base_commit": snapshot.base_commit, "mirror_path": snapshot.mirror_path,
                "source_files": len(snapshot.source_files), "symbols": len(snapshot.symbols),
                "symbols_by_kind": kinds, "test_files": len(snapshot.test_files),
                "upstream_features": len(snapshot.upstream_features)})
    return EXIT_OK


def build_run_config(args: argparse.Namespace) -> RunConfig:
    settings = get_settings()
    values: dict[str, Any] = {
        "repo": args.repo,
        "base_commit": args.commit or settings.click_base_commit,
        "count": args.count,
        "run_harbor": not args.no_harbor,
        "run_mutations": args.mutations,
        "llm_mode": "replay" if args.replay else settings.llm_mode,
        "resume_run_id": args.resume,
    }
    axes = _parse_axes(args.axes)
    if axes:
        values["axes"] = axes
    try:
        return RunConfig.model_validate(values)
    except ValueError as exc:
        raise ConfigError(f"invalid generate arguments: {' '.join(str(exc).split())}") from None


def cmd_generate(args: argparse.Namespace) -> int:
    cfg = build_run_config(args)
    result = pipeline.run_pipeline(cfg, _print_event, tasks_dir=Path(args.out))
    accepted = [t.task_id for t in result.tasks if pipeline._succeeded(t, result.config)]
    _emit_json({"run_id": result.run_id, "status": result.status, "accepted": accepted,
                "tasks": [{"task_id": t.task_id, "axis": t.axis, "status": t.status.value,
                           "reject_reason": t.reject_reason, "package_path": t.package_path}
                          for t in result.tasks],
                "summary_path": result.summary_path})
    return EXIT_OK if result.status == "completed" and len(accepted) >= result.config.count \
        else EXIT_FAILED


def cmd_validate(args: argparse.Namespace) -> int:
    tasks_dir = Path(args.tasks)
    task_dirs = pipeline.discover_tasks(tasks_dir)
    if not task_dirs:
        print(f"error: no task packages found in {tasks_dir}", file=sys.stderr)
        return EXIT_FAILED
    outcomes = pipeline.validate_existing(tasks_dir, _print_event)
    by_task: dict[str, dict[str, Any]] = {d.name: {} for d in task_dirs}
    for o in outcomes:
        by_task.setdefault(o.task_id, {})[o.mode] = {"reward": o.reward, "accepted": o.accepted,
                                                     "status": o.status}
    ok = all(pipeline.HARBOR_MODES[0] in modes and pipeline.HARBOR_MODES[1] in modes
             and all(m["accepted"] for m in modes.values()) for modes in by_task.values())
    _emit_json({"ok": ok, "tasks": by_task})
    return EXIT_OK if ok else EXIT_FAILED


def cmd_mutate(args: argparse.Namespace) -> int:
    task_dir = Path(args.task)
    pipeline.require_task_id(task_dir.name)
    if not task_dir.is_dir():
        print(f"error: task package not found: {task_dir}", file=sys.stderr)
        return EXIT_FAILED
    tester = pipeline._dep("mutation_tester")
    run_id = pipeline.new_run_id()
    with pipeline.RunLock(run_id):
        outcomes = tester.run_mutations(task_dir, run_id, max_mutants=args.max_mutants)
    killed = sum(1 for o in outcomes if o.reward is not None and o.reward < 1.0)
    _emit_json({"task_id": task_dir.name, "run_id": run_id, "killed": killed,
                "total": len(outcomes), "outcomes": [o.model_dump(mode="json")
                                                     for o in outcomes]})
    return EXIT_OK


def cmd_report(args: argparse.Namespace) -> int:
    if args.reindex:
        from backend.database import reindex_from_artifacts  # backend wraps the factory

        counts = reindex_from_artifacts()
        _emit_json({"reindexed": counts})
        return EXIT_OK
    runs = []
    for run_id in pipeline.iter_run_ids():
        meta_path = pipeline.run_dir_for(run_id) / "run.json"
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except ValueError:
                meta = {"status": "unreadable"}
        records = pipeline.load_run_records(pipeline.run_dir_for(run_id))
        runs.append({"run_id": run_id, "status": meta.get("status"),
                     "kind": meta.get("kind", "generate"), "tasks": len(records),
                     "statuses": sorted({r.status.value for r in records})})
    _emit_json({"runs": runs})
    return EXIT_OK


# --------------------------------------------------------------------------------------
# Parser / entry point
# --------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="task_factory",
        description="Harbor 0.25.x feature-task factory for pallets/click.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {factory_version}")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                        default=None, help="override LOG_LEVEL")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    sub.required = True

    p = sub.add_parser("doctor", help="check Docker, Harbor, Python, git, disk and LF integrity")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("analyze", help="clone/verify the click mirror and summarise its AST")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("generate", help="run the full pipeline and write task packages")
    p.add_argument("--repo", default="pallets/click", choices=["pallets/click"])
    p.add_argument("--commit", default=None, help="40-char base commit (default: pinned SHA)")
    p.add_argument("--count", type=int, default=5, help="tasks to produce (1-15, default 5)")
    p.add_argument("--axes", action="append", default=None,
                   help="comma-separated axis slugs (default: all five)")
    p.add_argument("--out", default=str(pipeline.default_tasks_dir()),
                   help="output directory for packages (default: artifacts/tasks)")
    p.add_argument("--resume", default=None, metavar="RUN_ID", help="resume a previous run")
    p.add_argument("--replay", action="store_true",
                   help="LLM_MODE=replay: use the recorded LLM cache (no API key)")
    p.add_argument("--no-harbor", action="store_true", help="skip the Stage 2 Harbor gate")
    p.add_argument("--mutations", action="store_true", help="run mutation testing (P1)")
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("validate", help="Harbor nop/oracle for shipped packages (no API key)")
    p.add_argument("--tasks", default=str(pipeline.default_tasks_dir()),
                   help="directory of task packages (default: artifacts/tasks)")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("mutate", help="mutation testing for one task package (P1)")
    p.add_argument("--task", required=True, help="path to artifacts/tasks/<task_id>")
    p.add_argument("--max-mutants", type=int, default=3)
    p.set_defaults(func=cmd_mutate)

    p = sub.add_parser("report", help="list runs or rebuild the SQLite index")
    p.add_argument("--reindex", action="store_true", help="rebuild the DB from artifacts/")
    p.set_defaults(func=cmd_report)
    return parser


def _configure_logging(level: str | None) -> None:
    if level is None:
        try:
            level = get_settings().log_level
        except ConfigError:
            level = "INFO"
    logging.basicConfig(level=getattr(logging, level), stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)
    try:
        return int(args.func(args))
    except FactoryError as exc:
        return _error(exc)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


__all__ = ["build_parser", "build_run_config", "doctor_checks", "main", "scan_line_endings"]
