# PostgreSQL & SQL DDL Lock Hazard Reference

`migratecheck` checks eight deterministic lock and data-loss rules (`MIG-01` to `MIG-08`) and merges optional `squawk` findings when `squawk` is installed on `PATH`.

| Rule | Pattern Detected | Lock Level | Why It Breaks Production | Safe Expand-and-Contract Defusal |
| --- | --- | --- | --- | --- |
| `MIG-01` | `CREATE [UNIQUE] INDEX` without `CONCURRENTLY` | `SHARE` | Blocks all `INSERT`, `UPDATE`, and `DELETE` writes for the entire index build | Run `CREATE INDEX CONCURRENTLY` outside a transaction block |
| `MIG-02` | `ALTER TABLE ADD COLUMN ... NOT NULL` without `DEFAULT` (or volatile `DEFAULT`) | `ACCESS EXCLUSIVE` | Fails immediately on populated tables; volatile defaults rewrite the heap | Add nullable column, backfill in batches, add `CHECK (col IS NOT NULL) NOT VALID`, then `VALIDATE CONSTRAINT` |
| `MIG-03` | `ALTER TABLE ALTER COLUMN ... TYPE` | `ACCESS EXCLUSIVE` | Rewrites the entire heap and every index while blocking reads and writes | Add a new column, dual-write, backfill in batches, cut reads over, drop old column later |
| `MIG-04` | `ADD CONSTRAINT` (`CHECK`, `FOREIGN KEY`, `UNIQUE`) without `NOT VALID` | `ACCESS EXCLUSIVE` / `SHARE ROW EXCLUSIVE` | Full-table validation scan runs under a blocking table lock | Create with `NOT VALID` first, then run `ALTER TABLE ... VALIDATE CONSTRAINT` |
| `MIG-05` | `DROP TABLE`, `DROP COLUMN`, `TRUNCATE` | `ACCESS EXCLUSIVE` | Destroys data irreversibly and breaks live application pods | Stop readers first, soak for one release, take an archive snapshot, then drop in a separate contract migration |
| `MIG-06` | `UPDATE` or `DELETE` without `WHERE` | `ROW EXCLUSIVE` | Locks all rows at once, inflates dead tuples, and stalls autovacuum | Batch updates/deletes by primary key range (`WHERE id BETWEEN $1 AND $2`) |
| `MIG-07` | Explicit `LOCK TABLE` | `ACCESS EXCLUSIVE` | Queues every concurrent transaction behind a manual lock | Remove explicit `LOCK TABLE` and set `SET lock_timeout = '2s'` |
| `MIG-08` | `ALTER TABLE RENAME COLUMN` / `RENAME TO` | `ACCESS EXCLUSIVE` | Immediately breaks queries from older rolling-deploy application instances | Add replacement column or view, dual-write, switch readers, then retire legacy name |
