-- Sample data for the analyst: a small electronics shop.
--
-- Sales cover the 12 months before the database was created (dates are relative
-- to CURRENT_DATE), so questions like "revenue this month" have answers. The
-- generator is seeded, so every fresh database holds the same rows for a given
-- creation date.

CREATE TABLE IF NOT EXISTS products (
    product_id   SERIAL PRIMARY KEY,
    product_name VARCHAR(100) NOT NULL,
    category     VARCHAR(50)  NOT NULL,
    price        DECIMAL(10, 2) NOT NULL,   -- selling price per unit
    unit_cost    DECIMAL(10, 2) NOT NULL    -- what the shop pays per unit
);

CREATE TABLE IF NOT EXISTS customers (
    customer_id   SERIAL PRIMARY KEY,
    customer_name VARCHAR(100) NOT NULL,
    city          VARCHAR(50)  NOT NULL,
    country       VARCHAR(50)  NOT NULL,
    signup_date   DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS sales (
    sale_id      SERIAL PRIMARY KEY,
    product_id   INT NOT NULL REFERENCES products(product_id),
    customer_id  INT NOT NULL REFERENCES customers(customer_id),
    quantity     INT NOT NULL,
    sale_date    DATE NOT NULL,
    total_amount DECIMAL(10, 2) NOT NULL    -- quantity * price
);

COMMENT ON TABLE products  IS 'Products the shop sells';
COMMENT ON TABLE customers IS 'Registered customers';
COMMENT ON TABLE sales     IS 'One row per order line; total_amount = quantity * products.price';

INSERT INTO products (product_name, category, price, unit_cost) VALUES
('Gaming Laptop',        'Electronics', 2500.00, 1900.00),
('Ultrabook 14"',        'Electronics', 1400.00, 1050.00),
('240Hz Monitor',        'Electronics',  850.00,  610.00),
('4K Monitor 27"',       'Electronics',  620.00,  450.00),
('Tablet 11"',           'Electronics',  480.00,  350.00),
('Mechanical Keyboard',  'Accessories',  120.00,   60.00),
('Gaming Mouse',         'Accessories',   80.00,   35.00),
('USB-C Dock',           'Accessories',  150.00,   85.00),
('Webcam 1080p',         'Accessories',   70.00,   32.00),
('Laptop Backpack',      'Accessories',   60.00,   25.00),
('Wireless Headphones',  'Audio',        220.00,  130.00),
('Bluetooth Speaker',    'Audio',         95.00,   48.00),
('USB Microphone',       'Audio',        130.00,   70.00),
('Ergonomic Chair',      'Furniture',    390.00,  240.00),
('Standing Desk',        'Furniture',    540.00,  350.00),
('Monitor Arm',          'Furniture',     85.00,   40.00);

SELECT setseed(0.42);

INSERT INTO customers (customer_name, city, country, signup_date)
SELECT
    (ARRAY['Ayşe','Mehmet','Elif','Can','Zeynep','Emre','Selin','Burak','Deniz','Ece',
           'Anna','Lukas','Sofia','Liam','Emma','Noah','Mia','Lucas','Olivia','Leo'])[1 + (i * 7) % 20]
    || ' ' ||
    (ARRAY['Yılmaz','Kaya','Demir','Şahin','Çelik','Arslan','Doğan','Koç',
           'Müller','Schmidt','Rossi','Smith','Johnson','García','Dubois','Novak'])[1 + (i * 11) % 16],
    city,
    country,
    CURRENT_DATE - (400 + (i * 37) % 700)
FROM generate_series(1, 80) AS i
CROSS JOIN LATERAL (
    SELECT (ARRAY['Istanbul','Istanbul','Ankara','Izmir','Berlin','Munich','London','Paris','Rome','Madrid'])[1 + (i * 3) % 10] AS city
) c
CROSS JOIN LATERAL (
    SELECT CASE city
        WHEN 'Istanbul' THEN 'Turkey' WHEN 'Ankara' THEN 'Turkey' WHEN 'Izmir' THEN 'Turkey'
        WHEN 'Berlin' THEN 'Germany' WHEN 'Munich' THEN 'Germany'
        WHEN 'London' THEN 'United Kingdom' WHEN 'Paris' THEN 'France'
        WHEN 'Rome' THEN 'Italy' ELSE 'Spain'
    END AS country
) k
ORDER BY i;

-- 2,000 order lines over the last 365 days, denser in recent months (the shop
-- is growing). Cheaper items sell more often and in larger quantities.
WITH draws AS (
    SELECT g, random() AS r_date, random() AS r_product, random() AS r_customer, random() AS r_quantity
    FROM generate_series(1, 2000) AS g
),
picked AS (
    SELECT
        d.*,
        -- skew towards the cheaper half of the catalogue
        1 + floor(power(d.r_product, 1.3) * (SELECT count(*) FROM products))::int AS rank_by_price
    FROM draws d
),
ranked_products AS (
    SELECT product_id, price, category, row_number() OVER (ORDER BY price) AS rank_by_price
    FROM products
)
INSERT INTO sales (product_id, customer_id, quantity, sale_date, total_amount)
SELECT
    p.product_id,
    1 + floor(pk.r_customer * (SELECT count(*) FROM customers))::int,
    q.quantity,
    CURRENT_DATE - floor(power(pk.r_date, 1.4) * 365)::int,
    q.quantity * p.price
FROM picked pk
JOIN ranked_products p ON p.rank_by_price = pk.rank_by_price
CROSS JOIN LATERAL (
    SELECT CASE
        WHEN p.price >= 400 THEN 1 + floor(pk.r_quantity * 1.3)::int   -- mostly 1, sometimes 2
        WHEN p.price >= 100 THEN 1 + floor(pk.r_quantity * 3)::int     -- 1-3
        ELSE 1 + floor(pk.r_quantity * 5)::int                        -- 1-5
    END AS quantity
) q
ORDER BY 4, pk.g;
