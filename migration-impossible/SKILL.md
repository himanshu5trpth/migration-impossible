---
name: migratecheck
description: "Audit SQL and PostgreSQL schema migrations for table locks, destructive data loss, constraint failures, and irreversible rollbacks before deployment. Rehearses ordered migrations against disposable synthetic data in an isolated SQLite or disposable Docker PostgreSQL sandbox while failing closed against production or cloud DSNs. Use when reviewing DDL migrations, planning expand-and-contract rollouts, or running /migratecheck."
---

# Migration Impossible (`/migratecheck`)

*Your database is not a test subject.*

Migration Impossible (`migratecheck`) acts like a trench-coat DBA defusing DDL laser grids. It scans ordered SQL migrations for table-locking hazards and destructive drops, blocks production and cloud hosts fail-closed, rehearses migrations against synthetic seed data in an ephemeral sandbox, and classifies rollback irreversibility before merge.

## Short Command and Host Syntax

- **Terminal CLI**: `migratecheck --help` (or `python <skill-dir>/scripts/migratecheck.py --help`)
- **Antigravity**: `/migratecheck`
- **Claude**: `/migration-impossible:migratecheck`
- **ChatGPT / Codex**: Mention `Migration Impossible` or `$migratecheck` with the migration path

## Four-Stage Defusal Workflow

### 1. Gate the Target (`target_guard`)
Never point `migratecheck` at a real database. The execution guard permits only:
- Static inspection (`--engine static` or `--dry-run`)
- Ephemeral in-memory or temp-directory SQLite (`--engine sqlite`, default)
- Explicit localhost Docker PostgreSQL (`--engine postgres-docker --disposable-docker` or `MIGRATECHECK_DISPOSABLE=1`)

Production and cloud endpoints (`rds.amazonaws.com`, `supabase`, `neon.tech`, remote IPs, or unverified `DATABASE_URL`) are rejected fail-closed with exit code `2`.

### 2. Scan the DDL Laser Grid (`risk` / `scan`)
Run static lock and data-loss checks across ordered SQL files:

```shell
python <skill-dir>/scripts/migratecheck.py risk --migrations path/to/migrations --fail-on-risk
```

Consult `references/postgres-lock-hazards.md` for every lock rule (`MIG-01` through `MIG-08`) and optional `squawk` CLI integration.

### 3. Rehearse on Disposable Synthetic Data (`rehearse` / `integrity`)
Execute ordered migrations against synthetic seed SQL and verify row, `NULL`, `UNIQUE`, foreign-key, and required-column invariants:

```shell
python <skill-dir>/scripts/migratecheck.py scan \
  --migrations 001_baseline.sql 002_safe_expand_contract.sql \
  --seed seed_synthetic.sql \
  --invariants invariants.json \
  --format html --output dossier.html
```

Synthetic rehearsal validates SQL syntax, constraints, and row invariants on small test datasets. It does **not** prove production lock duration or zero-downtime behavior at production table scale.

### 4. Classify Rollback & Expand-and-Contract (`rollback-plan`)
Evaluate down-migrations and classify destructive drops (`DROP TABLE`, `DROP COLUMN`, `TRUNCATE`, unguarded `DELETE`) as `IRREVERSIBLE_DATA_LOSS` even when a down script recreates an empty column shell. Consult `references/worked-example.md` for the Monday Outage walkthrough.

## Offline Demo

Run the bundled Monday Outage rehearsal anytime with zero external dependencies:

```shell
python <skill-dir>/scripts/migratecheck.py demo --verbose
```
