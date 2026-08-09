-- v3.0 数据库部署脚本（自包含）
-- 版本: 3.0.0
-- 基线: 2.4.0
-- 说明: 本脚本假设 v2.4 迁移已执行。如需从更早版本升级，请使用 db-ops/run_migrations.py。
-- 执行方式（任意目录均可）:
--   mysql -u root -p seele < /path/to/v3.0-deploy.sql

-- ============================================================
-- 1. stock_basic 新增 industry_detail 字段
-- ============================================================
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


-- ============================================================
-- 2. 历史交易费用回填（v3.0 起做T交易也计算费用）
-- ============================================================
-- 获取当前配置费率，无配置时使用模型默认值
SET @commission_rate := COALESCE((SELECT commission_rate FROM portfolio_config ORDER BY id LIMIT 1), 0.000235);
SET @stamp_tax_rate := COALESCE((SELECT stamp_tax_rate FROM portfolio_config ORDER BY id LIMIT 1), 0.0005);
SET @transfer_rate := COALESCE((SELECT transfer_rate FROM portfolio_config ORDER BY id LIMIT 1), 0.00001);

-- 对 BUY/SELL 交易按金额和交易类型重算三费
UPDATE portfolio_trade
SET
    commission = ROUND(GREATEST(amount * @commission_rate, 5), 2),
    stamp_tax = CASE
        WHEN trade_type = 'SELL' THEN ROUND(amount * @stamp_tax_rate, 2)
        ELSE 0
    END,
    transfer_fee = ROUND(amount * @transfer_rate, 2)
WHERE trade_type IN ('BUY', 'SELL');
