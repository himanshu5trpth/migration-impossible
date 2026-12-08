-- Safe expand-and-contract migration: lock_timeout guard, nullable add, backfill, NOT VALID, CONCURRENTLY.
SET lock_timeout = '2s';

ALTER TABLE orders ADD COLUMN status TEXT;

UPDATE orders SET status = 'settled' WHERE status IS NULL;

ALTER TABLE orders ADD CONSTRAINT chk_orders_status_not_null CHECK (status IS NOT NULL) NOT VALID;

ALTER TABLE orders VALIDATE CONSTRAINT chk_orders_status_not_null;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_orders_user_created ON orders (user_id, created_at);

ALTER TABLE users ADD COLUMN tier_v2 TEXT;

UPDATE users SET tier_v2 = COALESCE(legacy_tier, 'free') WHERE tier_v2 IS NULL;
