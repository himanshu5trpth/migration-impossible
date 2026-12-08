-- +migrate Up
-- Risky Monday outage migration: blocks writes, fails NOT NULL on populated rows, and drops legacy data.
CREATE INDEX idx_orders_user_created ON orders (user_id, created_at);

ALTER TABLE orders ADD COLUMN status TEXT NOT NULL;

ALTER TABLE users DROP COLUMN legacy_tier;

-- +migrate Down
-- Even with a down migration, recreating an empty column cannot recover deleted tier values!
ALTER TABLE users ADD COLUMN legacy_tier TEXT;
ALTER TABLE orders DROP COLUMN status;
DROP INDEX idx_orders_user_created;
