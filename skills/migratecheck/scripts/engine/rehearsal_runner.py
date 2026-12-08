"""Disposable DDL rehearsal runner (SQLite sandbox default + optional Docker Postgres)."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

from .ddl_risk_analyzer import split_sql_statements, split_up_down_sql
from .models import (
    InvariantCheck,
    RehearsalResult,
    STATUS_FAIL,
    STATUS_NOT_RUN,
    STATUS_PASS,
    STATUS_UNKNOWN,
    STATUS_WARNING,
    SchemaDiff,
    TargetDecision,
)

SYNTHETIC_CAVEAT = (
    "Synthetic rehearsal on small local datasets validates SQL syntax, constraints, and row invariants only; "
    "it CANNOT prove production lock duration, concurrent traffic blocking, or zero-downtime safety under production volume."
)


def translate_postgres_to_sqlite(stmt: str) -> tuple[str | None, dict[str, str] | None]:
    """Translate common PostgreSQL DDL/DML into SQLite-compatible SQL.

    Returns (translated_sql_or_None, special_emulation_dict_or_None).
    """
    norm = re.sub(r"\s+", " ", stmt).strip()
    upper = norm.upper()

    # Skip Postgres session GUCs and explicit transaction wrappers (runner manages transactions)
    if re.match(r"^SET\s+(?:LOCAL\s+)?(?:LOCK_TIMEOUT|STATEMENT_TIMEOUT|SEARCH_PATH)\b", upper):
        return None, None
    if upper in ("BEGIN", "COMMIT", "START TRANSACTION"):
        return None, None
    if re.match(r"^LOCK\s+(?:TABLE\s+)?", upper):
        return None, {"kind": "skip_lock_table", "raw": norm}

    # Emulate ALTER TABLE t VALIDATE CONSTRAINT c
    val_m = re.match(r"^ALTER\s+TABLE\s+([A-Za-z0-9_\"`]+)\s+VALIDATE\s+CONSTRAINT\s+([A-Za-z0-9_\"`]+)$", norm, re.IGNORECASE)
    if val_m:
        return None, {"kind": "validate_constraint", "table": val_m.group(1).strip('"`'), "constraint": val_m.group(2).strip('"`')}

    # Emulate ALTER TABLE t ADD CONSTRAINT c CHECK (...) [NOT VALID]
    chk_m = re.match(
        r"^ALTER\s+TABLE\s+([A-Za-z0-9_\"`]+)\s+ADD\s+(?:CONSTRAINT\s+([A-Za-z0-9_\"`]+)\s+)?CHECK\s*\((.+)\)(?:\s+NOT\s+VALID)?$",
        norm,
        re.IGNORECASE,
    )
    if chk_m:
        return None, {
            "kind": "add_check_constraint",
            "table": chk_m.group(1).strip('"`'),
            "constraint": (chk_m.group(2) or "unnamed_check").strip('"`'),
            "expr": chk_m.group(3).strip(),
            "not_valid": "NOT VALID" in upper,
        }

    # Emulate ALTER TABLE t ADD CONSTRAINT c FOREIGN KEY ...
    fk_m = re.match(
        r"^ALTER\s+TABLE\s+([A-Za-z0-9_\"`]+)\s+ADD\s+(?:CONSTRAINT\s+([A-Za-z0-9_\"`]+)\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s+REFERENCES\s+([A-Za-z0-9_\"`]+)\s*\(([^)]+)\)(?:\s+NOT\s+VALID)?$",
        norm,
        re.IGNORECASE,
    )
    if fk_m:
        return None, {
            "kind": "add_fk_constraint",
            "table": fk_m.group(1).strip('"`'),
            "constraint": (fk_m.group(2) or "unnamed_fk").strip('"`'),
            "column": fk_m.group(3).strip(' "`'),
            "ref_table": fk_m.group(4).strip('"`'),
            "ref_column": fk_m.group(5).strip(' "`'),
            "not_valid": "NOT VALID" in upper,
        }

    # Translate ALTER COLUMN TYPE -> SQLite cannot alter type in place; emulate check/note
    alt_type = re.match(
        r"^ALTER\s+TABLE\s+([A-Za-z0-9_\"`]+)\s+ALTER\s+(?:COLUMN\s+)?([A-Za-z0-9_\"`]+)\s+(?:SET\s+DATA\s+)?TYPE\s+(.+)$",
        norm,
        re.IGNORECASE,
    )
    if alt_type:
        return None, {
            "kind": "alter_column_type",
            "table": alt_type.group(1).strip('"`'),
            "column": alt_type.group(2).strip('"`'),
            "target_type": alt_type.group(3).strip(),
        }

    # Translate standard DDL tokens
    sql = norm
    sql = re.sub(r"\bCREATE\s+(UNIQUE\s+)?INDEX\s+CONCURRENTLY\b", r"CREATE \1INDEX", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bBIGSERIAL\s+PRIMARY\s+KEY\b", "INTEGER PRIMARY KEY AUTOINCREMENT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bSERIAL\s+PRIMARY\s+KEY\b", "INTEGER PRIMARY KEY AUTOINCREMENT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\b(?:BIGSERIAL|SERIAL)\b", "INTEGER", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bTIMESTAMPTZ\b|\bTIMESTAMP\s+WITH\s+TIME\s+ZONE\b", "TEXT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bVARCHAR\s*\(\s*\d+\s*\)", "TEXT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\b(?:UUID|JSONB|JSON)\b", "TEXT", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\b(?:NUMERIC|DECIMAL)\s*\([^)]+\)", "REAL", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bBOOLEAN\b", "INTEGER", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bNOW\s*\(\s*\)", "CURRENT_TIMESTAMP", sql, flags=re.IGNORECASE)
    return sql, None


def _snapshot_sqlite(conn: sqlite3.Connection) -> tuple[dict[str, list[str]], list[str], dict[str, int]]:
    tables: dict[str, list[str]] = {}
    indexes: list[str] = []
    row_counts: dict[str, int] = {}
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    table_names = [r[0] for r in cur.fetchall()]
    for t in table_names:
        cols_cur = conn.execute(f'PRAGMA table_info("{t}")')
        tables[t] = [row[1] for row in cols_cur.fetchall()]
        cnt = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        row_counts[t] = int(cnt)
    idx_cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    indexes = [r[0] for r in idx_cur.fetchall()]
    return tables, indexes, row_counts


def _compute_diff(
    before: tuple[dict[str, list[str]], list[str], dict[str, int]],
    after: tuple[dict[str, list[str]], list[str], dict[str, int]],
) -> SchemaDiff:
    b_tables, b_idx, b_rows = before
    a_tables, a_idx, a_rows = after

    tables_added = sorted(set(a_tables) - set(b_tables))
    tables_removed = sorted(set(b_tables) - set(a_tables))
    indexes_added = sorted(set(a_idx) - set(b_idx))

    cols_added: list[str] = []
    cols_removed: list[str] = []
    for t in sorted(set(b_tables) & set(a_tables)):
        for c in a_tables[t]:
            if c not in b_tables[t]:
                cols_added.append(f"{t}.{c}")
        for c in b_tables[t]:
            if c not in a_tables[t]:
                cols_removed.append(f"{t}.{c}")
    for t in tables_added:
        for c in a_tables[t]:
            cols_added.append(f"{t}.{c}")

    return SchemaDiff(
        tables_added=tables_added,
        tables_removed=tables_removed,
        columns_added=cols_added,
        columns_removed=cols_removed,
        indexes_added=indexes_added,
        row_counts_before=b_rows,
        row_counts_after=a_rows,
    )


def load_invariants_spec(path: Path | None) -> dict[str, Any]:
    if not path:
        return {}
    if not path.is_file():
        raise FileNotFoundError(f"Invariants file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def evaluate_sqlite_invariants(
    conn: sqlite3.Connection,
    spec: dict[str, Any],
    schema_after: dict[str, list[str]],
    row_counts_after: dict[str, int],
) -> list[InvariantCheck]:
    """Evaluate min_rows, required_columns, non_null, unique, foreign_keys, and custom SQL checks."""
    checks: list[InvariantCheck] = []

    for table, min_cnt in (spec.get("min_rows") or {}).items():
        actual_cnt = row_counts_after.get(table)
        if actual_cnt is None:
            checks.append(
                InvariantCheck(
                    name=f"min_rows:{table}",
                    table=table,
                    status=STATUS_FAIL,
                    expected=f">= {min_cnt}",
                    actual="missing table",
                    details="Table does not exist after migration.",
                )
            )
        else:
            ok = actual_cnt >= int(min_cnt)
            checks.append(
                InvariantCheck(
                    name=f"min_rows:{table}",
                    table=table,
                    status=STATUS_PASS if ok else STATUS_FAIL,
                    expected=f">= {min_cnt}",
                    actual=str(actual_cnt),
                    details="Row count preserved." if ok else "Row count dropped below minimum invariant.",
                )
            )

    for table, req_cols in (spec.get("required_columns") or {}).items():
        existing = set(schema_after.get(table, []))
        for col in req_cols:
            ok = col in existing
            checks.append(
                InvariantCheck(
                    name=f"required_column:{table}.{col}",
                    table=table,
                    status=STATUS_PASS if ok else STATUS_FAIL,
                    expected="present",
                    actual="present" if ok else "DROPPED/MISSING",
                    details="Column intact." if ok else f"Column '{col}' missing after migration (possible data loss).",
                )
            )

    for item in spec.get("non_null") or []:
        table = item["table"]
        col = item["column"]
        if table not in schema_after or col not in schema_after[table]:
            checks.append(
                InvariantCheck(
                    name=f"non_null:{table}.{col}",
                    table=table,
                    status=STATUS_FAIL,
                    expected="0 NULLs",
                    actual="missing column",
                    details=f"Target column {table}.{col} does not exist.",
                )
            )
            continue
        nulls = conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE "{col}" IS NULL').fetchone()[0]
        checks.append(
            InvariantCheck(
                name=f"non_null:{table}.{col}",
                table=table,
                status=STATUS_PASS if nulls == 0 else STATUS_FAIL,
                expected="0 NULLs",
                actual=f"{nulls} NULLs",
                details="All rows populated." if nulls == 0 else f"Found {nulls} NULL value(s).",
            )
        )

    for item in spec.get("unique") or []:
        table = item["table"]
        cols = item["columns"]
        col_list = ", ".join(f'"{c}"' for c in cols)
        if table not in schema_after or any(c not in schema_after[table] for c in cols):
            checks.append(
                InvariantCheck(
                    name=f"unique:{table}({','.join(cols)})",
                    table=table,
                    status=STATUS_FAIL,
                    expected="0 duplicates",
                    actual="missing column",
                    details="Target table or column missing.",
                )
            )
            continue
        dups = conn.execute(
            f'SELECT COUNT(*) FROM (SELECT {col_list} FROM "{table}" GROUP BY {col_list} HAVING COUNT(*) > 1)'
        ).fetchone()[0]
        checks.append(
            InvariantCheck(
                name=f"unique:{table}({','.join(cols)})",
                table=table,
                status=STATUS_PASS if dups == 0 else STATUS_FAIL,
                expected="0 duplicates",
                actual=f"{dups} duplicate groups",
                details="Uniqueness holds." if dups == 0 else f"Found {dups} duplicate key group(s).",
            )
        )

    for item in spec.get("foreign_keys") or []:
        table = item["table"]
        col = item["column"]
        ref_table = item["ref_table"]
        ref_col = item["ref_column"]
        if table not in schema_after or ref_table not in schema_after:
            checks.append(
                InvariantCheck(
                    name=f"fk:{table}.{col}->{ref_table}.{ref_col}",
                    table=table,
                    status=STATUS_FAIL,
                    expected="0 orphans",
                    actual="missing table",
                    details="Parent or child table missing.",
                )
            )
            continue
        orphans = conn.execute(
            f'SELECT COUNT(*) FROM "{table}" c WHERE c."{col}" IS NOT NULL '
            f'AND NOT EXISTS (SELECT 1 FROM "{ref_table}" p WHERE p."{ref_col}" = c."{col}")'
        ).fetchone()[0]
        checks.append(
            InvariantCheck(
                name=f"fk:{table}.{col}->{ref_table}.{ref_col}",
                table=table,
                status=STATUS_PASS if orphans == 0 else STATUS_FAIL,
                expected="0 orphans",
                actual=f"{orphans} orphan rows",
                details="Referential integrity holds." if orphans == 0 else f"Found {orphans} orphaned foreign key row(s).",
            )
        )

    for item in spec.get("checks") or []:
        cname = item["name"]
        sql = item["sql"]
        expect = item.get("expect", 0)
        table = item.get("table", "custom")
        try:
            actual = conn.execute(sql).fetchone()[0]
            ok = actual == expect
            checks.append(
                InvariantCheck(
                    name=cname,
                    table=table,
                    status=STATUS_PASS if ok else STATUS_FAIL,
                    expected=str(expect),
                    actual=str(actual),
                    details="Custom SQL invariant passed." if ok else "Custom SQL invariant mismatch.",
                )
            )
        except sqlite3.Error as err:
            checks.append(
                InvariantCheck(
                    name=cname,
                    table=table,
                    status=STATUS_FAIL,
                    expected=str(expect),
                    actual=f"SQL error: {err}",
                    details="Invariant query failed to execute.",
                )
            )

    return checks


def _execute_sql_file_sqlite(
    conn: sqlite3.Connection,
    sql_path: Path,
    pending_constraints: dict[tuple[str, str], dict[str, Any]],
) -> tuple[bool, str | None, str | None]:
    raw = sql_path.read_text(encoding="utf-8")
    up_sql, _ = split_up_down_sql(raw)
    stmts = split_sql_statements(up_sql)
    for stmt in stmts:
        translated, emulation = translate_postgres_to_sqlite(stmt)
        if emulation is not None:
            kind = emulation["kind"]
            if kind == "add_check_constraint":
                key = (emulation["table"], emulation["constraint"])
                pending_constraints[key] = emulation
                if not emulation["not_valid"]:
                    try:
                        bad = conn.execute(
                            f'SELECT COUNT(*) FROM "{emulation["table"]}" WHERE NOT ({emulation["expr"]})'
                        ).fetchone()[0]
                        if bad > 0:
                            return False, stmt, f"CHECK constraint '{emulation['constraint']}' violated by {bad} existing row(s)."
                    except sqlite3.Error as err:
                        return False, stmt, f"CHECK constraint error: {err}"
            elif kind == "add_fk_constraint":
                key = (emulation["table"], emulation["constraint"])
                pending_constraints[key] = emulation
                if not emulation["not_valid"]:
                    bad = conn.execute(
                        f'SELECT COUNT(*) FROM "{emulation["table"]}" c '
                        f'WHERE c."{emulation["column"]}" IS NOT NULL '
                        f'AND NOT EXISTS (SELECT 1 FROM "{emulation["ref_table"]}" p WHERE p."{emulation["ref_column"]}" = c."{emulation["column"]}")'
                    ).fetchone()[0]
                    if bad > 0:
                        return False, stmt, f"FOREIGN KEY constraint '{emulation['constraint']}' violated by {bad} orphan row(s)."
            elif kind == "validate_constraint":
                key = (emulation["table"], emulation["constraint"])
                spec = pending_constraints.get(key)
                if spec and spec["kind"] == "add_check_constraint":
                    bad = conn.execute(
                        f'SELECT COUNT(*) FROM "{spec["table"]}" WHERE NOT ({spec["expr"]})'
                    ).fetchone()[0]
                    if bad > 0:
                        return False, stmt, f"VALIDATE CONSTRAINT '{spec['constraint']}' failed on {bad} row(s)."
                elif spec and spec["kind"] == "add_fk_constraint":
                    bad = conn.execute(
                        f'SELECT COUNT(*) FROM "{spec["table"]}" c '
                        f'WHERE c."{spec["column"]}" IS NOT NULL '
                        f'AND NOT EXISTS (SELECT 1 FROM "{spec["ref_table"]}" p WHERE p."{spec["ref_column"]}" = c."{spec["column"]}")'
                    ).fetchone()[0]
                    if bad > 0:
                        return False, stmt, f"VALIDATE CONSTRAINT '{spec['constraint']}' failed on {bad} orphan row(s)."
            continue

        if translated is None:
            continue

        try:
            conn.execute(translated)
        except sqlite3.Error as err:
            return False, stmt, str(err)
    return True, None, None


def run_rehearsal(
    migration_files: list[Path],
    target: TargetDecision,
    *,
    baseline_file: Path | None = None,
    seed_file: Path | None = None,
    invariants_file: Path | None = None,
    dry_run: bool = False,
) -> RehearsalResult:
    """Run ordered migrations on disposable synthetic data or return NOT_RUN when static/dry-run."""
    if not target.allowed:
        return RehearsalResult(
            status=STATUS_FAIL,
            engine=target.engine,
            dry_run=dry_run,
            error_message=target.reason,
            caveats=[SYNTHETIC_CAVEAT],
        )

    if dry_run or target.engine == "static":
        return RehearsalResult(
            status=STATUS_NOT_RUN,
            engine=target.engine,
            dry_run=True,
            caveats=[
                "Dry-run / static-only mode selected; zero SQL statements were executed.",
                SYNTHETIC_CAVEAT,
            ],
        )

    if target.engine == "postgres-docker":
        return _run_postgres_docker_rehearsal(
            migration_files,
            target,
            baseline_file=baseline_file,
            seed_file=seed_file,
            invariants_file=invariants_file,
        )

    # Default: ephemeral SQLite sandbox
    t0 = time.perf_counter()
    db_arg = ":memory:"
    if target.target_dsn and target.target_dsn != "sqlite:///:memory:":
        db_arg = target.target_dsn[len("sqlite:///") :] if target.target_dsn.startswith("sqlite:///") else target.target_dsn

    conn = sqlite3.connect(db_arg)
    conn.execute("PRAGMA foreign_keys = ON;")
    pending_constraints: dict[tuple[str, str], dict[str, Any]] = {}
    executed: list[str] = []
    failed_file: str | None = None
    failed_stmt: str | None = None
    error_msg: str | None = None

    try:
        # 1. Baseline schema if provided separately
        if baseline_file is not None:
            ok, f_stmt, f_err = _execute_sql_file_sqlite(conn, baseline_file, pending_constraints)
            if not ok:
                return RehearsalResult(
                    status=STATUS_FAIL,
                    engine="sqlite",
                    dry_run=False,
                    executed_files=executed,
                    failed_file=baseline_file.name,
                    failed_statement=f_stmt,
                    error_message=f"Baseline execution failed: {f_err}",
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    caveats=[SYNTHETIC_CAVEAT],
                )
            executed.append(baseline_file.name)

        # 2. If no separate baseline_file, and first migration is 001_baseline / creates tables BEFORE seed_file,
        # apply first migration when seed_file is given and baseline_file is None so seed has tables!
        remaining_migrations = list(migration_files)
        if baseline_file is None and seed_file is not None and remaining_migrations:
            first = remaining_migrations.pop(0)
            ok, f_stmt, f_err = _execute_sql_file_sqlite(conn, first, pending_constraints)
            if not ok:
                return RehearsalResult(
                    status=STATUS_FAIL,
                    engine="sqlite",
                    dry_run=False,
                    executed_files=executed,
                    failed_file=first.name,
                    failed_statement=f_stmt,
                    error_message=f_err,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    caveats=[SYNTHETIC_CAVEAT],
                )
            executed.append(first.name)

        # 3. Synthetic seed data
        if seed_file is not None:
            ok, f_stmt, f_err = _execute_sql_file_sqlite(conn, seed_file, pending_constraints)
            if not ok:
                return RehearsalResult(
                    status=STATUS_FAIL,
                    engine="sqlite",
                    dry_run=False,
                    executed_files=executed,
                    failed_file=seed_file.name,
                    failed_statement=f_stmt,
                    error_message=f"Seed execution failed: {f_err}",
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    caveats=[SYNTHETIC_CAVEAT],
                )
            executed.append(seed_file.name)

        before_snap = _snapshot_sqlite(conn)

        # 4. Target migrations under rehearsal
        for mpath in remaining_migrations:
            ok, f_stmt, f_err = _execute_sql_file_sqlite(conn, mpath, pending_constraints)
            if not ok:
                failed_file = mpath.name
                failed_stmt = f_stmt
                error_msg = f_err
                break
            executed.append(mpath.name)

        after_snap = _snapshot_sqlite(conn)
        diff = _compute_diff(before_snap, after_snap)

        inv_spec = load_invariants_spec(invariants_file)
        invariants = evaluate_sqlite_invariants(conn, inv_spec, after_snap[0], after_snap[2])

        # Also check FK integrity across entire SQLite DB
        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_violations:
            invariants.append(
                InvariantCheck(
                    name="sqlite_pragma_foreign_key_check",
                    table=str(fk_violations[0][0]),
                    status=STATUS_FAIL,
                    expected="0 FK violations",
                    actual=f"{len(fk_violations)} violation(s)",
                    details="PRAGMA foreign_key_check reported broken referential integrity.",
                )
            )
        elif inv_spec:
            invariants.append(
                InvariantCheck(
                    name="sqlite_pragma_foreign_key_check",
                    table="*",
                    status=STATUS_PASS,
                    expected="0 FK violations",
                    actual="0 violations",
                    details="PRAGMA foreign_key_check passed.",
                )
            )

        if failed_file is not None or any(i.status == STATUS_FAIL for i in invariants):
            status = STATUS_FAIL
        elif any(i.status == STATUS_WARNING for i in invariants):
            status = STATUS_WARNING
        else:
            status = STATUS_PASS

        return RehearsalResult(
            status=status,
            engine="sqlite",
            dry_run=False,
            executed_files=executed,
            failed_file=failed_file,
            failed_statement=failed_stmt,
            error_message=error_msg,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            invariants=invariants,
            schema_diff=diff,
            caveats=[SYNTHETIC_CAVEAT],
        )
    finally:
        conn.close()


def _run_postgres_docker_rehearsal(
    migration_files: list[Path],
    target: TargetDecision,
    *,
    baseline_file: Path | None = None,
    seed_file: Path | None = None,
    invariants_file: Path | None = None,
) -> RehearsalResult:
    """Optional adapter using psql against an authorized disposable local Docker Postgres container."""
    psql_bin = shutil.which("psql")
    if not psql_bin:
        return RehearsalResult(
            status=STATUS_UNKNOWN,
            engine="postgres-docker",
            dry_run=False,
            error_message="psql CLI not found on PATH; install postgresql-client or use --engine sqlite.",
            caveats=[SYNTHETIC_CAVEAT],
        )

    ordered: list[Path] = []
    if baseline_file:
        ordered.append(baseline_file)
    remaining = list(migration_files)
    if baseline_file is None and seed_file and remaining:
        ordered.append(remaining.pop(0))
    if seed_file:
        ordered.append(seed_file)
    ordered.extend(remaining)

    t0 = time.perf_counter()
    executed: list[str] = []
    for fpath in ordered:
        proc = subprocess.run(
            [psql_bin, target.target_dsn, "-v", "ON_ERROR_STOP=1", "-f", str(fpath)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            return RehearsalResult(
                status=STATUS_FAIL,
                engine="postgres-docker",
                dry_run=False,
                executed_files=executed,
                failed_file=fpath.name,
                error_message=(proc.stderr or proc.stdout or "psql execution failed").strip()[:400],
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                caveats=[SYNTHETIC_CAVEAT],
            )
        executed.append(fpath.name)

    return RehearsalResult(
        status=STATUS_PASS,
        engine="postgres-docker",
        dry_run=False,
        executed_files=executed,
        duration_ms=(time.perf_counter() - t0) * 1000.0,
        caveats=[SYNTHETIC_CAVEAT],
    )
