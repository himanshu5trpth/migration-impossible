"""Ordered SQL migration scanner and PostgreSQL/SQL DDL risk analyzer."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Iterable

from .models import LockHazard, STATUS_FAIL, STATUS_WARNING

DOWN_MARKERS = re.compile(
    r"^\s*--\s*(?:\+migrate\s+down|down\s*migration|====*\s*down\s*====*|down)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

UP_MARKER = re.compile(
    r"^\s*--\s*(?:\+migrate\s+up|up\s*migration|====*\s*up\s*====*)\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def split_up_down_sql(sql_text: str) -> tuple[str, str | None]:
    """Split a migration file into forward (UP) SQL and optional DOWN SQL."""
    m = DOWN_MARKERS.search(sql_text)
    if not m:
        return UP_MARKER.sub("", sql_text), None
    up_part = UP_MARKER.sub("", sql_text[: m.start()])
    down_part = sql_text[m.end() :]
    return up_part, down_part


def strip_sql_comments(sql: str) -> str:
    """Remove -- and /* */ comments while preserving string literals."""
    out: list[str] = []
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if in_single:
            out.append(ch)
            if ch == "'" and nxt == "'":
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            out.append(ch)
            if ch == '"' and nxt == '"':
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            out.append(ch)
            i += 1
            continue
        if ch == "-" and nxt == "-":
            nl = sql.find("\n", i)
            if nl == -1:
                break
            out.append("\n")
            i = nl + 1
            continue
        if ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                break
            out.append(" ")
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def split_sql_statements(sql_text: str) -> list[str]:
    """Split SQL text on top-level semicolons, respecting strings, comments, and $$ blocks."""
    cleaned = strip_sql_comments(sql_text)
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(cleaned)
    in_single = False
    in_double = False
    dollar_tag: str | None = None

    while i < n:
        ch = cleaned[i]
        nxt = cleaned[i + 1] if i + 1 < n else ""

        if dollar_tag is not None:
            if cleaned.startswith(dollar_tag, i):
                buf.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
                continue
            buf.append(ch)
            i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "'" and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(ch)
            if ch == '"' and nxt == '"':
                buf.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "$":
            m = re.match(r"^\$[A-Za-z0-9_]*\$", cleaned[i:])
            if m:
                dollar_tag = m.group(0)
                buf.append(dollar_tag)
                i += len(dollar_tag)
                continue

        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def discover_migrations(paths: Iterable[str | Path]) -> list[Path]:
    """Resolve and deterministically sort forward SQL migration files."""
    collected: list[Path] = []
    seen: set[Path] = set()

    for item in paths:
        p = Path(item)
        if not p.exists():
            raise FileNotFoundError(f"Migration path not found: {p}")
        if p.is_file():
            resolved = p.resolve()
            if resolved not in seen:
                seen.add(resolved)
                collected.append(p)
        elif p.is_dir():
            sql_files = sorted(
                (
                    f
                    for f in p.iterdir()
                    if f.is_file()
                    and f.suffix.lower() == ".sql"
                    and not f.name.lower().startswith("seed")
                    and not f.name.lower().endswith(".down.sql")
                    and not f.name.lower().endswith("_seed.sql")
                ),
                key=lambda f: f.name.lower(),
            )
            for f in sql_files:
                resolved = f.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    collected.append(f)

    if not collected:
        raise FileNotFoundError("No SQL migration files found in the specified path(s).")
    return collected


def _compact_snippet(stmt: str, limit: int = 120) -> str:
    flat = re.sub(r"\s+", " ", stmt).strip()
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def analyze_statement(stmt: str, migration_file: str, stmt_idx: int, counter_start: int) -> list[LockHazard]:
    """Evaluate a single SQL statement against DDL lock and data-loss rules."""
    hazards: list[LockHazard] = []
    norm = re.sub(r"\s+", " ", stmt).strip()
    upper = norm.upper()

    def add_hazard(
        rule_id: str,
        severity: str,
        lock_level: str,
        title: str,
        explanation: str,
        remediation: str,
        *,
        blocks_reads: bool = False,
        blocks_writes: bool = False,
        table_rewrite: bool = False,
        data_loss: bool = False,
    ) -> None:
        hid = f"HAZ-{counter_start + len(hazards):03d}"
        hazards.append(
            LockHazard(
                hazard_id=hid,
                rule_id=rule_id,
                severity=severity,
                lock_level=lock_level,
                migration_file=migration_file,
                statement_index=stmt_idx,
                sql_snippet=_compact_snippet(norm),
                title=title,
                explanation=explanation,
                remediation=remediation,
                source="native",
                blocks_reads=blocks_reads,
                blocks_writes=blocks_writes,
                table_rewrite=table_rewrite,
                data_loss=data_loss,
            )
        )

    # MIG-01: CREATE INDEX without CONCURRENTLY
    if re.match(r"^CREATE\s+(?:UNIQUE\s+)?INDEX\b", upper) and " CONCURRENTLY " not in f" {upper} ":
        add_hazard(
            "MIG-01",
            STATUS_FAIL,
            "SHARE",
            "Index creation without CONCURRENTLY",
            "Standard CREATE INDEX acquires a SHARE lock, blocking all INSERT, UPDATE, and DELETE writes until the index build finishes.",
            "Use CREATE INDEX CONCURRENTLY (outside a transaction block) so reads and writes continue during the build.",
            blocks_writes=True,
        )

    # MIG-02: ALTER TABLE ... ADD [COLUMN] ... NOT NULL without safe default/backfill
    if re.match(r"^ALTER\s+TABLE\b", upper):
        add_col_match = re.search(
            r"\bADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?([A-Z0-9_\"`.]+)\s+(.+)$",
            upper,
        )
        # Ensure we don't misclassify ADD CONSTRAINT / ADD PRIMARY KEY / ADD CHECK / ADD UNIQUE / ADD FOREIGN KEY
        if add_col_match and not re.match(r"^(?:CONSTRAINT|PRIMARY|UNIQUE|CHECK|FOREIGN|EXCLUDE)\b", add_col_match.group(1)):
            col_def = add_col_match.group(2)
            has_not_null = bool(re.search(r"\bNOT\s+NULL\b", col_def))
            has_default = bool(re.search(r"\bDEFAULT\b", col_def))
            if has_not_null and not has_default:
                add_hazard(
                    "MIG-02",
                    STATUS_FAIL,
                    "ACCESS EXCLUSIVE",
                    "ADD COLUMN NOT NULL without DEFAULT or backfill",
                    "Adding a NOT NULL column without a DEFAULT fails immediately on non-empty tables and acquires ACCESS EXCLUSIVE lock.",
                    "Add the column as nullable first, backfill in small batches, then add a CHECK (col IS NOT NULL) NOT VALID constraint and VALIDATE CONSTRAINT.",
                    blocks_reads=True,
                    blocks_writes=True,
                )
            elif has_default and re.search(r"\b(?:RANDOM|UUID_GENERATE_V4|GEN_RANDOM_UUID|CLOCK_TIMESTAMP|TIMEOFDAY)\s*\(", col_def):
                add_hazard(
                    "MIG-02",
                    STATUS_WARNING,
                    "ACCESS EXCLUSIVE",
                    "ADD COLUMN with volatile DEFAULT expression",
                    "A volatile DEFAULT function forces a full table rewrite under ACCESS EXCLUSIVE lock in PostgreSQL.",
                    "Add the column nullable, populate values in batched UPDATE statements, and set the DEFAULT for future inserts.",
                    blocks_reads=True,
                    blocks_writes=True,
                    table_rewrite=True,
                )

    # MIG-03: ALTER TABLE ... ALTER COLUMN ... TYPE (full table rewrite)
    if re.match(r"^ALTER\s+TABLE\b", upper) and re.search(
        r"\bALTER\s+(?:COLUMN\s+)?[A-Z0-9_\"`.]+\s+(?:SET\s+DATA\s+)?TYPE\b", upper
    ):
        add_hazard(
            "MIG-03",
            STATUS_FAIL,
            "ACCESS EXCLUSIVE",
            "ALTER COLUMN TYPE triggers full table rewrite",
            "Changing column type usually rewrites the entire heap and every dependent index while holding ACCESS EXCLUSIVE lock.",
            "Use expand-and-contract: add a new column, dual-write in app code, backfill in batches, swap reads, and retire the old column later.",
            blocks_reads=True,
            blocks_writes=True,
            table_rewrite=True,
        )

    # MIG-04: ADD CONSTRAINT without NOT VALID
    if re.match(r"^ALTER\s+TABLE\b", upper) and re.search(
        r"\bADD\s+(?:CONSTRAINT\s+[A-Z0-9_\"`.]+\s+)?(?:CHECK|FOREIGN\s+KEY|UNIQUE|PRIMARY\s+KEY|EXCLUDE)\b",
        upper,
    ):
        if " NOT VALID" not in upper and " USING INDEX " not in upper:
            add_hazard(
                "MIG-04",
                STATUS_FAIL,
                "ACCESS EXCLUSIVE",
                "ADD CONSTRAINT without NOT VALID",
                "Validating a new CHECK or FOREIGN KEY inline scans the entire table while blocking concurrent writes (and reads for CHECK).",
                "Use ADD CONSTRAINT ... NOT VALID (fast metadata lock) followed by ALTER TABLE ... VALIDATE CONSTRAINT ... in a separate step.",
                blocks_reads=("CHECK" in upper),
                blocks_writes=True,
            )

    # MIG-05: DROP TABLE / DROP COLUMN / TRUNCATE (irreversible data loss)
    if re.match(r"^DROP\s+TABLE\b", upper) or re.match(r"^TRUNCATE\b", upper):
        add_hazard(
            "MIG-05",
            STATUS_FAIL,
            "ACCESS EXCLUSIVE",
            "Destructive DROP TABLE or TRUNCATE statement",
            "Immediately destroys table rows under an ACCESS EXCLUSIVE lock; down scripts recreating an empty table cannot recover deleted data.",
            "Archive or shadow-rename the table first, stop all readers/writers, take a verified snapshot, and drop only in a dedicated contract phase.",
            blocks_reads=True,
            blocks_writes=True,
            data_loss=True,
        )
    elif re.match(r"^ALTER\s+TABLE\b", upper) and re.search(r"\bDROP\s+(?:COLUMN\s+)?", upper):
        # Verify DROP COLUMN rather than DROP CONSTRAINT / DROP DEFAULT
        if not re.search(r"\bDROP\s+(?:CONSTRAINT|DEFAULT)\b", upper):
            add_hazard(
                "MIG-05",
                STATUS_FAIL,
                "ACCESS EXCLUSIVE",
                "Destructive ALTER TABLE DROP COLUMN",
                "Dropping a column permanently discards existing cell values and breaks older application instances still reading that column.",
                "Stop reading/writing the column first, soak for one release with a backup/archive, and only drop in the final contract migration.",
                blocks_reads=True,
                blocks_writes=True,
                data_loss=True,
            )

    # MIG-06: Unbatched UPDATE or DELETE without WHERE clause
    if re.match(r"^UPDATE\b", upper) and " WHERE " not in f" {upper} ":
        add_hazard(
            "MIG-06",
            STATUS_FAIL,
            "ROW EXCLUSIVE",
            "Unbatched full-table UPDATE without WHERE",
            "Updating every row in one transaction locks all rows simultaneously, balloons dead tuples, and can exhaust I/O and autovacuum capacity.",
            "Batch updates by primary key range (WHERE id BETWEEN $1 AND $2) with small commits.",
            blocks_writes=True,
        )
    elif re.match(r"^DELETE\s+FROM\b", upper) and " WHERE " not in f" {upper} ":
        add_hazard(
            "MIG-06",
            STATUS_FAIL,
            "ROW EXCLUSIVE",
            "Unbatched full-table DELETE without WHERE",
            "Deleting every row without a WHERE predicate holds row locks across the whole table, generates massive WAL, and destroys data irreversibly.",
            "Batch deletes by primary key window or archive first; avoid full-table unguarded DELETE inside schema migrations.",
            blocks_writes=True,
            data_loss=True,
        )

    # MIG-07: Explicit LOCK TABLE
    if re.match(r"^LOCK\s+(?:TABLE\s+)?", upper):
        add_hazard(
            "MIG-07",
            STATUS_FAIL,
            "ACCESS EXCLUSIVE",
            "Explicit LOCK TABLE statement",
            "Explicitly locking a table stalls queued queries and risks cascading connection-pool exhaustion.",
            "Remove explicit LOCK TABLE and rely on short lock_timeout retries with online expand-and-contract DDL.",
            blocks_reads=True,
            blocks_writes=True,
        )

    # MIG-08: RENAME COLUMN / RENAME TABLE
    if re.match(r"^ALTER\s+TABLE\b", upper) and re.search(r"\bRENAME\s+(?:COLUMN\s+|TO\s+)", upper):
        add_hazard(
            "MIG-08",
            STATUS_WARNING,
            "ACCESS EXCLUSIVE",
            "In-place RENAME breaks running application code",
            "Renaming a column or table under an ACCESS EXCLUSIVE lock immediately breaks in-flight queries from the previous app deployment.",
            "Add the new column/view, dual-write and backfill, cut reads over, and drop the legacy name in a later contract step.",
            blocks_reads=True,
            blocks_writes=True,
        )

    return hazards


def detect_squawk() -> str | None:
    """Return path to optional squawk binary if installed."""
    return shutil.which("squawk")


def run_optional_squawk(migration_files: list[Path], counter_start: int) -> tuple[bool, list[LockHazard]]:
    """Invoke squawk --reporter json if available on PATH; return (used, extra_hazards)."""
    squawk_bin = detect_squawk()
    if not squawk_bin:
        return False, []
    try:
        proc = subprocess.run(
            [squawk_bin, "--reporter", "json", *[str(p) for p in migration_files]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, []

    raw = (proc.stdout or "").strip()
    if not raw:
        return True, []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return True, []

    extra: list[LockHazard] = []
    items = parsed if isinstance(parsed, list) else parsed.get("violations", []) if isinstance(parsed, dict) else []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        rule_name = str(item.get("rule_name") or item.get("rule") or "squawk")
        msg = str(item.get("message") or item.get("help") or "Squawk DDL warning")
        fname = str(item.get("file") or item.get("filename") or (migration_files[0].name if migration_files else "migration.sql"))
        extra.append(
            LockHazard(
                hazard_id=f"SQK-{counter_start + idx:03d}",
                rule_id=f"SQUAWK:{rule_name}",
                severity=STATUS_WARNING,
                lock_level="LOCK_HAZARD",
                migration_file=Path(fname).name,
                statement_index=int(item.get("line", 0) or 0),
                sql_snippet=str(item.get("snippet") or "")[:120],
                title=f"Squawk: {rule_name}",
                explanation=msg,
                remediation=str(item.get("help") or "Review squawk rule guidance before deploying."),
                source="squawk",
                blocks_writes=True,
            )
        )
    return True, extra


def analyze_migrations(
    migration_files: list[Path],
    *,
    use_squawk: bool = True,
) -> tuple[list[LockHazard], bool]:
    """Scan ordered SQL migrations and return (hazards, squawk_used)."""
    hazards: list[LockHazard] = []
    for path in migration_files:
        raw_sql = path.read_text(encoding="utf-8")
        up_sql, _ = split_up_down_sql(raw_sql)
        stmts = split_sql_statements(up_sql)
        for idx, stmt in enumerate(stmts, start=1):
            found = analyze_statement(stmt, path.name, idx, len(hazards) + 1)
            hazards.extend(found)

    squawk_used = False
    if use_squawk and migration_files:
        squawk_used, squawk_hazards = run_optional_squawk(migration_files, len(hazards) + 1)
        hazards.extend(squawk_hazards)

    return hazards, squawk_used
