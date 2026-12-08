"""Rollback irreversibility classifier and expand-and-contract planner."""

from __future__ import annotations

import re
from pathlib import Path

from .ddl_risk_analyzer import split_sql_statements, split_up_down_sql
from .models import (
    LockHazard,
    ROLLBACK_EXPAND_CONTRACT,
    ROLLBACK_IRREVERSIBLE,
    ROLLBACK_SAFE,
    RollbackStep,
    RollbackVerdict,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_WARNING,
)
from .rehearsal_runner import SYNTHETIC_CAVEAT


def _find_down_sql(migration_path: Path, inline_down: str | None) -> tuple[str | None, str]:
    if inline_down and inline_down.strip():
        return inline_down, "inline -- DOWN block present"
    candidates = [
        migration_path.with_suffix(".down.sql"),
        migration_path.parent / f"{migration_path.stem}.down.sql",
    ]
    if migration_path.name.endswith(".up.sql"):
        candidates.insert(0, migration_path.parent / migration_path.name.replace(".up.sql", ".down.sql"))
    for cand in candidates:
        if cand.is_file():
            return cand.read_text(encoding="utf-8"), f"paired file {cand.name} present"
    return None, "no down-migration found"


def plan_rollback(migration_files: list[Path], hazards: list[LockHazard]) -> RollbackVerdict:
    """Assess rollback safety, flag IRREVERSIBLE_DATA_LOSS, and build expand-and-contract plan."""
    steps: list[RollbackStep] = []
    has_irreversible = False
    has_forward_only = False

    hazards_by_file: dict[str, list[LockHazard]] = {}
    for h in hazards:
        hazards_by_file.setdefault(h.migration_file, []).append(h)

    for mpath in migration_files:
        raw = mpath.read_text(encoding="utf-8")
        up_sql, inline_down = split_up_down_sql(raw)
        down_sql, down_status = _find_down_sql(mpath, inline_down)
        file_hazards = hazards_by_file.get(mpath.name, [])
        up_stmts = split_sql_statements(up_sql)

        destructive_ops: list[str] = []
        for stmt in up_stmts:
            upper = re.sub(r"\s+", " ", stmt).strip().upper()
            if re.match(r"^DROP\s+TABLE\b", upper):
                destructive_ops.append("DROP TABLE")
            elif re.match(r"^TRUNCATE\b", upper):
                destructive_ops.append("TRUNCATE")
            elif re.match(r"^ALTER\s+TABLE\b", upper) and re.search(r"\bDROP\s+(?:COLUMN\s+)?", upper):
                if not re.search(r"\bDROP\s+(?:CONSTRAINT|DEFAULT)\b", upper):
                    destructive_ops.append("DROP COLUMN")
            elif re.match(r"^DELETE\s+FROM\b", upper) and " WHERE " not in f" {upper} ":
                destructive_ops.append("unguarded DELETE")

        if destructive_ops or any(h.data_loss for h in file_hazards):
            has_irreversible = True
            ops_label = ", ".join(sorted(set(destructive_ops))) or "destructive data drop"
            if down_sql:
                reason = (
                    f"{ops_label} permanently discards cell/table data. A down-migration ({down_status}) "
                    "may recreate an empty schema shell, but it CANNOT restore lost row values."
                )
            else:
                reason = f"{ops_label} permanently discards row data with zero recovery path inside SQL."
            repair = [
                "Move destructive DROP/TRUNCATE out of this release into a separate Contract migration.",
                "Export an encrypted pre-drop archive snapshot and confirm 0 live readers for at least one full release cycle.",
                "Use expand-and-contract: add replacement column, dual-write, backfill in batches, cut reads over, then retire legacy schema.",
            ]
            steps.append(
                RollbackStep(
                    migration_file=mpath.name,
                    classification=ROLLBACK_IRREVERSIBLE,
                    reason=reason,
                    down_sql_status=down_status,
                    forward_repair_plan=repair,
                )
            )
            continue

        needs_expand = any(
            h.rule_id in ("MIG-01", "MIG-02", "MIG-03", "MIG-04", "MIG-06", "MIG-07", "MIG-08")
            for h in file_hazards
        )
        if needs_expand:
            has_forward_only = True
            repair = [
                "Phase 1 (Expand): Add nullable columns or shadow columns without table rewrites; set lock_timeout = '2s'.",
                "Phase 2 (Backfill & Index): Backfill rows in primary-key batches, create indexes CONCURRENTLY, add constraints NOT VALID then VALIDATE CONSTRAINT.",
                "Phase 3 (Contract): After application reads switch cleanly and soak period passes, drop legacy columns in a subsequent release.",
            ]
            steps.append(
                RollbackStep(
                    migration_file=mpath.name,
                    classification=ROLLBACK_EXPAND_CONTRACT,
                    reason="Locking or table-rewriting DDL detected; replace in-place alter with multi-phase forward repair.",
                    down_sql_status=down_status,
                    forward_repair_plan=repair,
                )
            )
        else:
            steps.append(
                RollbackStep(
                    migration_file=mpath.name,
                    classification=ROLLBACK_SAFE,
                    reason="Additive or online-safe DDL detected with no destructive row loss.",
                    down_sql_status=down_status,
                    forward_repair_plan=[
                        "Keep forward-only rollout or apply inverse additive cleanup if feature flags revert.",
                    ],
                )
            )

    if has_irreversible:
        overall_class = ROLLBACK_IRREVERSIBLE
        status = STATUS_FAIL
    elif has_forward_only:
        overall_class = ROLLBACK_EXPAND_CONTRACT
        status = STATUS_WARNING
    else:
        overall_class = ROLLBACK_SAFE
        status = STATUS_PASS

    checklist = [
        "[ ] Set explicit SET lock_timeout = '2s' and statement_timeout = '30s' before metadata alters.",
        "[ ] Expand: add new nullable columns or shadow tables without volatile defaults.",
        "[ ] Dual-write from application code and backfill historical rows in primary-key batches.",
        "[ ] Build indexes with CREATE INDEX CONCURRENTLY outside transaction blocks.",
        "[ ] Add CHECK / FOREIGN KEY constraints with NOT VALID, then run VALIDATE CONSTRAINT separately.",
        "[ ] Contract only in a later release after snapshot backup and zero-reader verification.",
    ]

    return RollbackVerdict(
        status=status,
        overall_classification=overall_class,
        steps=steps,
        expand_contract_checklist=checklist,
        caveats=[
            SYNTHETIC_CAVEAT,
            "Rollback scripts that recreate dropped columns or tables produce empty nulls, not recovered production rows.",
        ],
    )
