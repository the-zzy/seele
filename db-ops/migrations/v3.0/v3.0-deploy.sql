-- v3.0 数据库部署汇总脚本
-- 版本: 3.0.0
-- 基线: 2.4.0
-- 执行方式: 在 db-ops/migrations/ 目录下运行
--   mysql -u root -p seele < v3.0/v3.0-deploy.sql

-- 1. portfolio_trade 添加三费字段
source ../2026-06-15-add-trade-fee-breakdown.sql

-- 2. 删除旧 fee 字段，完成三费拆分
source ../2026-06-22-rename-trade-fee-to-commission.sql

-- 3. portfolio_config 费率字段、sync_job_log.extra_info 扩容、新增回测表
source ../2026-06-18-v2.4-deploy.sql

-- 4. sync_job_log.extra_info 扩容（如 v2.4-deploy 已执行则重复但无害）
source ../2026-06-18-expand-sync-job-log-extra-info.sql

-- 5. stock_basic 新增 industry_detail 字段
source ../2026-06-30-add-stock-basic-industry-detail.sql

-- 6. 历史交易费用回填（v3.0 起做T交易也计算费用）
source ../2026-06-30-backfill-portfolio-trade-fees.sql
