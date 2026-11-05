-- 月度 L1 池成员快照表（回测 / 线上选股共用名单）
-- 版本: 3.0.0
-- 口径见 docs/strategy-v3.md §2：
--   沪深主板 + 名称不含 ST/ＳＴ/退 + 快照日有日线（隐含排除停牌）
--   + 快照日 turnover > 2% + 快照日估算流通市值 > 200 亿元
--   快照日 = 每月第一个交易日（由 stock_daily 自身推导；trade_calendar 仅覆盖 2024 起，不可用）
--   估算流通市值(亿元) = amount * 100 / turnover / 1e8
--   每月第一个交易日收盘后判定一次，整月固定
-- 幂等：可重复执行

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
