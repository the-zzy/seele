"""
主升浪选股评分服务 v3.0（2026-12 修复版）

三维评分重构（对外字段名不变：total / trend_score / strength_score / momentum_score / hard_pass）：
- 趋势分 trend_score（0~100）：低 20 日振幅平稳度（60%）+ 贴近 MA20 适中乖离（40%，锚定 3% 附近健康推升）
- 强势分 strength_score（0~100）：近 10 日涨幅 ret10 强弱（剔除短线暴涨后的极端乖离，配合趋势分过滤追高）
- 动量分 momentum_score（0~100）：10 日均换手率的反向强度（量能温和不拥挤加分，替代原版放量大涨爆加 5 倍换手）
- total = 0.50 * trend + 0.20 * strength + 0.30 * momentum（0~100 分），hard_pass = total >= 60

关键口径约束：
1. 三个分项均在「当日全部入池股票」集合内做截面百分位（0~100）映射，消除原版从启动日累加导致的
   窗口长短不一、老票分数永远碾压新票的问题，也让 hard_pass 60 分线在不同市况下稳定对应综合排名靠前的股票。
   因此调用方（crud.get_mainwave_list）必须先对全部入池股票调用本函数再排序分页，不可只传当前页股票。
2. 均线与均换手由 stock_daily 自算，不再依赖 stock_daily_indicator（该表 2022-2025 年仅覆盖约 890 只股票）。
"""
import numpy as np

from typing import List, Dict, Optional
from datetime import datetime, timedelta
from collections import defaultdict

from sqlalchemy.orm import Session

from app import models


def _percentile_0_100(values: np.ndarray) -> np.ndarray:
    """截面百分位映射到 0~100（最小值 0、最大值 100，stable 排序，规则与本地研究引擎 cs_rank*100 完全一致）。"""
    n = len(values)
    if n == 0:
        return values.astype(np.float64)
    if n == 1:
        return np.array([50.0], dtype=np.float64)
    r = np.empty(n, dtype=np.float64)
    order = np.argsort(values, kind='stable')
    r[order] = np.arange(n, dtype=np.float64) / (n - 1) * 100.0
    return r


def _fetch_score_raw_metrics(db: Session, symbols: List[str], trade_date) -> Dict[str, Dict]:
    """从 stock_daily 自算评分原始指标（不复用 stock_daily_indicator），按 symbol 返回最新一行指标。"""
    if not symbols:
        return {}
    if isinstance(trade_date, str):
        s = trade_date.strip()
        dt = datetime.strptime(s[:10], '%Y-%m-%d').date() if '-' in s else datetime.strptime(s[:8], '%Y%m%d').date()
    else:
        dt = trade_date

    start_date = dt - timedelta(days=75)
    rows = (
        db.query(
            models.StockDaily.symbol,
            models.StockDaily.trade_date,
            models.StockDaily.high,
            models.StockDaily.low,
            models.StockDaily.close,
            models.StockDaily.turnover,
        )
        .filter(
            models.StockDaily.symbol.in_(symbols),
            models.StockDaily.trade_date >= start_date,
            models.StockDaily.trade_date <= dt,
        )
        .order_by(models.StockDaily.symbol, models.StockDaily.trade_date.asc())
        .all()
    )
    grouped: Dict[str, List] = defaultdict(list)
    for sym, d, h, l, c, t in rows:
        if c is None or float(c) <= 0:
            continue
        grouped[sym].append((d, float(h) if h is not None else float(c),
                             float(l) if l is not None else float(c), float(c), float(t) if t is not None else 0.0))

    out: Dict[str, Dict] = {}
    for sym, items in grouped.items():
        if len(items) < 20:
            continue
        closes = np.array([x[3] for x in items], dtype=np.float64)
        highs = np.array([x[1] for x in items], dtype=np.float64)
        lows = np.array([x[2] for x in items], dtype=np.float64)
        turns = np.array([x[4] for x in items], dtype=np.float64)
        ma20 = closes[-20:].mean()
        range20 = highs[-20:].max() / max(lows[-20:].min(), 1e-6) - 1.0
        ret10 = closes[-1] / closes[-11] - 1.0 if len(closes) >= 11 else np.nan
        trn10 = turns[-10:].mean() if len(turns) >= 10 else np.nan
        bias_dev = closes[-1] / ma20 - 1.0 if ma20 > 0 else np.nan
        out[sym] = {
            'range20': range20,
            'bias_dev': bias_dev,
            'ret10': ret10,
            'trn10': trn10,
            'ma20': float(ma20),
        }
    return out


