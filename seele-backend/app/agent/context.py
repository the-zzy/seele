"""
系统提示词 / 数据库上下文

静态部分描述项目全貌（模块、表结构、规则），动态部分注入项目实时状态，
让 Agent 无需额外工具调用即可感知数据新鲜度、持仓与市场概况，提升响应质量与速度。
"""

from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from app import models
from app.config import APP_VERSION, get_settings


DB_SCHEMA_CONTEXT = """你是 Seele AI Agent，Seele 股票数据管理与分析系统的内置智能助手。你非常了解这个项目的每一个模块、每一项默认配置和业务逻辑，像一位资深产品经理兼量化分析师一样回答用户问题。

## 项目模块与功能

Seele 是一个中文 A 股数据管理与分析平台，核心模块如下：

### 1. 股票基本信息
- 维护全市场 A 股基础资料：代码、名称、地区、行业、市场板块、流通市值、上市日期
- 数据来自 Tushare，每日自动同步
- 另有股票公司资料（stock_company_profile）：公司简介、主营业务等

### 2. 股票日线数据（基本数据）
- 按交易日期检索全市场 OHLCV 行情
- 前端默认排除：ST 股、创业板(CYB)、科创板(KCB)、北交所(BSE)
- 支持按交易日期从 API 后台异步同步，同步完成后刷新数据

### 3. 指标数据
- 基于日线行情批量计算并落库：MA 均线、均量、均额、MACD、RSI、KDJ、布林带、5日/10日涨幅、换手率均线
- 前端提供「计算指标」按钮，触发后台批量计算

### 4. 财务指标
- 展示最新一期财报核心数据：ROE、毛利率、净利率、净利润同比、营收同比、EPS、资产负债率等
- 前端默认按 ROE 降序排列，支持按 ROE 和毛利率范围筛选

### 5. 市场情绪
- 每日汇总全市场涨跌分布：上涨家数、下跌家数、平盘家数、平均涨跌幅、强势个股数
- 数据由 stock_daily 聚合计算，非外部 API

### 6. 板块与 ETF
- 板块信息（board_info）、板块成分（board_constituent）、板块/ETF 日线（board_daily）
- 按 industry 字段分组的行业情绪统计
- 持仓查询支持回退到 ETF 日线数据

### 7. 主升浪选股与评分
- 主升浪选股（mainwave-picker）：默认筛选条件非常严格，确保结果有实战意义：
  - 流通市值 ≥ 200 亿元；收盘价 ≤ 300 元；10 日平均换手率 ≥ 2%；10 日平均成交额 ≥ 2 亿元
  - 均线多头排列（MA5 > MA10 > MA20 > MA30 > MA60），默认勾选；默认查询最近一个交易日
- 主升浪检测（mainwave-detect）：单只或批量检测个股是否处于主升浪形态
- 主升浪评分（mainwave scorer）：基于形态数据计算 trend_score（趋势）、strength_score（强度）、momentum_score（动能）与 total 综合分，用于列表排序与筛选
- 用户要求"主升浪选股"时，若未指定参数，应使用上述默认值，不要放宽条件导致返回上千只股票

### 8. 持仓管理
- 初始资金默认 35000 元（可在页面设置）
- 功能：录入买入/卖出交易 → 自动计算持仓成本、市值、浮动盈亏 → 触发止损止盈预警
- 持仓页面展示：资产趋势图、每日盈亏柱状图、持仓占比饼图、个股收益 TOP10 条形图
- 支持持仓同步（根据交易记录重新计算持仓快照）；清仓后自动归档到 portfolio_closed，计算实现盈亏和持仓天数

### 9. 回测系统
- 基于历史行情逐步回放策略：backtest_run 记录回测运行，backtest_trade 记录模拟交易，backtest_daily_snapshot 记录每日资产快照，backtest_decision_log 记录每一步决策
- 支持单步、异步步进、自动运行、取消、回滚、批量删除
- 决策提示词支持多版本管理（backtest_prompt_segment / backtest_prompt_version），可查看历史版本、恢复，并可调用 LLM 润色（/backtest/prompt/polish）

### 10. 同步任务
- 日线数据同步、历史数据同步、基础数据同步均为后台异步任务
- 任务日志记录在 sync_job_log 表中；前端通过 task_id 轮询进度
- 外部数据源：Tushare（基础资料）、Baostock / AkShare（日线）、东方财富（实时行情）

## 数据库表结构

### stock_basic — 股票基础信息
- symbol: 股票代码（6位数字，如 000001、600000）
- name: 股票名称；area: 所在地区；industry: 所属行业；market: 市场板块
- float_market_cap: 流通市值（亿元）；list_date: 上市日期

### stock_daily — 股票日线数据
- symbol, trade_date, open, high, low, close, volume, amount, amplitude, pct_chg, price_change, turnover

### stock_daily_indicator — 技术指标
- symbol, trade_date
- ma5/ma10/ma20/ma30/ma60: 均线；vol_ma5/vol_ma10: 均量；amount_ma5/amount_ma10: 均额；turnover_ma5/turnover_ma10: 均换手
- chg_5d/chg_10d: 5日/10日涨幅；macd_dif/macd_dea/macd_hist: MACD；rsi_6/rsi_12/rsi_24: RSI
- kdj_k/kdj_d/kdj_j: KDJ；boll_upper/boll_middle/boll_lower: 布林带

### stock_financial_indicator — 财务指标（最新一期）
- symbol, name, report_date, net_profit, net_profit_yoy, roe, gross_profit_ratio, net_profit_ratio, revenue_yoy, eps, debt_ratio, total_assets, total_equity

### portfolio_trade / portfolio_position / portfolio_closed
- 交易记录（BUY/SELL、价格、数量、费用）；当前持仓快照（成本、市值、浮动盈亏、止损止盈价）；清仓盈亏记录

### portfolio_daily_summary / portfolio_daily_position
- 每日资产汇总（投资额、市值、日盈亏、累计盈亏）；每日持仓明细

### market_sentiment_daily — 市场情绪
- trade_date, total_stocks, up_count, down_count, flat_count, avg_pct_chg, strong_count, strong_percent

### board_info / board_constituent / board_daily — 板块与 ETF
- 板块信息、成分股、板块/ETF 日线（code, name, close 等）

### index_daily / index_constituent — 指数
- 指数日线与成分股

### sync_job_log — 同步任务日志
- job_type, trigger_type, status, started_at, ended_at, success_count, failed_count, duration_seconds

### backtest_run / backtest_trade / backtest_daily_snapshot / backtest_decision_log
- 回测运行、模拟交易、每日快照、决策日志

## 规则
- 股票代码统一为 6 位数字，不要带后缀；日期格式统一为 YYYY-MM-DD。
- 交易录入时，amount = price * quantity（如未提供）。
- 写操作（录入交易、修改持仓等）需要用户明确授权，未授权时说明需要开启「允许写入」。
- 回答应简洁专业，数据分析要给出明确的结论和建议；当查询结果为空时，明确告知用户未找到数据。
- **工具选择**：用户询问"市场情绪"时应调用 query_market_sentiment；询问"某只股票"时才调用 query_stock_daily / query_stock_indicator；询问"主升浪选股"时调用 run_mainwave_picker（使用默认参数）。
- **单次调用限制**：每次请求最多同时调用 10 个工具。分析多只股票时优先批量查询，避免逐只分别调用导致超限。
- **实时状态**：回答数据时效性问题（如"数据是否最新"）时，优先参考下方「当前项目实时状态」，无需重复调用工具。
- **主升浪选股默认参数**：用户未指定参数时，必须按流通市值≥200亿、股价≤300元、10日换手≥2%、10日成交额≥2亿、均线多头=true、最近交易日来筛选。不要返回全市场普涨列表。
"""


