-- Select prog55 as the current database before running this schema on aicclass.com.
-- product_id is the SHA-256 hex digest of the normalized product name.
CREATE TABLE IF NOT EXISTS urfund_products (
    product_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    product_name VARCHAR(255) NOT NULL,
    product_type VARCHAR(32) NOT NULL,
    risk_grade TINYINT UNSIGNED NOT NULL,
    risk_grade_label VARCHAR(32) NOT NULL,
    maturity_type VARCHAR(64) NOT NULL,
    protected_type VARCHAR(32) NOT NULL,
    liquidity_conditions VARCHAR(64) NOT NULL,
    tax_type VARCHAR(32) NOT NULL,
    investment_strategy TEXT NOT NULL,
    source_dataset_id INT UNSIGNED NOT NULL DEFAULT 71938,
    PRIMARY KEY (product_id),
    INDEX products_type_risk (product_type, risk_grade)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
