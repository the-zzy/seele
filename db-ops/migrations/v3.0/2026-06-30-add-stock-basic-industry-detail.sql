-- 为 stock_basic 表添加 industry_detail 列（细分行业/证监会行业）
-- 兼容 MySQL 8.0 以下版本，使用 information_schema 判断列是否存在

SET @exist := (
    SELECT COUNT(*)
    FROM information_schema.columns
    WHERE table_schema = DATABASE()
      AND table_name = 'stock_basic'
      AND column_name = 'industry_detail'
);

SET @sql := IF(@exist = 0,
    'ALTER TABLE stock_basic ADD COLUMN industry_detail VARCHAR(100) COMMENT "细分行业（证监会行业）"',
    'SELECT "industry_detail already exists" AS msg'
);

PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
