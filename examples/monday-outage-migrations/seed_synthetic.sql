-- Synthetic disposable seed records (no real customer data)
INSERT INTO users (id, email, legacy_tier) VALUES
    (1, 'alice@synthetic.local', 'pro'),
    (2, 'bob@synthetic.local', 'free'),
    (3, 'carol@synthetic.local', 'enterprise'),
    (4, 'dave@synthetic.local', 'pro');

INSERT INTO orders (id, user_id, amount_cents) VALUES
    (101, 1, 4900),
    (102, 1, 1900),
    (103, 2, 1200),
    (104, 3, 29900),
    (105, 4, 4900);
