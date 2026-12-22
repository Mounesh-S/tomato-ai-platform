-- A small mock shop for the refund agent. Ages are kept as "days ago" so the demo cases keep
-- behaving the same however long after seeding they are tried.
CREATE TABLE shop_customers (
    id    text PRIMARY KEY,
    name  text NOT NULL,
    phone text NOT NULL UNIQUE,
    email text NOT NULL
);

CREATE TABLE shop_orders (
    id                  text PRIMARY KEY,
    customer_id         text NOT NULL REFERENCES shop_customers (id),
    status              text NOT NULL CHECK (status IN ('delivered', 'in_transit', 'cancelled')),
    total_paise         bigint NOT NULL CHECK (total_paise > 0),
    ordered_days_ago    integer NOT NULL CHECK (ordered_days_ago >= 0),
    delivered_days_ago  integer CHECK (delivered_days_ago >= 0),
    delivery_delay_days integer NOT NULL DEFAULT 0 CHECK (delivery_delay_days >= 0)
);
CREATE INDEX shop_orders_customer_idx ON shop_orders (customer_id);

CREATE TABLE shop_order_items (
    order_id    text NOT NULL REFERENCES shop_orders (id),
    name        text NOT NULL,
    quantity    integer NOT NULL CHECK (quantity > 0),
    price_paise bigint NOT NULL CHECK (price_paise > 0)
);
CREATE INDEX shop_order_items_order_idx ON shop_order_items (order_id);

-- One refund per order, enforced here: a retried or repeated issue_refund can never pay twice.
CREATE TABLE shop_refunds (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id     text NOT NULL UNIQUE REFERENCES shop_orders (id),
    amount_paise bigint NOT NULL CHECK (amount_paise > 0),
    reason       text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE shop_escalations (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id   text NOT NULL REFERENCES shop_orders (id),
    reason     text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO shop_customers (id, name, phone, email) VALUES
    ('C001', 'Asha Rao', '9876543210', 'asha.rao@example.in'),
    ('C002', 'Vikram Shah', '9123456780', 'vikram.shah@example.in'),
    ('C003', 'Meera Iyer', '9988776655', 'meera.iyer@example.in'),
    ('C004', 'Rahul Verma', '9012345678', 'rahul.verma@example.in'),
    ('C005', 'Priya Nair', '9845012345', 'priya.nair@example.in'),
    ('C006', 'Arjun Das', '9765432109', 'arjun.das@example.in'),
    ('C007', 'Sneha Kulkarni', '9900112233', 'sneha.k@example.in'),
    ('C008', 'Imran Khan', '9811223344', 'imran.khan@example.in'),
    ('C009', 'Divya Menon', '9822334455', 'divya.menon@example.in'),
    ('C010', 'Karan Malhotra', '9833445566', 'karan.m@example.in');

-- The demo cases: each one exercises a different refund rule.
INSERT INTO shop_orders (id, customer_id, status, total_paise, ordered_days_ago, delivered_days_ago, delivery_delay_days) VALUES
    ('1042', 'C001', 'delivered', 249900, 6, 3, 0),     -- damaged blender: refund
    ('1043', 'C002', 'delivered', 3299900, 8, 5, 0),    -- damaged TV over ₹5,000: human approval
    ('1044', 'C003', 'delivered', 319900, 45, 40, 0),   -- changed mind after 40 days: denied
    ('1045', 'C004', 'delivered', 179900, 14, 10, 0),   -- already refunded
    ('1046', 'C005', 'delivered', 129900, 12, 2, 6),    -- arrived 6 days late: refund
    ('1047', 'C001', 'in_transit', 89900, 2, NULL, 0),  -- not delivered yet
    ('1048', 'C006', 'delivered', 89900, 4, 1, 0);      -- charger not working: refund

INSERT INTO shop_order_items (order_id, name, quantity, price_paise) VALUES
    ('1042', 'Mixer grinder 750W', 1, 249900),
    ('1043', '55-inch 4K LED TV', 1, 3299900),
    ('1044', 'Running shoes', 1, 319900),
    ('1045', 'Wireless headphones', 1, 179900),
    ('1046', 'Electric kettle', 1, 129900),
    ('1047', 'Cotton bedsheet set', 1, 89900),
    ('1048', 'Fast phone charger', 1, 89900);

INSERT INTO shop_refunds (order_id, amount_paise, reason) VALUES ('1045', 179900, 'damaged');

-- Everyday orders around the demo cases.
INSERT INTO shop_orders (id, customer_id, status, total_paise, ordered_days_ago, delivered_days_ago, delivery_delay_days)
SELECT (1000 + n)::text,
       'C' || lpad((n % 10 + 1)::text, 3, '0'),
       CASE WHEN n % 13 = 0 THEN 'cancelled' WHEN n % 11 = 0 THEN 'in_transit' ELSE 'delivered' END,
       29900 + (n * 7919) % 900000,
       (n * 7) % 90 + 3,
       CASE WHEN n % 13 = 0 OR n % 11 = 0 THEN NULL ELSE (n * 7) % 90 END,
       CASE WHEN n % 6 = 0 THEN 4 ELSE 0 END
FROM generate_series(1, 41) AS n;

INSERT INTO shop_order_items (order_id, name, quantity, price_paise)
SELECT o.id,
       (ARRAY['Steel water bottle', 'Yoga mat', 'Desk lamp', 'Backpack', 'Pressure cooker',
              'Bluetooth speaker', 'Office chair', 'Novel paperback'])[n % 8 + 1],
       1,
       o.total_paise
FROM generate_series(1, 41) AS n JOIN shop_orders o ON o.id = (1000 + n)::text;
