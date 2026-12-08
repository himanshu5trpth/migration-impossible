#!/usr/bin/env python3
"""Migration Impossible (`migratecheck`) — Trench-coat DDL safety & rehearsal CLI."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from engine.ddl_risk_analyzer import analyze_migrations, detect_squawk, discover_migrations
from engine.models import (
    ALIAS,
    MigrateReport,
    PROJECT_NAME,
    ROLLBACK_IRREVERSIBLE,
    RehearsalResult,
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    STATUS_WARNING,
    VERSION,
    combine_statuses,
)
from engine.rehearsal_runner import SYNTHETIC_CAVEAT, run_rehearsal
from engine.reporters import render_html_dossier, render_json, render_markdown, render_terminal
from engine.rollback_planner import plan_rollback
from engine.target_guard import evaluate_target

HOST_TARGETS = {
    "claude": Path(".claude") / "skills" / "migratecheck",
    "antigravity": Path(".agents") / "skills" / "migratecheck",
    "codex": Path(".codex") / "skills" / "migratecheck",
    "cursor": Path(".cursor") / "skills" / "migratecheck",
}


def _find_demo_dir() -> Path | None:
    candidates = [
        SCRIPT_DIR.parent.parent / "examples" / "monday-outage-migrations",
        SCRIPT_DIR.parent / "examples" / "monday-outage-migrations",
        SCRIPT_DIR.parent.parent.parent / "examples" / "monday-outage-migrations",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def _find_skill_source() -> Path:
    candidates = [
        Path.cwd() / "skills" / "migratecheck",
        SCRIPT_DIR.parent,
        SCRIPT_DIR.parent.parent / "skills" / "migratecheck",
    ]
    for parent in SCRIPT_DIR.parents:
        candidates.append(parent / "skills" / "migratecheck")
        candidates.append(parent / "skill")
    for cand in candidates:
        if (cand / "SKILL.md").is_file():
            return cand
    raise FileNotFoundError("Could not locate bundled SKILL.md directory.")


def _load_config(path_str: str | None) -> dict[str, Any]:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"Config file not found: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _write_or_print(text: str, output_path: str | None, *, dry_run: bool = False) -> None:
    if output_path:
        if dry_run:
            print(f"[dry-run] Would write {len(text)} bytes to {output_path}")
            return
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"Wrote dossier to {out}")
    else:
        sys.stdout.write(text)


def _add_common_flags(p: argparse.ArgumentParser, *, is_subparser: bool = False) -> None:
    sup = argparse.SUPPRESS
    p.add_argument(
        "--migrations",
        "-m",
        nargs="+",
        default=sup if is_subparser else None,
        help="Ordered migration SQL file(s) or directory.",
    )
    p.add_argument("--baseline", default=sup if is_subparser else None, help="Optional baseline schema SQL file.")
    p.add_argument("--seed", default=sup if is_subparser else None, help="Optional synthetic seed SQL file.")
    p.add_argument("--invariants", default=sup if is_subparser else None, help="Optional invariants.json specification.")
    p.add_argument("--target-dsn", default=sup if is_subparser else None, help="Disposable sandbox DSN (strictly guarded).")
    p.add_argument(
        "--disposable-docker",
        action="store_true",
        default=sup if is_subparser else False,
        help="Explicitly confirm localhost Docker PostgreSQL target is throwaway.",
    )
    p.add_argument(
        "--engine",
        choices=["static", "sqlite", "postgres-docker"],
        default=sup if is_subparser else None,
        help="Execution sandbox engine (default: sqlite for rehearsal, static for risk).",
    )
    p.add_argument(
        "--fail-on-risk",
        action="store_true",
        default=sup if is_subparser else False,
        help="Exit with code 1 on FAIL hazards, invariant failures, or IRREVERSIBLE_DATA_LOSS.",
    )
    p.add_argument("--config", metavar="FILE", default=sup if is_subparser else None, help="Load JSON config defaults.")
    p.add_argument("--output", "-o", metavar="FILE", default=sup if is_subparser else None, help="Write report to FILE.")
    p.add_argument(
        "--format",
        "-f",
        choices=["terminal", "json", "markdown", "html"],
        default=sup if is_subparser else None,
        help="Output format (default: terminal).",
    )
    p.add_argument("--verbose", "-v", action="store_true", default=sup if is_subparser else False, help="Detailed dossier.")
    p.add_argument("--quiet", "-q", action="store_true", default=sup if is_subparser else False, help="One-line summary.")
    p.add_argument(
        "--dry-run",
        action="store_true",
        default=sup if is_subparser else False,
        help="Static inspection only; skip SQL execution and file writes.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=ALIAS,
        description=(
            f"{PROJECT_NAME} v{VERSION} — Trench-coat DBA defusing DDL laser grids. "
            "Blocks production targets fail-closed, catches table locks statically, rehearses on disposable data, "
            "and flags irreversible data loss."
        ),
    )
    parser.add_argument("--version", action="version", version=f"{PROJECT_NAME} ({ALIAS}) {VERSION}")
    _add_common_flags(parser, is_subparser=False)

    sub_common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(sub_common, is_subparser=True)

    sub = parser.add_subparsers(dest="command", required=True)

    for cname, chelp in (
        ("scan", "Run full DDL laser-grid scan, disposable rehearsal, and rollback check."),
        ("risk", "Run static DDL lock and data-loss analysis without executing SQL."),
        ("rehearse", "Execute ordered migrations on synthetic seed data in a disposable sandbox."),
        ("integrity", "Verify post-migration row, NULL, UNIQUE, FK, and schema invariants."),
        ("rollback-plan", "Classify rollback irreversibility and emit an expand-and-contract checklist."),
        ("report", "Generate a DDL Rehearsal Dossier in terminal, JSON, Markdown, or HTML."),
    ):
        sp = sub.add_parser(cname, parents=[sub_common], help=chelp)
        sp.add_argument("target", nargs="*", help="Optional migration SQL file(s) or directory.")

    sub.add_parser("demo", parents=[sub_common], help="Run the bundled Monday Outage rehearsal demo.")

    p_host = sub.add_parser("install-host", parents=[sub_common], help="Install portable /migratecheck skill into a host.")
    p_host.add_argument("host", choices=sorted(HOST_TARGETS), help="Target AI host (claude, antigravity, codex, cursor).")
    p_host.add_argument("--workspace", default=".", help="Workspace directory path (default: .).")

    sub.add_parser("doctor", parents=[sub_common], help="Inspect Python, SQLite, optional squawk/docker, and fixtures.")

    return parser


def _compute_score_and_verdict(
    hazards: list[Any],
    rehearsal: RehearsalResult,
    rollback_class: str,
    target_allowed: bool,
) -> tuple[int, str, str, str]:
    if not target_allowed:
        return (
            0,
            STATUS_FAIL,
            "ABORTED — NON-DISPOSABLE TARGET BLOCKED",
            "Nice try, pal. Trench-coat DBAs do not cut wires on live production clusters.",
        )

    score = 100
    fail_h = sum(1 for h in hazards if h.severity == STATUS_FAIL)
    warn_h = sum(1 for h in hazards if h.severity == STATUS_WARNING)
    score -= fail_h * 22
    score -= warn_h * 8
    if rehearsal.status == STATUS_FAIL:
        score -= 25
    elif rehearsal.status == STATUS_WARNING:
        score -= 10
    if rollback_class == ROLLBACK_IRREVERSIBLE:
        score -= 15
    score = max(0, min(100, score))

    statuses = [h.severity for h in hazards] + [rehearsal.status]
    if rollback_class == ROLLBACK_IRREVERSIBLE:
        statuses.append(STATUS_FAIL)
    overall = combine_statuses(statuses)
    if overall == STATUS_NOT_RUN and not hazards:
        overall = STATUS_PASS if rehearsal.dry_run else STATUS_NOT_RUN

    if overall == STATUS_FAIL:
        return (
            score,
            STATUS_FAIL,
            "MISSION ABORTED — LOCK & DATA-LOSS TRIPWIRES",
            "That migration walks straight into an ACCESS EXCLUSIVE laser grid. Defuse it before merge.",
        )
    if overall == STATUS_WARNING:
        return (
            score,
            STATUS_WARNING,
            "CAUTION — MANUAL INTERLOCK REQUIRED",
            "No instant outage on the grid, yet one wrong lock timeout could still jam traffic.",
        )
    if rehearsal.dry_run:
        return (
            score,
            STATUS_PASS if fail_h == 0 else STATUS_FAIL,
            "STATIC RECON CLEAR (SANDBOX NOT EXECUTED)",
            "Laser grid looks quiet on paper. Run without --dry-run to test real synthetic rows.",
        )
    return (
        score,
        STATUS_PASS,
        "LASER GRID CLEARED — READY FOR STAGING",
        "Clean expand-and-contract footwork. Even the night-vision goggles stayed calm.",
    )


def _run_pipeline(
    *,
    command: str,
    migration_inputs: list[str],
    baseline: str | None,
    seed: str | None,
    invariants: str | None,
    engine: str,
    target_dsn: str | None,
    disposable_docker: bool,
    dry_run: bool,
) -> MigrateReport:
    migration_files = discover_migrations(migration_inputs)
    baseline_path = Path(baseline) if baseline else None
    seed_path = Path(seed) if seed else None
    inv_path = Path(invariants) if invariants else None

    effective_engine = "static" if (command in ("risk", "rollback-plan") and engine == "auto") else (
        "sqlite" if engine == "auto" else engine
    )
    target_decision = evaluate_target(
        effective_engine,
        target_dsn,
        disposable_docker=disposable_docker,
    )

    hazards, squawk_used = analyze_migrations(migration_files, use_squawk=True)
    rehearsal = run_rehearsal(
        migration_files,
        target_decision,
        baseline_file=baseline_path,
        seed_file=seed_path,
        invariants_file=inv_path,
        dry_run=dry_run or (effective_engine == "static"),
    )
    rollback = plan_rollback(migration_files, hazards)

    score, overall, verdict, quip = _compute_score_and_verdict(
        hazards,
        rehearsal,
        rollback.overall_classification,
        target_decision.allowed,
    )

    caveats = [SYNTHETIC_CAVEAT]
    if not squawk_used:
        caveats.append("Optional 'squawk' CLI not found on PATH; native zero-dependency DDL scanner ran.")
    if dry_run or effective_engine == "static":
        caveats.append("Static-only mode: SQL statements were inspected without executing against a database.")

    source_label = ", ".join(str(p) for p in migration_inputs)
    return MigrateReport(
        command=command,
        migrations_source=source_label,
        migration_files=[p.name for p in migration_files],
        target_decision=target_decision,
        overall_status=overall,
        mission_verdict=verdict,
        briefing_quip=quip,
        risk_score=score,
        hazards=hazards,
        rehearsal=rehearsal,
        rollback=rollback,
        squawk_used=squawk_used,
        caveats=caveats,
        timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = _load_config(args.config)
    except (FileNotFoundError, json.JSONDecodeError) as err:
        sys.stderr.write(f"Configuration error: {err}\n")
        return 2

    cmd = args.command
    fmt = (args.format or cfg.get("format") or "terminal").lower()
    output_path = args.output or cfg.get("output")
    verbose = bool(args.verbose or cfg.get("verbose", False))
    quiet = bool(args.quiet or cfg.get("quiet", False))
    dry_run = bool(args.dry_run)
    fail_on_risk = bool(args.fail_on_risk or cfg.get("fail_on_risk", False))
    engine = args.engine or cfg.get("engine") or "auto"
    target_dsn = args.target_dsn if args.target_dsn is not None else cfg.get("target_dsn")
    disposable_docker = bool(args.disposable_docker or cfg.get("disposable_docker", False))
    baseline = args.baseline or cfg.get("baseline")
    seed = args.seed or cfg.get("seed")
    invariants = args.invariants or cfg.get("invariants")

    if cmd == "doctor":
        demo_dir = _find_demo_dir()
        info = {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "platform": platform.platform(),
            "zero_dependency_core": True,
            "optional_squawk": detect_squawk() or "not installed",
            "optional_docker": shutil.which("docker") or "not installed",
            "optional_psql": shutil.which("psql") or "not installed",
            "demo_fixture": str(demo_dir) if demo_dir else "missing",
            "mig_disposable_env": os.environ.get("MIGRATECHECK_DISPOSABLE") == "1",
        }
        if fmt == "json":
            _write_or_print(json.dumps(info, indent=2) + "\n", output_path, dry_run=dry_run)
        else:
            lines = [
                f"{PROJECT_NAME} ({ALIAS} v{VERSION}) — Agent Gear Check",
                f"  Python            : {info['python']} ({platform.system()})",
                f"  SQLite Sandbox    : {info['sqlite']} (built-in stdlib)",
                f"  Zero-Dep Core     : OK (stdlib SQL parser + target guard)",
                f"  Optional squawk   : {info['optional_squawk']}",
                f"  Optional docker   : {info['optional_docker']}",
                f"  Optional psql     : {info['optional_psql']}",
                f"  Demo Fixture      : {info['demo_fixture']}",
            ]
            _write_or_print("\n".join(lines) + "\n", output_path, dry_run=dry_run)
        return 0

    if cmd == "install-host":
        try:
            src_skill = _find_skill_source()
        except FileNotFoundError as err:
            sys.stderr.write(f"Error: {err}\n")
            return 2
        dest = Path(args.workspace).resolve() / HOST_TARGETS[args.host]
        if dry_run:
            print(f"[dry-run] Would copy portable /migratecheck skill from {src_skill} to {dest}")
            return 0
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(
            src_skill,
            dest,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"),
        )
        print(f"Installed /{ALIAS} skill for {args.host} into {dest}")
        return 0

    if cmd == "demo":
        demo_dir = _find_demo_dir()
        if not demo_dir:
            sys.stderr.write("Error: bundled examples/monday-outage-migrations directory not found.\n")
            return 2
        migration_inputs = [
            str(demo_dir / "001_baseline.sql"),
            str(demo_dir / "002_risky_alter.sql"),
        ]
        seed = seed or str(demo_dir / "seed_synthetic.sql")
        invariants = invariants or str(demo_dir / "invariants.json")
    else:
        pos_targets = list(getattr(args, "target", []) or [])
        flag_migs = list(args.migrations or []) if args.migrations else []
        cfg_migs = list(cfg.get("migrations") or []) if cfg.get("migrations") else []
        migration_inputs = flag_migs or pos_targets or cfg_migs
        if not migration_inputs:
            sys.stderr.write("Error: provide migration path(s) via positional argument or --migrations.\n")
            return 2

    try:
        report = _run_pipeline(
            command=cmd,
            migration_inputs=migration_inputs,
            baseline=baseline,
            seed=seed,
            invariants=invariants,
            engine=engine,
            target_dsn=target_dsn,
            disposable_docker=disposable_docker,
            dry_run=dry_run,
        )
    except (FileNotFoundError, json.JSONDecodeError, ValueError) as err:
        sys.stderr.write(f"Input error: {err}\n")
        return 2

    if fmt == "json":
        rendered = render_json(report)
    elif fmt == "markdown":
        rendered = render_markdown(report)
    elif fmt == "html":
        rendered = render_html_dossier(report)
    else:
        rendered = render_terminal(report, verbose=verbose, quiet=quiet)

    _write_or_print(rendered, output_path, dry_run=dry_run)

    if not report.target_decision.allowed:
        return 2
    if fail_on_risk and report.overall_status == STATUS_FAIL:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
