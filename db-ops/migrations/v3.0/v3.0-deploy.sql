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

-- 注：v3.0.1 追加 stock_pool_monthly（月度 L1 池成员快照），见文件末尾 §3。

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


-- ============================================================
-- 3. stock_pool_monthly：月度 L1 池成员快照（v3.0.1 追加，幂等）
-- ============================================================
-- 口径见 docs/strategy-v3.md §2；由 seele-backend/scripts/backfill_pool_indicators.py 回填。
CREATE TABLE IF NOT EXISTS stock_pool_monthly (
    id INT AUTO_INCREMENT PRIMARY KEY COMMENT '主键',
    ym CHAR(7) NOT NULL COMMENT '月份 YYYY-MM',
    snap_date DATE NOT NULL COMMENT '快照日（当月第一个交易日）',
    symbol VARCHAR(20) NOT NULL COMMENT '股票代码',
    name VARCHAR(100) DEFAULT NULL COMMENT '股票名称（stock_basic 当前名称，存在时点偏差）',
    close DECIMAL(18,4) DEFAULT NULL COMMENT '快照日收盘价',
    turnover DECIMAL(18,4) DEFAULT NULL COMMENT '快照日换手率(%)',
    amount DECIMAL(18,4) DEFAULT NULL COMMENT '快照日成交额(元)',
    est_cap_yi DECIMAL(18,4) DEFAULT NULL COMMENT '估算流通市值(亿元) = amount*100/turnover/1e8',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uq_pool_monthly_ym_symbol (ym, symbol),
    KEY idx_pool_monthly_symbol (symbol),
    KEY idx_pool_monthly_snap (snap_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='月度L1股票池成员快照';
