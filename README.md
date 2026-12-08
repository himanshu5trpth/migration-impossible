<div align="center">

<img src="assets/logo.png" alt="Migration Impossible logo" width="220" />

# Migration Impossible

*Your database is not a test subject.*

[![MIT license](https://img.shields.io/badge/license-MIT-287c65)](LICENSE) [![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-4268b2)](#status) [![Platforms](https://img.shields.io/badge/platforms-ChatGPT%20%7C%20Codex%20%7C%20Claude%20%7C%20Antigravity-6957a0)](#platform-packages) [![CI workflow](https://img.shields.io/badge/CI-unittest-3b82f6)](.github/workflows/ci.yml)

</div>

Migration Impossible (`migratecheck` / `/migratecheck`) inspects ordered SQL migrations before merge. It blocks production and cloud hosts fail-closed, detects PostgreSQL and SQL lock hazards statically, rehearses DDL against disposable synthetic data, verifies row invariants, and marks destructive drops as `IRREVERSIBLE_DATA_LOSS` even when a down script recreates an empty column shell.

## Why it matters and who benefits

Schema migrations fail in two predictable ways: an `ACCESS EXCLUSIVE` lock stalls live traffic during a deploy, or a `DROP COLUMN` wipes rows that a rollback script cannot restore. Catching both problems on synthetic rows inside CI costs milliseconds instead of a Monday outage.

- **Backend and database engineers** flag unconcurrent index builds, `ADD COLUMN ... NOT NULL` failures, full-table `ALTER COLUMN TYPE` rewrites, and missing `NOT VALID` constraint gates before pull request approval.
- **DevOps and CI maintainers** gate migration folders with `--fail-on-risk`, JSON reports, and an offline dark-mode HTML **DDL Rehearsal Dossier** while blocking any accidental connection to RDS, Supabase, Neon, or remote hosts.
- **Students and research developers** test schema changes against local synthetic seeds in SQLite with zero external packages installed.

## How it works

![Migration Impossible quick overview](assets/overview.png)

## See it run

![Migration Impossible terminal and DDL Rehearsal Dossier walkthrough](assets/demo.gif)

[Read the full recorded command transcript](assets/demo-transcript.txt)

## Platform packages

| Platform | Skill location | Invocation |
| --- | --- | --- |
| Claude | `skills/migratecheck/SKILL.md` with `.claude-plugin/plugin.json` | `/migration-impossible:migratecheck` where plugin skills are supported |
| Antigravity | `skills/migratecheck/SKILL.md` with `plugin.json` | `/migratecheck` where skill slash commands are supported |
| ChatGPT / Codex | `skills/migration-impossible/SKILL.md` with `plugin.json` | Mention `Migration Impossible` or `$migratecheck` with the migration path |
| GitHub / CLI | `migration-impossible/SKILL.md` with runtime, launchers, and tests | Run `migratecheck --help` locally or load the skill in a compatible host |

The core runtime requires Python 3.10 or newer and zero third-party packages. When `squawk` is present on `PATH`, `migratecheck` merges its findings automatically; when `psql` is present, `--engine postgres-docker --disposable-docker` enables rehearsal against an explicit throwaway local Docker PostgreSQL container.

## Install from GitHub or direct download

One repository works for **Claude**, **Antigravity**, **ChatGPT / Codex**, and local CLI use.

```shell
# Claude (run inside Claude)
/plugin marketplace add himanshu5trpth/migration-impossible
/plugin install migration-impossible@migration-impossible-marketplace

# Antigravity (Windows PowerShell)
git clone https://github.com/himanshu5trpth/migration-impossible.git "$HOME\.gemini\config\plugins\migration-impossible"

# Antigravity (macOS / Linux)
git clone https://github.com/himanshu5trpth/migration-impossible.git ~/.gemini/config/plugins/migration-impossible

# ChatGPT / Codex (Windows PowerShell)
git clone https://github.com/himanshu5trpth/migration-impossible.git "$HOME\.codex\skills\migration-impossible"

# Local CLI install via pip (zero third-party runtime dependencies)
git clone https://github.com/himanshu5trpth/migration-impossible.git
cd migration-impossible
python -m pip install .
migratecheck --help

# Direct ZIP download
curl -L -o migration-impossible.zip https://github.com/himanshu5trpth/migration-impossible/archive/refs/heads/main.zip
```

After extracting the ZIP archive, run `python migration-impossible/scripts/migratecheck.py --help` or add the folder to `PATH` to call `migratecheck.cmd` on Windows and `sh ./migratecheck` on macOS or Linux. Copy the portable skill into any project workspace with `migratecheck install-host antigravity --workspace /path/to/project` (or `claude`, `codex`, `cursor`).

## Quick start

Run the bundled Monday Outage demo against `examples/monday-outage-migrations/` first:

```shell
migratecheck --help
migratecheck --version
migratecheck doctor
migratecheck demo --verbose
migratecheck scan --migrations examples/monday-outage-migrations/001_baseline.sql examples/monday-outage-migrations/002_safe_expand_contract.sql --seed examples/monday-outage-migrations/seed_synthetic.sql --invariants examples/monday-outage-migrations/invariants.json --fail-on-risk
migratecheck scan --migrations examples/monday-outage-migrations/001_baseline.sql examples/monday-outage-migrations/002_safe_expand_contract.sql --seed examples/monday-outage-migrations/seed_synthetic.sql --invariants examples/monday-outage-migrations/invariants.json --format html --output dossier.html
migratecheck rollback-plan --migrations examples/monday-outage-migrations/002_risky_alter.sql --format markdown
```

## Detailed workflow

![Migration Impossible full component architecture](assets/architecture.png)

1. **Gate the target (`target_guard.py`)**: Inspects `--engine`, `--target-dsn`, and `DATABASE_URL` before opening any connection. It permits `static`, `sqlite-memory`, temp-directory SQLite files, and localhost Docker PostgreSQL only when `--disposable-docker` or `MIGRATECHECK_DISPOSABLE=1` is set. Cloud endpoints (`rds.amazonaws.com`, `supabase`, `neon.tech`, remote IPs) exit fail-closed with code `2`.
2. **Scan the DDL laser grid (`ddl_risk_analyzer.py`)**: Strips SQL comments, separates `-- +migrate Up` from `-- +migrate Down`, and checks eight deterministic rules (`MIG-01` through `MIG-08`). When `squawk` exists on `PATH`, it appends parsed `squawk --reporter json` findings without failing when `squawk` is absent.
3. **Rehearse on disposable synthetic data (`rehearsal_runner.py`)**: Translates common PostgreSQL DDL/DML constructs into an ephemeral SQLite sandbox by default (or runs `psql` against an authorized local Docker container). It captures before/after table schemas and row counts, checks `min_rows`, `required_columns`, `non_null`, `unique`, `foreign_keys`, and custom SQL invariants from `invariants.json`, and skips execution cleanly under `--dry-run`.
4. **Classify rollback and render the dossier (`rollback_planner.py` + `reporters.py`)**: Labels destructive statements as `IRREVERSIBLE_DATA_LOSS` even when a down script recreates empty columns, builds a 6-step expand-and-contract checklist, and emits terminal briefings, JSON, Markdown, or the offline dark-mode HTML **DDL Rehearsal Dossier** with explicit synthetic-volume caveats.

## Eight DDL rules and rollback taxonomy

| Rule | Pattern detected | Lock level | Expand-and-contract repair |
| --- | --- | --- | --- |
| `MIG-01` | `CREATE [UNIQUE] INDEX` without `CONCURRENTLY` | `SHARE` | Run `CREATE INDEX CONCURRENTLY` outside a transaction block |
| `MIG-02` | `ADD COLUMN ... NOT NULL` without `DEFAULT` (or volatile default) | `ACCESS EXCLUSIVE` | Add nullable column, backfill in batches, add `CHECK ... NOT VALID` |
| `MIG-03` | `ALTER COLUMN ... TYPE` | `ACCESS EXCLUSIVE` | Add new column, dual-write, backfill, swap reads, retire old column |
| `MIG-04` | `ADD CONSTRAINT` without `NOT VALID` | `ACCESS EXCLUSIVE` | Create constraint `NOT VALID` first, then run `VALIDATE CONSTRAINT` |
| `MIG-05` | `DROP TABLE`, `DROP COLUMN`, or `TRUNCATE` | `ACCESS EXCLUSIVE` | Archive data, stop readers for one release, drop in a contract phase |
| `MIG-06` | `UPDATE` or `DELETE` without `WHERE` | `ROW EXCLUSIVE` | Batch DML by primary key range with small commits |
| `MIG-07` | Explicit `LOCK TABLE` | `ACCESS EXCLUSIVE` | Remove manual lock and guard DDL with `SET lock_timeout = '2s'` |
| `MIG-08` | `RENAME COLUMN` or `RENAME TO` | `ACCESS EXCLUSIVE` | Add new column or view, dual-write, switch readers, then retire old name |

Every run returns one of five statuses: `PASS`, `FAIL`, `WARNING`, `NOT_RUN`, or `UNKNOWN`. Small synthetic rehearsals verify SQL syntax, constraints, and row invariants only; they never prove production lock duration or zero-downtime rollout under real table volume.

## Commands and options

| Command | Purpose |
| --- | --- |
| `migratecheck scan [PATH...]` | Run target guard, static DDL scan, sandbox rehearsal, and rollback check |
| `migratecheck risk [PATH...]` | Run static DDL lock and data-loss checks without executing SQL |
| `migratecheck rehearse [PATH...]` | Execute ordered SQL migrations against synthetic seed data |
| `migratecheck integrity [PATH...]` | Evaluate `invariants.json` and before/after column/row preservation |
| `migratecheck rollback-plan [PATH...]` | Classify rollback irreversibility and print expand-and-contract steps |
| `migratecheck report [PATH...]` | Format the DDL Rehearsal Dossier as `terminal`, `json`, `markdown`, or `html` |
| `migratecheck demo` | Run the bundled Monday Outage rehearsal (`examples/monday-outage-migrations/`) |
| `migratecheck install-host HOST --workspace DIR` | Copy the portable `/migratecheck` skill into `claude`, `antigravity`, `codex`, or `cursor` |
| `migratecheck doctor` | Check Python, built-in SQLite, optional `squawk` / `docker` / `psql`, and fixtures |

Supported options: `--migrations`, `--baseline`, `--seed`, `--invariants`, `--target-dsn`, `--disposable-docker`, `--engine {static,sqlite,postgres-docker}`, `--fail-on-risk`, `--config`, `--output`, `--format {terminal,json,markdown,html}`, `--verbose`, `--quiet`, `--dry-run`, `--help`, `--version`.

## Testing

Run the standard-library test suite from the repository root:

```shell
python -m unittest discover -s tests -v
```

## Status

Version 0.1.0 is verified with `unittest` on Python 3.11 in the `smk` Conda environment with zero third-party runtime dependencies. A GitHub Actions CI matrix for Python 3.10, 3.11, and 3.12 lives in `.github/workflows/ci.yml`.

## License

MIT. Copyright (c) 2026 Himanshu Tripathi.