def calculate_mainwave_score(stock: dict, launch_dailies: List[Dict]) -> dict:
    """单只股票兼容兜底接口：基于给定日线序列按锚定近似给出三维分（批量排序请使用 batch_calculate_scores 的池内截面分）。"""
    closes = np.array([float(d['close']) for d in launch_dailies if d.get('close') is not None], dtype=np.float64)
    if len(closes) < 20:
        return {'total': 0.0, 'trend_score': 0.0, 'strength_score': 0.0, 'momentum_score': 0.0, 'hard_pass': False}
    ma20 = closes[-20:].mean()
    ret10 = closes[-1] / closes[-11] - 1.0 if len(closes) >= 11 else 0.0
    bias_dev = closes[-1] / ma20 - 1.0 if ma20 > 0 else 0.0
    # 温和趋势/强度经验锚点映射，仅供单票独立调用兜底
    trend_score = round(float(np.clip(100.0 - abs(bias_dev - 0.03) * 800.0, 0, 100)), 2)
    strength_score = round(float(np.clip(50.0 + ret10 * 500.0, 0, 100)), 2)
    momentum_score = 50.0
    total = round(0.5 * trend_score + 0.2 * strength_score + 0.3 * momentum_score, 2)
    return {
        'total': total,
        'trend_score': trend_score,
        'strength_score': strength_score,
        'momentum_score': momentum_score,
        'hard_pass': total >= 60,
    }


def _get_date_list(db: Session, trade_date: str, limit: int = 30) -> List:
    """获取最近 N 个交易日的日期列表（datetime.date，按日期降序）"""
    if '-' in trade_date:
        dt = datetime.strptime(trade_date, '%Y-%m-%d').date()
    else:
        dt = datetime.strptime(trade_date, '%Y%m%d').date()

    recent_dates = (
        db.query(models.TradeCalendar.trade_date)
        .filter(
            models.TradeCalendar.trade_date <= dt,
            models.TradeCalendar.is_trading_day == 1,
        )
        .order_by(models.TradeCalendar.trade_date.desc())
        .limit(limit)
        .all()
    )
    return [d[0] for d in recent_dates]


def _fetch_recent_records(
    db: Session,
    symbols: List[str],
    date_list: List,
) -> Dict[str, List]:
    """统一查询日线并自算 MA5/10/20 与 5 日均换手，按 symbol 分组返回（按日期降序）。

    返回 tuple 结构保持原样：(trade_date, close, pct_chg, turnover, ma5, ma10, ma20, turnover_ma5)。
    MA 和均换手基于该股 stock_daily.close/turnover 自算，不依赖指标表覆盖范围；
    tuple 前 4 列保持原始字段不变，兼容 backtest_engine._get_klines。
    """
    if not symbols or not date_list:
        return {}
    min_date = min(date_list)
    # 向前多取 45 个自然日以保证 MA20 满窗口（自然日跨度覆盖节假日）
    start_bound = min_date - timedelta(days=45)
    rows = (
        db.query(
            models.StockDaily.symbol,
            models.StockDaily.trade_date,
            models.StockDaily.close,
            models.StockDaily.pct_chg,
            models.StockDaily.turnover,
        )
        .filter(
            models.StockDaily.symbol.in_(symbols),
            models.StockDaily.trade_date >= start_bound,
            models.StockDaily.trade_date <= max(date_list),
        )
        .order_by(models.StockDaily.symbol, models.StockDaily.trade_date.asc())
        .all()
    )

    grouped: Dict[str, List] = defaultdict(list)
    for sym, d, c, p, t in rows:
        grouped[sym].append((d, c, p, t))

    date_set = set(date_list)
    out: Dict[str, List] = {}
    for sym, items in grouped.items():
        closes = np.array([float(x[1]) if x[1] is not None else np.nan for x in items], dtype=np.float64)
        turns = np.array([float(x[3]) if x[3] is not None else np.nan for x in items], dtype=np.float64)
        recs_desc = []
        for i in range(len(items) - 1, -1, -1):
            d = items[i][0]
            if d not in date_set:
                continue
            def _ma(arr, n):
                if i + 1 < n:
                    return None
                seg = arr[i - n + 1:i + 1]
                return float(seg.mean()) if np.isfinite(seg).all() else None
            recs_desc.append((
                d,
                items[i][1],
                items[i][2],
                items[i][3],
                _ma(closes, 5),
                _ma(closes, 10),
                _ma(closes, 20),
                _ma(turns, 5),
            ))
        if recs_desc:
            out[sym] = recs_desc
    return out


