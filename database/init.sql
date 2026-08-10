CREATE TABLE IF NOT EXISTS products (
    product_id SERIAL PRIMARY KEY,
    product_name VARCHAR(100) NOT NULL,
    category VARCHAR(50),
    price DECIMAL(10, 2) NOT NULL
);

CREATE TABLE IF NOT EXISTS sales (
    sale_id SERIAL PRIMARY KEY,
    product_id INT REFERENCES products(product_id),
    quantity INT NOT NULL,
    sale_date DATE NOT NULL,
    total_amount DECIMAL(10, 2) NOT NULL
);

INSERT INTO products (product_name, category, price) VALUES
('Gaming Laptop', 'Electronics', 2500.00),
('240Hz Monitor', 'Electronics', 850.00),
('Mechanical Keyboard', 'Accessories', 120.00),
('Gaming Mouse', 'Accessories', 80.00);

INSERT INTO sales (product_id, quantity, sale_date, total_amount) VALUES
(1, 2, '2026-08-01', 5000.00),
(2, 5, '2026-08-02', 4250.00),
(3, 10, '2026-08-05', 1200.00),
(4, 15, '2026-08-06', 1200.00),
(1, 1, '2026-08-10', 2500.00);