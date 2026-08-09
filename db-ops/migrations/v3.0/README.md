# v3.0 数据库迁移说明

**版本**: 3.0.0
**基线版本**: 2.4.0
**生成时间**: 2026-06-30

## 变更概要

v3.0 相对于 v2.4.0 的数据库变更主要包括：

1. **portfolio_trade 费用字段拆分**
   - 删除旧 `fee` 字段
   - 新增 `commission`（券商佣金/手续费）
   - 新增 `stamp_tax`（印花税）
   - 新增 `transfer_fee`（过户费）

2. **portfolio_config 新增默认费率**
   - `commission_rate`（默认 0.000235）
   - `stamp_tax_rate`（默认 0.0005）
   - `transfer_rate`（默认 0.00001）

3. **sync_job_log.extra_info 扩容**
   - 从 `varchar(1000)` 扩容为 `text`

4. **新增回测模块表**
   - `backtest_run`
   - `backtest_trade`
   - `backtest_daily_snapshot`
   - `backtest_decision_log`
   - `backtest_task`

5. **stock_basic 新增字段**
   - `industry_detail`（细分行业/证监会行业）

6. **历史交易费用回填**
   - 对 `portfolio_trade` 中所有 `BUY/SELL` 记录按配置费率回填三费
   - v3.0 更新：做T交易（`remark = '[做T]'`）也计算费用

## 执行顺序

从 `db-ops/migrations/` 目录执行：

```bash
mysql -u root -p seele < v3.0/v3.0-deploy.sql
```

或按顺序逐个执行：

```bash
mysql -u root -p seele < 2026-06-15-add-trade-fee-breakdown.sql
mysql -u root -p seele < 2026-06-22-rename-trade-fee-to-commission.sql
mysql -u root -p seele < 2026-06-18-v2.4-deploy.sql
mysql -u root -p seele < 2026-06-18-expand-sync-job-log-extra-info.sql
mysql -u root -p seele < 2026-06-30-add-stock-basic-industry-detail.sql
mysql -u root -p seele < 2026-06-30-backfill-portfolio-trade-fees.sql
```

## 幂等性说明

- `2026-06-18-v2.4-deploy.sql` 使用 `information_schema` 判断字段/表是否存在，可重复执行
- `2026-06-22-rename-trade-fee-to-commission.sql` 使用 `information_schema` 判断字段是否存在，可重复执行
- `2026-06-30-add-stock-basic-industry-detail.sql` 使用 `information_schema` 判断字段是否存在，可重复执行
- 其他脚本为一次性 `ADD COLUMN` / `MODIFY COLUMN` / `UPDATE`，重复执行可能报错，但通常不会在已执行后重复运行

## 注意事项

1. 执行前务必备份数据库
2. 回填脚本会根据 `portfolio_config` 当前费率重新计算所有 BUY/SELL 记录的三费
3. 做T交易在 v3.0 开始也计算费用，之前的版本做T费用为 0
