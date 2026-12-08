# Worked Example: Monday Outage vs. Safe Expand-and-Contract

The bundled `examples/monday-outage-migrations/` fixture contrasts a migration that causes a Monday morning outage against a clean expand-and-contract replacement.

## 1. Risky Migration (`002_risky_alter.sql`)

Command:

```shell
migratecheck demo --verbose --fail-on-risk
```

Observed findings:
- **MIG-01 (`FAIL`)**: `CREATE INDEX idx_orders_user_created ON orders (user_id, created_at);` acquires a `SHARE` lock without `CONCURRENTLY`.
- **MIG-02 (`FAIL`)**: `ALTER TABLE orders ADD COLUMN status TEXT NOT NULL;` fails in the disposable SQLite sandbox because populated rows have no default (`Cannot add a NOT NULL column with default value NULL`).
- **MIG-05 (`FAIL`)**: `ALTER TABLE users DROP COLUMN legacy_tier;` permanently destroys tier data.
- **Rollback Verdict (`IRREVERSIBLE_DATA_LOSS`)**: Even though `002_risky_alter.sql` includes a `-- +migrate Down` block running `ALTER TABLE users ADD COLUMN legacy_tier TEXT;`, recreating an empty column does not restore lost production values.

## 2. Safe Expand-and-Contract (`002_safe_expand_contract.sql`)

Command:

```shell
migratecheck scan \
  --migrations examples/monday-outage-migrations/001_baseline.sql examples/monday-outage-migrations/002_safe_expand_contract.sql \
  --seed examples/monday-outage-migrations/seed_synthetic.sql \
  --invariants examples/monday-outage-migrations/invariants.json \
  --fail-on-risk
```

Observed outcome:
- **Lock Grid**: `PASS` (uses `SET lock_timeout = '2s'`, nullable column add, predicated backfill `UPDATE ... WHERE`, `ADD CONSTRAINT ... NOT VALID` + `VALIDATE CONSTRAINT`, and `CREATE INDEX CONCURRENTLY`).
- **Sandbox Rehearsal**: `PASS` (all `min_rows`, `required_columns`, `non_null`, `unique`, `foreign_keys`, and `positive_order_amounts` invariants pass).
- **Rollback Verdict**: `SAFE_REVERSIBLE` (`PASS`), with explicit caveats reminding operators that small synthetic runs do not prove production lock duration.