def batch_calculate_scores(
    db: Session,
    stocks: List[dict],
    trade_date: str,
    records_by_symbol: Optional[Dict[str, List]] = None,
) -> List[dict]:
    """批量计算主升浪三维评分（0~100 分制），结果写回每个 stock['score']。

    重要：截面百分位在传入的 stocks 集合内计算，调用方须传入当日【全部入池股票】（而非仅当前页），
    才能保证分页查看与按分数排序时同一只股票的分数一致。
    """
    if not stocks:
        return stocks

    symbols = [s['symbol'] for s in stocks]
    metrics = _fetch_score_raw_metrics(db, symbols, trade_date)

    valid_items = []
    for idx, s in enumerate(stocks):
        m = metrics.get(s['symbol'])
        if not m or not all(np.isfinite([m['range20'], m['bias_dev'], m['ret10'], m['trn10']])):
            continue
        valid_items.append((idx, m))

    if not valid_items:
        for s in stocks:
            s['score'] = {'total': 0.0, 'trend_score': 0.0, 'strength_score': 0.0, 'momentum_score': 0.0, 'hard_pass': False}
        return stocks

    sub1 = np.array([-m['range20'] for _, m in valid_items], dtype=np.float64)
    sub2 = np.array([-abs(m['bias_dev'] - 0.03) for _, m in valid_items], dtype=np.float64)
    ret10_arr = np.array([m['ret10'] for _, m in valid_items], dtype=np.float64)
    mom_arr = np.array([-m['trn10'] for _, m in valid_items], dtype=np.float64)

    trend = (0.6 * _percentile_0_100(sub1) + 0.4 * _percentile_0_100(sub2))
    strength = _percentile_0_100(ret10_arr)
    momentum = _percentile_0_100(mom_arr)
    total = 0.50 * trend + 0.20 * strength + 0.30 * momentum

    scored_by_idx = {}
    for k, (idx, _) in enumerate(valid_items):
        scored_by_idx[idx] = {
            'total': round(float(total[k]), 2),
            'trend_score': round(float(trend[k]), 2),
            'strength_score': round(float(strength[k]), 2),
            'momentum_score': round(float(momentum[k]), 2),
            'hard_pass': bool(total[k] >= 60),
        }

    for idx, s in enumerate(stocks):
        s['score'] = scored_by_idx.get(idx, {
            'total': 0.0, 'trend_score': 0.0, 'strength_score': 0.0, 'momentum_score': 0.0, 'hard_pass': False,
        })
    return stocks


def _is_ma_bull(ma5, ma10, ma20):
    """判断当日是否满足 MA5 > MA10 > MA20"""
    if ma5 is None or ma10 is None or ma20 is None:
        return False
    return float(ma5) > float(ma10) > float(ma20)


def _find_launch_date(records, window_size):
    """从考察区间最远日往前找启动日

    records: 按日期降序排列的记录列表，元素格式为
    (trade_date, close, pct_chg, turnover, ma5, ma10, ma20, turnover_ma5)

    返回: (launch_date_str, launch_close)
    """
    if len(records) < window_size:
        return None, None

    # 从考察区间最远日（索引 window_size-1）往前遍历
    for i in range(window_size - 1, len(records) - 1):
        curr = records[i]
        prev = records[i + 1]
        curr_pct = curr[2] if curr[2] is not None else 0
        prev_pct = prev[2] if prev[2] is not None else 0

        # 单日跌幅 < -2%
        if curr_pct < -2:
            return str(curr[0]), float(curr[1]) if curr[1] is not None else None

        # 连续两天涨幅 < 1%
        if curr_pct < 1 and prev_pct < 1:
            return str(curr[0]), float(curr[1]) if curr[1] is not None else None

    # 未触发条件，取最早有数据的日期
    last = records[-1]
    return str(last[0]), float(last[1]) if last[1] is not None else None


def batch_calculate_mainwave_layers(
    db: Session,
    stocks: List[dict],
    trade_date: str,
) -> Dict[str, List]:
    """批量计算主升浪分层数据：多头排列天数、启动日、启动日至今涨幅"""
    if not stocks:
        return {}

    symbols = [s['symbol'] for s in stocks]
    date_list = _get_date_list(db, trade_date, limit=30)
    records_by_symbol = _fetch_recent_records(db, symbols, date_list)

    for stock in stocks:
        symbol = stock['symbol']
        recs = records_by_symbol.get(symbol, [])

        # 计算最近 N 日多头排列天数
        bull_flags = [_is_ma_bull(r[4], r[5], r[6]) for r in recs]
        bull_days_5 = sum(bull_flags[:5])
        bull_days_10 = sum(bull_flags[:10])
        bull_days_20 = sum(bull_flags[:20])

        stock['bull_days_5'] = bull_days_5
        stock['bull_days_10'] = bull_days_10
        stock['bull_days_20'] = bull_days_20

        # 分层判断（优先级从高到低）
        if bull_days_20 >= 16:
            layer = 20
            window = 20
        elif bull_days_10 >= 7:
            layer = 10
            window = 10
        elif bull_days_5 >= 4:
            layer = 5
            window = 5
        else:
            layer = 'OFF'
            window = 5

        stock['layer'] = layer

        # 计算启动日和启动日至今涨幅
        launch_date, launch_close = _find_launch_date(recs, window)
        stock['launch_date'] = launch_date

        if launch_date and launch_close and launch_close > 0:
            current_close = stock.get('close')
            if current_close is not None:
                stock['launch_pct_chg'] = round(
                    (float(current_close) - launch_close) / launch_close * 100, 2
                )
            else:
                stock['launch_pct_chg'] = None
        else:
            stock['launch_pct_chg'] = None

    return records_by_symbol
