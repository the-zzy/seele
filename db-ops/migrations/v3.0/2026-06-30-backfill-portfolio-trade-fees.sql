-- 2026-06-30: 补全 portfolio_trade 历史交易费用明细
-- 适用版本: v3.0.0
-- 变更原因:
--   1. 2026-06-15 拆分费用字段时未对历史交易记录回填手续费、印花税、过户费；
--   2. agent 的 create_trade 工具原先只写入 commission=0，未按配置费率计算三费；
--   3. v3.0 起做T交易（remark='[做T]'）也按配置费率计算三费；
--   4. 导致交易记录列表中多笔记录的合计费用显示为 0。
-- 执行说明:
--   - 使用 portfolio_config 当前费率重新计算（无配置则使用默认值）；
--   - 对所有 BUY/SELL 交易按金额和交易类型重算三费；
--   - 执行后建议调用 POST /api/portfolio/sync 重新同步持仓快照与每日资产数据。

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
