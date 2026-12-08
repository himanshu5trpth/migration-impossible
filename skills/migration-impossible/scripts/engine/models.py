"""Core data models and 5-state taxonomy for Migration Impossible (`migratecheck`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PROJECT_NAME = "Migration Impossible"
ALIAS = "migratecheck"
VERSION = "0.1.0"

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_WARNING = "WARNING"
STATUS_NOT_RUN = "NOT_RUN"
STATUS_UNKNOWN = "UNKNOWN"

VALID_STATUSES = (
    STATUS_PASS,
    STATUS_FAIL,
    STATUS_WARNING,
    STATUS_NOT_RUN,
    STATUS_UNKNOWN,
)

ROLLBACK_SAFE = "SAFE_REVERSIBLE"
ROLLBACK_EXPAND_CONTRACT = "EXPAND_CONTRACT_FORWARD_ONLY"
ROLLBACK_IRREVERSIBLE = "IRREVERSIBLE_DATA_LOSS"
ROLLBACK_UNKNOWN = "UNKNOWN"


def combine_statuses(statuses: list[str]) -> str:
    """Reduce a list of 5-state statuses using fail-closed severity order."""
    if not statuses:
        return STATUS_NOT_RUN
    if STATUS_FAIL in statuses:
        return STATUS_FAIL
    if STATUS_WARNING in statuses:
        return STATUS_WARNING
    if STATUS_UNKNOWN in statuses:
        return STATUS_UNKNOWN
    if STATUS_PASS in statuses:
        return STATUS_PASS
    return STATUS_NOT_RUN


@dataclass
class TargetDecision:
    """Result of the fail-closed disposable target execution guard."""

    allowed: bool
    engine: str
    target_dsn: str
    reason: str
    is_disposable: bool
    blocked_host: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "engine": self.engine,
            "target_dsn": self.target_dsn,
            "reason": self.reason,
            "is_disposable": self.is_disposable,
            "blocked_host": self.blocked_host,
        }


@dataclass
class LockHazard:
    """Single DDL/DML lock or data-loss finding."""

    hazard_id: str
    rule_id: str
    severity: str
    lock_level: str
    migration_file: str
    statement_index: int
    sql_snippet: str
    title: str
    explanation: str
    remediation: str
    source: str = "native"
    blocks_reads: bool = False
    blocks_writes: bool = False
    table_rewrite: bool = False
    data_loss: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "hazard_id": self.hazard_id,
            "rule_id": self.rule_id,
            "severity": self.severity,
            "lock_level": self.lock_level,
            "migration_file": self.migration_file,
            "statement_index": self.statement_index,
            "sql_snippet": self.sql_snippet,
            "title": self.title,
            "explanation": self.explanation,
            "remediation": self.remediation,
            "source": self.source,
            "blocks_reads": self.blocks_reads,
            "blocks_writes": self.blocks_writes,
            "table_rewrite": self.table_rewrite,
            "data_loss": self.data_loss,
        }


@dataclass
class InvariantCheck:
    """Single row/constraint/schema invariant evaluation result."""

    name: str
    table: str
    status: str
    expected: str
    actual: str
    details: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "table": self.table,
            "status": self.status,
            "expected": self.expected,
            "actual": self.actual,
            "details": self.details,
        }


@dataclass
class SchemaDiff:
    """Before/after schema and row-count diff across rehearsal."""

    tables_added: list[str] = field(default_factory=list)
    tables_removed: list[str] = field(default_factory=list)
    columns_added: list[str] = field(default_factory=list)
    columns_removed: list[str] = field(default_factory=list)
    indexes_added: list[str] = field(default_factory=list)
    row_counts_before: dict[str, int] = field(default_factory=dict)
    row_counts_after: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tables_added": self.tables_added,
            "tables_removed": self.tables_removed,
            "columns_added": self.columns_added,
            "columns_removed": self.columns_removed,
            "indexes_added": self.indexes_added,
            "row_counts_before": self.row_counts_before,
            "row_counts_after": self.row_counts_after,
        }


@dataclass
class RehearsalResult:
    """Outcome of running ordered migrations against disposable synthetic data."""

    status: str
    engine: str
    dry_run: bool
    executed_files: list[str] = field(default_factory=list)
    failed_file: str | None = None
    failed_statement: str | None = None
    error_message: str | None = None
    duration_ms: float = 0.0
    invariants: list[InvariantCheck] = field(default_factory=list)
    schema_diff: SchemaDiff = field(default_factory=SchemaDiff)
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "engine": self.engine,
            "dry_run": self.dry_run,
            "executed_files": self.executed_files,
            "failed_file": self.failed_file,
            "failed_statement": self.failed_statement,
            "error_message": self.error_message,
            "duration_ms": round(self.duration_ms, 2),
            "invariants": [inv.to_dict() for inv in self.invariants],
            "schema_diff": self.schema_diff.to_dict(),
            "caveats": self.caveats,
        }


@dataclass
class RollbackStep:
    """Per-migration rollback & irreversibility assessment."""

    migration_file: str
    classification: str
    reason: str
    down_sql_status: str
    forward_repair_plan: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "migration_file": self.migration_file,
            "classification": self.classification,
            "reason": self.reason,
            "down_sql_status": self.down_sql_status,
            "forward_repair_plan": self.forward_repair_plan,
        }


@dataclass
class RollbackVerdict:
    """Overall rollback safety and expand-and-contract plan."""

    status: str
    overall_classification: str
    steps: list[RollbackStep] = field(default_factory=list)
    expand_contract_checklist: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "overall_classification": self.overall_classification,
            "steps": [s.to_dict() for s in self.steps],
            "expand_contract_checklist": self.expand_contract_checklist,
            "caveats": self.caveats,
        }


@dataclass
class MigrateReport:
    """Complete DDL Rehearsal Dossier report."""

    command: str
    migrations_source: str
    migration_files: list[str]
    target_decision: TargetDecision
    overall_status: str
    mission_verdict: str
    briefing_quip: str
    risk_score: int
    hazards: list[LockHazard]
    rehearsal: RehearsalResult
    rollback: RollbackVerdict
    squawk_used: bool = False
    caveats: list[str] = field(default_factory=list)
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "command": self.command,
            "migrations_source": self.migrations_source,
            "migration_files": self.migration_files,
            "target_decision": self.target_decision.to_dict(),
            "overall_status": self.overall_status,
            "mission_verdict": self.mission_verdict,
            "briefing_quip": self.briefing_quip,
            "risk_score": self.risk_score,
            "squawk_used": self.squawk_used,
            "hazards": [h.to_dict() for h in self.hazards],
            "rehearsal": self.rehearsal.to_dict(),
            "rollback": self.rollback.to_dict(),
            "caveats": self.caveats,
            "timestamp": self.timestamp,
        }
