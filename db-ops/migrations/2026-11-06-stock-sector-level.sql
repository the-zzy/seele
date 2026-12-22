CREATE TABLE IF NOT EXISTS stock_sector_level (
    symbol VARCHAR(20) NOT NULL,
    level INT NOT NULL,
    board_code VARCHAR(20) NOT NULL,
    board_name VARCHAR(100) NOT NULL,
    change_pct DECIMAL(10,4) NULL,
    quoted_at TIMESTAMP NULL,
    PRIMARY KEY (symbol, level),
    KEY ix_stock_sector_level_board (board_code)
) COLLATE=utf8mb4_unicode_ci;