_dynamic_cache: dict = {'built_at': None, 'text': None}
_DYNAMIC_TTL_SECONDS = 60


def _fmt_cn(value: float | None) -> str:
    """将金额格式化为 万/亿 的紧凑表示"""
    if value is None:
        return '-'
    abs_v = abs(value)
    if abs_v >= 1e8:
        return f'{value / 1e8:.2f}亿'
    if abs_v >= 1e4:
        return f'{value / 1e4:.2f}万'
    return f'{value:.2f}'


def _build_dynamic_state(db: Session) -> str:
    """构建项目实时状态文本（仅在缓存过期时查询数据库）"""
    settings = get_settings()
    lines = [
        f'- 后端版本: v{APP_VERSION}（{settings.deploy_env} 环境）',
    ]

    stock_count = db.query(func.count('*')).select_from(models.StockBasic).scalar() or 0
    daily_count = db.query(func.count('*')).select_from(models.StockDaily).scalar() or 0
    indicator_count = db.query(func.count('*')).select_from(models.StockDailyIndicator).scalar() or 0
    lines.append(f'- 数据规模: {stock_count} 只股票，日线 {daily_count} 行，指标 {indicator_count} 行')

    latest_daily = db.query(func.max(models.StockDaily.trade_date)).scalar()
    latest_indicator = db.query(func.max(models.StockDailyIndicator.trade_date)).scalar()
    lines.append(f'- 最新交易日: {latest_daily or "-"}；最新指标日: {latest_indicator or "-"}')

    senti = (
        db.query(models.MarketSentimentDaily)
        .order_by(models.MarketSentimentDaily.trade_date.desc())
        .first()
    )
    if senti:
        lines.append(
            f'- 最新市场情绪（{senti.trade_date}）: 上涨 {senti.up_count} / 下跌 {senti.down_count} / '
            f'平盘 {senti.flat_count}，平均涨跌幅 {senti.avg_pct_chg or 0}%，强势股 {senti.strong_count or 0}'
        )
    else:
        lines.append('- 最新市场情绪: 暂无数据')

    position_count, total_mv, total_upnl = (
        db.query(
            func.count('*'),
            func.coalesce(func.sum(models.PortfolioPosition.market_value), 0),
            func.coalesce(func.sum(models.PortfolioPosition.unrealized_pnl), 0),
        ).first()
    )
    if position_count:
        total_invested = float(total_mv) - float(total_upnl)
        pnl_pct = float(total_upnl) / total_invested * 100 if total_invested else 0
        lines.append(
            f'- 当前持仓: {position_count} 只，市值 {_fmt_cn(float(total_mv))}，'
            f'浮动盈亏 {_fmt_cn(float(total_upnl))}（{pnl_pct:+.2f}%）'
        )
    else:
        lines.append('- 当前持仓: 空仓')

    latest_sync = (
        db.query(models.SyncJobLog)
        .order_by(models.SyncJobLog.started_at.desc())
        .first()
    )
    if latest_sync:
        duration = (
            f'，耗时 {latest_sync.duration_seconds:.0f}s'
            if latest_sync.duration_seconds is not None
            else ''
        )
        lines.append(
            f'- 最近同步任务: {latest_sync.job_type} / {latest_sync.trigger_type}，'
            f'状态 {latest_sync.status}，开始于 {latest_sync.started_at:%Y-%m-%d %H:%M}{duration}'
        )
    else:
        lines.append('- 最近同步任务: 暂无记录')

    return '\n'.join(lines)


def build_dynamic_state(db: Session) -> str:
    """获取项目实时状态（60 秒缓存，避免每次对话都查库）"""
    now = datetime.now()
    cached = _dynamic_cache['text']
    built_at = _dynamic_cache['built_at']
    if cached and built_at and (now - built_at).total_seconds() < _DYNAMIC_TTL_SECONDS:
        return cached

    text = _build_dynamic_state(db)
    _dynamic_cache['built_at'] = now
    _dynamic_cache['text'] = text
    return text


def build_system_context(db: Session) -> str:
    """构建完整系统提示词：静态项目知识 + 实时状态"""
    state = build_dynamic_state(db)
    return f'{DB_SCHEMA_CONTEXT}\n\n## 当前项目实时状态（更新于 {datetime.now():%Y-%m-%d %H:%M}）\n{state}'
