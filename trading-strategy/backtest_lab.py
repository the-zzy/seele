"""第 6 模块策略实验室：排名消融、退出规则对照、因子 IC、跨区间稳健性。

与 backtest_top3.py 的区别：
- 一次性载入多个月数据与最终池，在同一份数据上跑多组实验；
- 选股窗口（Top1/3/5/6/10/全部）与排序因子可切换；
- 退出规则可切换（转负、固定持有、MA5、止损、回撤、冷却）；
- 增加 Rank IC 与分数五分位前瞻收益，直接检验「排名是否有效」；
- 支持 2026 H1 / 7—8 月 / 9—10 月三个区间对照。

用法：
    & 'D:\\seele\\seele-backend\\.venv\\Scripts\\python.exe' `
      'D:\\seele\\trading-strategy\\backtest_lab.py' --no-open
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import pickle
import random
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from html import escape
from pathlib import Path

TRADING_DIR = Path(__file__).resolve().parent
ROOT = TRADING_DIR.parent
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

# 与 backtest_top3.py 保持同一套资金与费用口径
INITIAL_CAPITAL = 100_000.0
POSITION_PCT = 0.30
MAX_POSITIONS = 3
LOT = 100
COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
STAMP_RATE = 0.0005
SLIPPAGE = 0.001
LIMIT_UP_GUARD = 0.095
SEED = 20260701

RANK_ORDERS = [
    ("score", "综合评分"),
    ("amount", "成交额"),
    ("volume_ratio", "量比"),
    ("pct_chg", "当日涨幅"),
    ("turnover", "换手率"),
    ("bull_streak", "连阳天数"),
    ("random", "随机（基准）"),
]
RANK_WINDOWS = [1, 3, 5, 6, 10, None]

EXIT_RULES = [
    ("neg_close", "转负当日收盘卖（当日买入顺延次日开盘）"),
    ("neg_close_strict", "转负次日收盘卖（严格 T+1）"),
    ("neg_open", "涨幅转负次日开盘卖"),
    ("hold1", "固定持有 1 日"),
    ("hold3", "固定持有 3 日"),
    ("hold5", "固定持有 5 日"),
    ("ma5", "收盘跌破 MA5"),
    ("stop5", "亏损 5% 止损"),
    ("neg_or_ma5", "转负或跌破 MA5"),
    ("neg_or_stop5", "转负或亏损 5%"),
    ("trail5", "最高收盘回撤 5%"),
    ("hold5_or_stop5", "持有 5 日或亏损 5%"),
]
EXIT_LABEL = dict(EXIT_RULES)
EXIT_ORDER = [key for key, _ in EXIT_RULES]

UNIVERSE_LABEL = {
    "all": "最终形态",
    "eq2": "2连阳",
    "eq3": "3连阳",
    "eq4": "4连阳",
    "ge5": "更高(≥5连阳)",
}


@dataclass(slots=True)
class Bar:
    open: float | None
    close: float | None
    pct_chg: float | None


@dataclass(slots=True)
class Position:
    symbol: str
    name: str
    shares: int
    cost: float
    buy_date: date
    buy_price: float
    buy_index: int
    max_close: float


@dataclass(slots=True)
class Experiment:
    universe: str
    order: str
    window: int | None
    exit_rule: str
    cooldown: int = 0
    label: str | None = None

    @property
    def name(self) -> str:
        if self.label:
            return self.label
        window = "全部" if self.window is None else f"Top{self.window}"
        order = dict(RANK_ORDERS)[self.order]
        cool = f" + 冷却{self.cooldown}" if self.cooldown else ""
        return f"{UNIVERSE_LABEL[self.universe]} / {order} {window} / {EXIT_LABEL[self.exit_rule]}{cool}"


# ---------------------------------------------------------------- 数据加载


def _f(value):
    return float(value) if value is not None else None


def setup_database():
    """复用 start.py 的 SSH 隧道。"""
    sys.path.insert(0, str(ROOT / "seele-backend"))
    os.chdir(ROOT / "seele-backend")
    from app.config import get_settings

    settings = get_settings()
    tunnel = None
    if settings.db_ssh_target:
        from start import _start_db_tunnel

        tunnel, local_port = _start_db_tunnel(
            settings.db_ssh_target, settings.db_ssh_db_host, settings.db_port,
        )
        os.environ["DB_HOST"] = "127.0.0.1"
        os.environ["DB_PORT"] = str(local_port)
        os.environ["DB_SSH_TARGET"] = ""
        get_settings.cache_clear()
        print(f"[lab] SSH 隧道 127.0.0.1:{local_port}", flush=True)

    from app.database import SessionLocal

    return SessionLocal(), tunnel


def load_market(db, start: date, end: date):
    from sqlalchemy import func
    from app import models

    lookback_start = start - timedelta(days=70)
    all_dates = [row[0] for row in (
        db.query(models.StockDaily.trade_date)
        .filter(models.StockDaily.trade_date >= lookback_start,
                models.StockDaily.trade_date <= end)
        .distinct().order_by(models.StockDaily.trade_date).all()
    )]
    dates = [d for d in all_dates if start <= d <= end]

    bars = {}
    rows = (
        db.query(models.StockDaily.symbol, models.StockDaily.trade_date,
                 models.StockDaily.open, models.StockDaily.close,
                 models.StockDaily.pct_chg)
        .filter(models.StockDaily.trade_date >= lookback_start,
                models.StockDaily.trade_date <= end).all()
    )
    for symbol, trade_date, open_price, close, pct_chg in rows:
        bars[(symbol, trade_date)] = Bar(_f(open_price), _f(close), _f(pct_chg))

    benchmark_daily = {
        trade_date: float(average or 0) / 100
        for trade_date, average in (
            db.query(models.StockDaily.trade_date, func.avg(models.StockDaily.pct_chg))
            .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
            .filter(models.StockDaily.trade_date >= lookback_start,
                    models.StockDaily.trade_date <= end,
                    models.StockBasic.market == "主板",
                    models.StockBasic.symbol.op("REGEXP")(r"^(00|60)[0-9]{4}$"))
            .group_by(models.StockDaily.trade_date)
            .order_by(models.StockDaily.trade_date).all()
        )
    }
    print(f"[lab] {len(dates)} 个交易日（含预热 {len(all_dates)} 天），"
          f"{len(bars):,} 条日线", flush=True)
    return all_dates, dates, bars, benchmark_daily


def load_pools(db, dates):
    from app.services.trading_strategy_pool import get_strategy_pool

    pools = {}
    for index, trade_date in enumerate(dates, start=1):
        rows = []
        page = 1
        while True:
            data = get_strategy_pool(
                db, trade_date=trade_date, layer=3, streak=0,
                page_num=page, page_size=100, sort_field="rank", sort_order="asc",
            )
            batch = data["list"]
            rows.extend(batch)
            if not batch or len(rows) >= data["total"]:
                break
            page += 1
        pools[trade_date] = rows
        if index % 10 == 0 or index == len(dates):
            print(f"[lab] 最终池 {index}/{len(dates)} {trade_date} "
                  f"{len(rows)} 只", flush=True)
    return pools


def benchmark_return(benchmark_daily, dates) -> float:
    value = 1.0
    for trade_date in dates:
        value *= 1 + benchmark_daily.get(trade_date, 0.0)
    return (value - 1) * 100


def load_cache(path):
    """读取 data-cache.pkl；兼容从其它脚本 import 本模块时反序列化 Bar。"""
    import __main__

    if not hasattr(__main__, "Bar"):
        __main__.Bar = Bar
    with Path(path).open("rb") as handle:
        return pickle.load(handle)


# ---------------------------------------------------------------- 回测引擎


def _ma5(symbol, trade_date, all_dates, all_pos, bars):
    index = all_pos[trade_date]
    if index < 4:
        return None
    total = 0.0
    for position in range(index - 4, index + 1):
        bar = bars.get((symbol, all_dates[position]))
        if not bar or not bar.close or bar.close <= 0:
            return None
        total += bar.close
    return total / 5


def _universe_match(row, universe: str) -> bool:
    streak = row.get("bull_streak") or 0
    if universe == "all":
        return True
    if universe == "eq2":
        return streak == 2
    if universe == "eq3":
        return streak == 3
    if universe == "eq4":
        return streak == 4
    if universe == "ge5":
        return streak >= 5
    return True


def _ordered(rows, order: str, trade_date: date):
    if order == "score":
        return sorted(rows, key=lambda row: row.get("rank", 10**9))
    if order == "random":
        shuffled = list(rows)
        random.Random(f"{SEED}:{trade_date.isoformat()}").shuffle(shuffled)
        return shuffled
    return sorted(
        rows,
        key=lambda row: (
            row.get(order) is None,
            -(row.get(order) if row.get(order) is not None else 0),
            row["symbol"],
        ),
    )


def _exit_decision(rule, position, bar, index, ma5):
    """返回 (执行方式, 原因)；执行方式 close=当日收盘，open=次日开盘。"""
    if bar is None or bar.close is None:
        return None
    pct = bar.pct_chg
    held = index - position.buy_index
    stop_price = position.buy_price * (1 - 0.05)

    if rule == "neg_close_strict":
        return ("close", "转负(严格T+1)") if pct is not None and pct < 0 else None
    if rule in ("neg_close", "neg_open"):
        return None  # 由主循环单独处理（收盘卖/次日开盘排队）
    if rule == "hold1":
        return ("close", "持有1日") if held >= 1 else None
    if rule == "hold3":
        return ("close", "持有3日") if held >= 3 else None
    if rule == "hold5":
        return ("close", "持有5日") if held >= 5 else None
    if rule == "ma5":
        return ("close", "跌破MA5") if ma5 and bar.close < ma5 else None
    if rule == "stop5":
        return ("close", "止损5%") if bar.close <= stop_price else None
    if rule == "neg_or_ma5":
        if (pct is not None and pct < 0) or (ma5 and bar.close < ma5):
            return ("close", "转负/跌破MA5")
        return None
    if rule == "neg_or_stop5":
        if (pct is not None and pct < 0) or bar.close <= stop_price:
            return ("close", "转负/止损5%")
        return None
    if rule == "trail5":
        return ("close", "回撤5%") if bar.close <= position.max_close * 0.95 else None
    if rule == "hold5_or_stop5":
        if held >= 5 or bar.close <= stop_price:
            return ("close", "持有5日/止损5%")
        return None
    return None


def simulate(experiment: Experiment, dates, all_dates, all_pos, bars, pools):
    cash = INITIAL_CAPITAL
    positions: dict[str, Position] = {}
    pending_sells: dict[str, str] = {}
    pending_buys: list[dict] = []
    cooldown_until: dict[str, int] = {}
    last_close: dict[str, float] = {}
    curve = []
    trades = []
    corporate_actions = 0

    def execute_sell(symbol: str, sell_date: date, raw_price: float,
                     index: int, reason: str):
        nonlocal cash
        position = positions.pop(symbol)
        price = raw_price * (1 - SLIPPAGE)
        amount = position.shares * price
        proceeds = amount - commission(amount) - amount * STAMP_RATE
        cash += proceeds
        trades.append({
            "symbol": symbol,
            "name": position.name,
            "buy_date": position.buy_date.isoformat(),
            "sell_date": sell_date.isoformat(),
            "buy_index": position.buy_index,
            "sell_index": index,
            "hold_days": index - position.buy_index,
            "shares": position.shares,
            "buy_price": round(position.buy_price, 4),
            "sell_price": round(price, 4),
            "pnl": round(proceeds - position.cost, 2),
            "return_pct": round((proceeds / position.cost - 1) * 100, 3),
            "reason": reason,
        })
        if experiment.cooldown:
            cooldown_until[symbol] = index + experiment.cooldown

    for index, trade_date in enumerate(dates):
        previous_date = dates[index - 1] if index > 0 else None

        # 0. 除权/拆股：开盘相对昨收跳变 >11%，按昨收/今开还原持股数
        if previous_date is not None:
            for symbol, position in positions.items():
                previous = bars.get((symbol, previous_date))
                bar = bars.get((symbol, trade_date))
                if not previous or not bar or not previous.close or not bar.open:
                    continue
                gap = bar.open / previous.close - 1
                if abs(gap) <= 0.11:
                    continue
                factor = previous.close / bar.open
                if 0.5 < factor < 2:
                    position.shares = max(1, round(position.shares * factor))
                    corporate_actions += 1

        # 1. 开盘卖出（上一交易日收盘决定的卖单）
        for symbol in list(pending_sells):
            bar = bars.get((symbol, trade_date))
            if not bar or not bar.open or bar.open <= 0:
                continue
            execute_sell(symbol, trade_date, bar.open, index,
                         pending_sells.pop(symbol))

        # 2. 开盘买入
        equity_open = cash
        for symbol, position in positions.items():
            bar = bars.get((symbol, trade_date))
            price = bar.open if bar and bar.open else last_close.get(symbol, position.buy_price)
            equity_open += position.shares * price

        for row in pending_buys:
            if len(positions) >= MAX_POSITIONS:
                break
            symbol = row["symbol"]
            if symbol in positions or symbol in pending_sells:
                continue
            bar = bars.get((symbol, trade_date))
            if not bar or not bar.open or bar.open <= 0:
                continue
            previous = bars.get((symbol, previous_date)) if previous_date else None
            if previous and previous.close:
                gap = bar.open / previous.close - 1
                if abs(gap) > 0.11 or gap >= LIMIT_UP_GUARD:
                    continue
            price = bar.open * (1 + SLIPPAGE)
            target = equity_open * POSITION_PCT
            shares = max(LOT, math.ceil(target / price / LOT) * LOT)
            while shares >= LOT:
                amount = shares * price
                cost = amount + commission(amount)
                if cost <= cash:
                    break
                shares -= LOT
            if shares < LOT:
                continue
            positions[symbol] = Position(
                symbol=symbol,
                name=row.get("name", symbol),
                shares=shares,
                cost=cost,
                buy_date=trade_date,
                buy_price=price,
                buy_index=index,
                max_close=bar.close or price,
            )
            cash -= cost
            last_close[symbol] = bar.close or price
        pending_buys = []

        # 3. 收盘前再核对除权，并用复权涨幅校准
        if previous_date is not None:
            for symbol, position in positions.items():
                previous = bars.get((symbol, previous_date))
                bar = bars.get((symbol, trade_date))
                if not previous or not bar or not previous.close or not bar.close:
                    continue
                gap = bar.open / previous.close - 1 if bar.open else 0
                if abs(gap) <= 0.11 or bar.pct_chg is None:
                    continue
                expected = previous.close * (1 + bar.pct_chg / 100)
                factor = expected / bar.close
                if 0.5 < factor < 2:
                    position.shares = max(1, round(position.shares * factor))
                    position.buy_price = position.cost / position.shares
                    corporate_actions += 1

        # 4. 更新持仓期内最高收盘
        for symbol, position in positions.items():
            bar = bars.get((symbol, trade_date))
            if bar and bar.close:
                position.max_close = max(position.max_close, bar.close)

        # 5. 收盘退出
        for symbol in list(positions):
            position = positions[symbol]
            if position.buy_date >= trade_date:
                continue  # T+1
            bar = bars.get((symbol, trade_date))
            if experiment.exit_rule == "neg_close":
                if bar and bar.close and bar.pct_chg is not None and bar.pct_chg < 0:
                    execute_sell(symbol, trade_date, bar.close, index, "转负")
                continue
            ma5 = _ma5(symbol, trade_date, all_dates, all_pos, bars)
            decision = _exit_decision(experiment.exit_rule, position, bar,
                                      index, ma5)
            if decision is None:
                continue
            venue, reason = decision
            if venue == "close":
                execute_sell(symbol, trade_date, bar.close, index, reason)

        # 6. 收盘估值
        invested = 0.0
        for symbol, position in positions.items():
            bar = bars.get((symbol, trade_date))
            if bar and bar.close:
                last_close[symbol] = bar.close
                price = bar.close
            else:
                price = last_close.get(symbol, position.buy_price)
            invested += position.shares * price
        equity = cash + invested
        curve.append({
            "date": trade_date.isoformat(),
            "equity": round(equity, 2),
            "cash": round(cash, 2),
            "invested": round(invested, 2),
            "positions": len(positions),
        })

        # 7. 次日开盘退出排队
        for symbol, position in positions.items():
            bar = bars.get((symbol, trade_date))
            if not bar or bar.pct_chg is None:
                continue
            if experiment.exit_rule == "neg_open" and bar.pct_chg < 0:
                pending_sells[symbol] = "转负(次日开盘)"
            elif (experiment.exit_rule == "neg_close" and bar.pct_chg < 0
                    and position.buy_date == trade_date):
                # 当日买入、当日转负：T+1 只能次日开盘卖
                pending_sells[symbol] = "当日买入转负(次日开盘)"

        # 8. 收盘选股，次日开盘买入
        if index < len(dates) - 1:
            slots = MAX_POSITIONS - (len(positions) - len(pending_sells))
            if slots > 0:
                candidates = []
                for row in _ordered(pools.get(trade_date, []), experiment.order,
                                    trade_date):
                    symbol = row["symbol"]
                    if not _universe_match(row, experiment.universe):
                        continue
                    if symbol in positions or symbol in pending_sells:
                        continue
                    if index <= cooldown_until.get(symbol, -1):
                        continue
                    candidates.append(row)
                    if experiment.window and len(candidates) >= experiment.window:
                        break
                pending_buys = candidates

    return {
        "experiment": experiment,
        "corporate_actions": corporate_actions,
        "curve": curve,
        "trades": trades,
        "open_positions": [
            {
                "symbol": position.symbol,
                "name": position.name,
                "shares": position.shares,
                "buy_date": position.buy_date.isoformat(),
                "buy_price": round(position.buy_price, 4),
                "last_close": round(last_close.get(position.symbol, position.buy_price), 4),
                "market_value": round(
                    position.shares * last_close.get(position.symbol, position.buy_price), 2),
            }
            for position in positions.values()
        ],
    }


def commission(amount: float) -> float:
    return max(MIN_COMMISSION, amount * COMMISSION_RATE)


def summarize(result):
    experiment: Experiment = result["experiment"]
    curve = result["curve"]
    final_equity = curve[-1]["equity"] if curve else INITIAL_CAPITAL
    peak = INITIAL_CAPITAL
    max_drawdown = 0.0
    for point in curve:
        peak = max(peak, point["equity"])
        max_drawdown = min(max_drawdown, point["equity"] / peak - 1)

    trades = result["trades"]
    wins = [trade for trade in trades if trade["pnl"] > 0]
    losses = [trade for trade in trades if trade["pnl"] < 0]
    gross_profit = sum(trade["pnl"] for trade in wins)
    gross_loss = abs(sum(trade["pnl"] for trade in losses))

    daily_returns = []
    for before, after in zip(curve, curve[1:]):
        if before["equity"] > 0:
            daily_returns.append(after["equity"] / before["equity"] - 1)
    avg_daily = sum(daily_returns) / len(daily_returns) if daily_returns else 0.0
    variance = (sum((value - avg_daily) ** 2 for value in daily_returns) /
                (len(daily_returns) - 1)) if len(daily_returns) > 1 else 0.0
    sharpe = (avg_daily / math.sqrt(variance) * math.sqrt(252)) if variance > 0 else 0.0

    return {
        "name": experiment.name,
        "universe": experiment.universe,
        "order": experiment.order,
        "window": experiment.window,
        "exit_rule": experiment.exit_rule,
        "cooldown": experiment.cooldown,
        "corporate_actions": result["corporate_actions"],
        "final_equity": round(final_equity, 2),
        "total_return_pct": round((final_equity / INITIAL_CAPITAL - 1) * 100, 3),
        "max_drawdown_pct": round(max_drawdown * 100, 3),
        "sharpe": round(sharpe, 2),
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if trades else None,
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss > 0 else None,
        "avg_trade_pct": round(sum(trade["return_pct"] for trade in trades) / len(trades), 3)
        if trades else None,
        "avg_hold_days": round(sum(trade["hold_days"] for trade in trades) / len(trades), 2)
        if trades else None,
        "avg_positions": round(sum(point["positions"] for point in curve) / len(curve), 2)
        if curve else 0,
        "avg_invested_pct": round(sum(point["invested"] / point["equity"]
                                      for point in curve) / len(curve) * 100, 1)
        if curve else 0,
        "exit_breakdown": dict(Counter(trade["reason"] for trade in trades)),
        "open_positions": result["open_positions"],
    }


# ---------------------------------------------------------------- Rank IC


def _average_ranks(values):
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    start = 0
    while start < len(values):
        end = start
        while end + 1 < len(values) and values[order[end + 1]] == values[order[start]]:
            end += 1
        rank = (start + end) / 2 + 1
        for position in range(start, end + 1):
            ranks[order[position]] = rank
        start = end + 1
    return ranks


def _pearson(left, right):
    count = len(left)
    if count < 3:
        return None
    mean_left = sum(left) / count
    mean_right = sum(right) / count
    covariance = sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right))
    variance_left = sum((a - mean_left) ** 2 for a in left)
    variance_right = sum((b - mean_right) ** 2 for b in right)
    if variance_left <= 0 or variance_right <= 0:
        return None
    return covariance / math.sqrt(variance_left * variance_right)


def _spearman(left, right):
    return _pearson(_average_ranks(left), _average_ranks(right))


FACTORS = [
    ("score", "综合评分"),
    ("bull_streak", "连阳天数"),
    ("volume_ratio", "量比"),
    ("amount", "成交额"),
    ("pct_chg", "当日涨幅"),
    ("turnover", "换手率"),
]
FACTOR_LABEL = dict(FACTORS)


def _factor_value(row, factor):
    if factor == "volume_ratio":
        return min(float(row.get("volume_ratio") or 0), 5.0)
    value = row.get(factor)
    return float(value) if value is not None else None


def _forward_open_to_close(symbol, index, horizon, dates, bars):
    """T+1 开盘买入，持有到 T+horizon 收盘。"""
    if index + horizon >= len(dates):
        return None
    buy = bars.get((symbol, dates[index + 1]))
    if not buy or not buy.open or buy.open <= 0:
        return None
    sell = bars.get((symbol, dates[index + horizon]))
    if not sell or not sell.close or sell.close <= 0:
        return None
    previous = bars.get((symbol, dates[index]))
    if previous and previous.close:
        gap = buy.open / previous.close - 1
        if abs(gap) > 0.11 or gap >= LIMIT_UP_GUARD:
            return None
    return sell.close / buy.open - 1


def factor_ic(pools, dates, bars, periods):
    """按区间输出各因子的 Rank IC（与前瞻收益的秩相关）。"""
    output = {}
    for period_name, period_dates in periods.items():
        if len(period_dates) < 3:
            continue
        date_index = {trade_date: index for index, trade_date in enumerate(dates)}
        for horizon in (1, 3, 5):
            for factor, _ in FACTORS:
                values = []
                for trade_date in period_dates:
                    index = date_index[trade_date]
                    rows = pools.get(trade_date, [])
                    left, right = [], []
                    for row in rows:
                        factor_value = _factor_value(row, factor)
                        forward = _forward_open_to_close(
                            row["symbol"], index, horizon, dates, bars)
                        if factor_value is None or forward is None:
                            continue
                        left.append(factor_value)
                        right.append(forward)
                    ic = _spearman(left, right)
                    if ic is not None:
                        values.append(ic)
                if not values:
                    continue
                mean_ic = sum(values) / len(values)
                variance = (sum((value - mean_ic) ** 2 for value in values) /
                            (len(values) - 1)) if len(values) > 1 else 0.0
                std = math.sqrt(variance)
                output[(period_name, horizon, factor)] = {
                    "mean_ic": round(mean_ic, 4),
                    "std": round(std, 4),
                    "icir": round(mean_ic / std, 2) if std > 0 else None,
                    "t_stat": round(mean_ic / std * math.sqrt(len(values)), 2)
                    if std > 0 else None,
                    "positive_ratio": round(
                        sum(1 for value in values if value > 0) / len(values), 2),
                    "days": len(values),
                }
    return output


def score_quintiles(pools, dates, bars, periods):
    """按综合评分分组，统计 T+1 开盘到 T+1/T+3/T+5 收盘的平均收益。"""
    output = {}
    for period_name, period_dates in periods.items():
        if len(period_dates) < 3:
            continue
        date_index = {trade_date: index for index, trade_date in enumerate(dates)}
        for horizon in (1, 3, 5):
            buckets = defaultdict(list)
            for trade_date in period_dates:
                index = date_index[trade_date]
                rows = []
                for row in pools.get(trade_date, []):
                    forward = _forward_open_to_close(
                        row["symbol"], index, horizon, dates, bars)
                    if forward is not None:
                        rows.append((row.get("score") or 0, forward))
                if len(rows) < 5:
                    continue
                rows.sort(key=lambda item: item[0])
                count = len(rows)
                for position, (_, forward) in enumerate(rows):
                    bucket = min(4, position * 5 // count)
                    buckets[bucket].append(forward)
            if not buckets:
                continue
            means = {
                bucket: (sum(values) / len(values) * 100 if values else None)
                for bucket, values in buckets.items()
            }
            output[(period_name, horizon)] = {
                "q1": round(means.get(0, 0), 3) if means.get(0) is not None else None,
                "q2": round(means.get(1, 0), 3) if means.get(1) is not None else None,
                "q3": round(means.get(2, 0), 3) if means.get(2) is not None else None,
                "q4": round(means.get(3, 0), 3) if means.get(3) is not None else None,
                "q5": round(means.get(4, 0), 3) if means.get(4) is not None else None,
                "q5_minus_q1": round((means.get(4) or 0) - (means.get(0) or 0), 3),
            }
    return output


def top_vs_pool(pools, dates, bars, periods):
    """每日 Top3 与全池平均的 T+1 日前瞻收益差。"""
    output = {}
    for period_name, period_dates in periods.items():
        if len(period_dates) < 3:
            continue
        date_index = {trade_date: index for index, trade_date in enumerate(dates)}
        diffs = []
        top_means, pool_means = [], []
        for trade_date in period_dates:
            index = date_index[trade_date]
            rows = []
            for row in pools.get(trade_date, []):
                forward = _forward_open_to_close(
                    row["symbol"], index, 1, dates, bars)
                if forward is not None:
                    rows.append((row.get("rank", 10**9), forward))
            if len(rows) < 3:
                continue
            rows.sort(key=lambda item: item[0])
            top_mean = sum(value for _, value in rows[:3]) / 3
            pool_mean = sum(value for _, value in rows) / len(rows)
            top_means.append(top_mean)
            pool_means.append(pool_mean)
            diffs.append(top_mean - pool_mean)
        if not diffs:
            continue
        mean_diff = sum(diffs) / len(diffs)
        output[period_name] = {
            "top3_mean_pct": round(sum(top_means) / len(top_means) * 100, 3),
            "pool_mean_pct": round(sum(pool_means) / len(pool_means) * 100, 3),
            "diff_pct": round(mean_diff * 100, 3),
            "win_ratio": round(sum(1 for diff in diffs if diff > 0) / len(diffs), 2),
            "days": len(diffs),
        }
    return output


# ---------------------------------------------------------------- 报告


def _period_defs(start, end):
    periods = {}
    h1 = [d for d in _all_sim_dates if date(2026, 1, 1) <= d <= date(2026, 6, 30)
          and start <= d <= end]
    summer = [d for d in _all_sim_dates if date(2026, 7, 1) <= d <= date(2026, 8, 31)
              and start <= d <= end]
    autumn = [d for d in _all_sim_dates if date(2026, 9, 1) <= d <= end
              and start <= d <= end]
    full = [d for d in _all_sim_dates if start <= d <= end]
    for name, values in (("2026-01—06", h1), ("2026-07—08", summer),
                         ("2026-09—10", autumn), ("全区间", full)):
        if len(values) >= 5:
            periods[name] = values
    return periods


_all_sim_dates: list[date] = []


def _fmt_pct(value):
    return "—" if value is None else f"{value:+.2f}%"


def _fmt_num(value, digits=2):
    return "—" if value is None else f"{value:.{digits}f}"


def _md_table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def _html_table(headers, rows):
    head = "".join(f"<th>{escape(str(cell))}</th>" for cell in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")


def _metric_row(summary, label):
    return [
        label,
        _fmt_pct(summary["total_return_pct"]),
        f"{summary['max_drawdown_pct']:.2f}%",
        summary["trades"],
        "—" if summary["win_rate_pct"] is None else f"{summary['win_rate_pct']:.1f}%",
        _fmt_num(summary["profit_factor"]),
        _fmt_num(summary["avg_hold_days"]),
        f"{summary['avg_invested_pct']:.0f}%",
    ]


METRIC_HEADERS = ["配置", "总收益", "最大回撤", "交易", "胜率", "盈亏比", "平均持有(日)", "平均仓位"]


def equity_svg(results, title):
    width, height = 1120, 520
    left, right, top, bottom = 82, 230, 44, 56
    plot_w, plot_h = width - left - right, height - top - bottom
    dates = [point["date"] for point in results[0]["curve"]]
    all_values = [point["equity"] for result in results for point in result["curve"]]
    low, high = min(all_values + [INITIAL_CAPITAL]), max(all_values + [INITIAL_CAPITAL])
    pad = max((high - low) * 0.08, 1000)
    low, high = low - pad, high + pad
    colors = ["#2563eb", "#059669", "#d97706", "#dc2626", "#7c3aed",
              "#0891b2", "#be185d", "#4d7c0f", "#9333ea", "#b45309"]

    def x_pos(index):
        return left + plot_w * index / max(len(dates) - 1, 1)

    def y_pos(value):
        return top + plot_h * (high - value) / max(high - low, 1)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="#ffffff"/>']
    for step in range(5):
        value = low + (high - low) * step / 4
        y = y_pos(value)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" '
                     f'font-family="monospace" font-size="10" fill="#6b7280">{value / 10000:.1f}万</text>')
    parts.append(f'<line x1="{left}" y1="{y_pos(INITIAL_CAPITAL):.1f}" x2="{left + plot_w}" '
                 f'y2="{y_pos(INITIAL_CAPITAL):.1f}" stroke="#9ca3af" stroke-dasharray="4 4"/>')
    for index, trade_date in enumerate(dates):
        if index % max(len(dates) // 8, 1) == 0:
            parts.append(f'<text x="{x_pos(index):.1f}" y="{height - 20}" text-anchor="middle" '
                         f'font-family="monospace" font-size="9" fill="#6b7280">{trade_date[5:]}</text>')
    for index, result in enumerate(results):
        color = colors[index % len(colors)]
        points = " ".join(f"{x_pos(position):.1f},{y_pos(point['equity']):.1f}"
                          for position, point in enumerate(result["curve"]))
        parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"/>')
    for index, result in enumerate(results):
        y = top + 14 + index * 19
        color = colors[index % len(colors)]
        parts.append(f'<line x1="{left + plot_w + 14}" y1="{y}" x2="{left + plot_w + 34}" y2="{y}" '
                     f'stroke="{color}" stroke-width="2"/>')
        parts.append(f'<text x="{left + plot_w + 40}" y="{y + 4}" font-family="sans-serif" '
                     f'font-size="10" fill="#374151">{escape(result["experiment"].name)}</text>')
    parts.append(f'<text x="{left}" y="24" font-family="sans-serif" font-size="14" '
                 f'font-weight="600" fill="#111827">{escape(title)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def build_report(out_dir, start, end, periods, benchmark_pcts, rank_results,
                 exit_results, robustness, rank_robustness, group_robustness,
                 ic, quintiles, top_pool, svg_rank, svg_exit):
    primary = "2026-07—08" if "2026-07—08" in periods else list(periods)[-1]

    # 排名消融
    rank_sections_md = []
    rank_sections_html = []
    for universe in ("all", "ge5"):
        rows = []
        for order, order_label in RANK_ORDERS:
            for window in RANK_WINDOWS:
                summary = rank_results[(universe, order, window)]
                rows.append(_metric_row(summary, f"{order_label} / "
                                        + ("全部" if window is None else f"Top{window}")))
        title = f"{UNIVERSE_LABEL[universe]}：排序因子 × 候选窗口（{primary}）"
        rank_sections_md.append(f"### {title}\n\n" +
                                _md_table(METRIC_HEADERS, rows))
        rank_sections_html.append(f"<h3>{escape(title)}</h3>" +
                                  _html_table(METRIC_HEADERS, rows))

    # 退出规则
    exit_rows_md = []
    for universe in ("all", "ge5"):
        for window in (3, 6):
            for rule in EXIT_ORDER:
                summary = exit_results[(universe, window, rule)]
                exit_rows_md.append(_metric_row(
                    summary, f"{UNIVERSE_LABEL[universe]} / Top{window} / {EXIT_LABEL[rule]}"))
    exit_table_md = _md_table(METRIC_HEADERS, exit_rows_md)
    exit_table_html = _html_table(METRIC_HEADERS, exit_rows_md)

    # IC
    ic_sections_md = []
    ic_sections_html = []
    for horizon in (1, 3, 5):
        rows = []
        for factor, factor_label in FACTORS:
            row = [factor_label]
            for period_name in periods:
                data = ic.get((period_name, horizon, factor), {})
                if not data:
                    row.append("—")
                else:
                    row.append(f"{data['mean_ic']:+.3f} (t={data['t_stat']})"
                               if data["t_stat"] is not None
                               else f"{data['mean_ic']:+.3f}")
            rows.append(row)
        headers = ["因子"] + list(periods)
        title = f"Rank IC（T+1 开盘 → 持有 {horizon} 日收盘）"
        ic_sections_md.append(f"### {title}\n\n" + _md_table(headers, rows))
        ic_sections_html.append(f"<h3>{escape(title)}</h3>" + _html_table(headers, rows))

    # 五分位
    quintile_rows = []
    for period_name in periods:
        for horizon in (1, 3, 5):
            data = quintiles.get((period_name, horizon))
            if not data:
                continue
            quintile_rows.append([
                f"{period_name} / {horizon}日",
                _fmt_pct(data["q1"]), _fmt_pct(data["q2"]), _fmt_pct(data["q3"]),
                _fmt_pct(data["q4"]), _fmt_pct(data["q5"]),
                _fmt_pct(data["q5_minus_q1"]),
            ])
    quintile_headers = ["区间 / 持有期", "Q1 低分", "Q2", "Q3", "Q4", "Q5 高分", "Q5-Q1"]

    # Top3 vs 全池
    top_rows = [
        [period_name, _fmt_pct(data["top3_mean_pct"]), _fmt_pct(data["pool_mean_pct"]),
         _fmt_pct(data["diff_pct"]), f"{data['win_ratio']:.0%}", data["days"]]
        for period_name, data in top_pool.items()
    ]

    # 稳健性
    robust_periods = [name for name in ("2026-01—06", "2026-07—08", "2026-09—10", "全区间")
                      if name in periods]
    robust_rows = []
    for label, values in robustness.items():
        robust_rows.append([label] + [_fmt_pct(values.get(name, {}).get("total_return_pct"))
                                      for name in robust_periods])
    robust_headers = ["配置"] + robust_periods

    # 排名因子跨区间
    rank_robust_periods = [name for name in ("2026-01—06", "2026-07—08",
                                             "2026-09—10", "全区间")
                           if name in periods]
    rank_robust_rows = []
    for order, order_label in RANK_ORDERS:
        for window in (1, 3, 6):
            values = rank_robustness[(order, window)]
            rank_robust_rows.append(
                [f"{order_label} / Top{window}"]
                + [_fmt_pct(values.get(name, {}).get("total_return_pct"))
                   for name in rank_robust_periods])
    rank_robust_headers = ["排序 / 窗口"] + rank_robust_periods

    group_rows = []
    for universe in ("all", "eq2", "eq3", "eq4", "ge5"):
        for rule, rule_label in (("neg_close", "旧口径"),
                                 ("neg_close_strict", "严格 T+1")):
            values = group_robustness[(universe, rule)]
            group_rows.append(
                [f"{UNIVERSE_LABEL[universe]} / {rule_label}"]
                + [_fmt_pct(values.get(name, {}).get("total_return_pct"))
                   for name in rank_robust_periods])
    group_headers = ["分组 / 退出"] + rank_robust_periods

    # 自动摘要
    all_rank = {window: rank_results[("all", "score", window)] for window in RANK_WINDOWS}
    random_rank = {window: rank_results[("all", "random", window)] for window in RANK_WINDOWS}
    best_exit_all = max(
        (exit_results[("all", 6, rule)] for rule in EXIT_ORDER),
        key=lambda item: item["total_return_pct"])
    worst_exit_all = min(
        (exit_results[("all", 6, rule)] for rule in EXIT_ORDER),
        key=lambda item: item["total_return_pct"])
    score_ic = ic.get((primary, 1, "score"), {})
    volume_ic = ic.get((primary, 1, "volume_ratio"), {})
    amount_ic = ic.get((primary, 1, "amount"), {})
    streak_ic = ic.get((primary, 1, "bull_streak"), {})
    legacy = robustness.get("score Top6 / 转负收盘(旧口径)", {})
    strict = robustness.get("score Top6 / 转负收盘(严格T+1)", {})
    ge5 = robustness.get("更高 score Top6 / 转负收盘", {})
    ge5_strict = robustness.get("更高 score Top6 / 严格T+1", {})
    score_rank = rank_robustness[("score", 6)]
    random_rank6 = rank_robustness[("random", 6)]
    summary_lines = [
        f"- {primary}：score Top6 {all_rank[6]['total_return_pct']:+.2f}% vs "
        f"随机 Top6 {random_rank[6]['total_return_pct']:+.2f}% vs "
        f"score 全部 {all_rank[None]['total_return_pct']:+.2f}%。",
        f"- {primary}：score Top1/3/5/6/10 = "
        + " / ".join(f"{all_rank[window]['total_return_pct']:+.2f}%" for window in
                     (1, 3, 5, 6, 10)) + "。",
        f"- {primary} 退出规则（最终形态 Top6）最好：{best_exit_all['name']} "
        f"{best_exit_all['total_return_pct']:+.2f}%；最差：{worst_exit_all['name']} "
        f"{worst_exit_all['total_return_pct']:+.2f}%。",
        f"- {primary} Rank IC（1 日）：评分 {score_ic.get('mean_ic', 0):+.3f}、"
        f"连阳 {streak_ic.get('mean_ic', 0):+.3f}、量比 {volume_ic.get('mean_ic', 0):+.3f}、"
        f"成交额 {amount_ic.get('mean_ic', 0):+.3f}。",
        "- 退出口径（score Top6，旧口径 → 严格 T+1）：" + "；".join(
            f"{name} {legacy[name]['total_return_pct']:+.2f}% → "
            f"{strict[name]['total_return_pct']:+.2f}%"
            for name in robust_periods
            if name in legacy and name in strict) + "。",
        "- 更高(≥5连阳) vs 最终形态（旧口径，score Top6）：" + "；".join(
            f"{name} {legacy[name]['total_return_pct']:+.2f}% → "
            f"{ge5[name]['total_return_pct']:+.2f}%"
            for name in robust_periods
            if name in legacy and name in ge5) + "。",
        "- 综合评分 Top6 vs 随机 Top6（旧口径）：" + "；".join(
            f"{name} {score_rank[name]['total_return_pct']:+.2f}% vs "
            f"{random_rank6[name]['total_return_pct']:+.2f}%"
            for name in robust_periods
            if name in score_rank and name in random_rank6) + "。",
        "- 更高(≥5连阳) + 严格 T+1： " + "；".join(
            f"{name} {ge5_strict[name]['total_return_pct']:+.2f}%"
            for name in robust_periods if name in ge5_strict) + "。",
    ]

    md = [
        "# 策略实验室：排名消融与退出规则", "",
        f"- 区间：{start} 至 {end}；主检验区间 {primary}",
        f"- 资金：每组独立 {INITIAL_CAPITAL:,.0f} 元；最多 {MAX_POSITIONS} 只；"
        f"单次目标仓位 {POSITION_PCT:.0%}，向上取整到 {LOT} 股",
        "- 信号：T 日收盘生成，T+1 开盘买入；开盘高开 ≥9.5% 不买",
        "- 费用：佣金 0.025%（最低 5 元）、卖出印花税 0.05%、双边滑点 0.1%",
        "- 基准（各区间全主板等权，未计费用）：" +
        "；".join(f"{name} {_fmt_pct(benchmark_pcts[name])}" for name in robust_periods),
        "", "## 自动摘要", "", *summary_lines, "",
        "## 1. 排名消融", "",
        "同一退出规则（转负当日收盘卖）下，只改排序因子与候选窗口。"
        "「全部」表示不截断候选，但仍最多持有 3 只。", "",
        *[section + "\n" for section in rank_sections_md],
        "## 2. Rank IC 与分组收益", "",
        "IC 为每日最终池内因子值与前瞻收益的 Spearman 相关，再对区间取均值。"
        "t 值绝对值越大越不像噪声；|t| < 2 时应视为无法区分于 0。", "",
        *[section + "\n" for section in ic_sections_md],
        "### 综合评分五分位（T+1 开盘买入）", "",
        _md_table(quintile_headers, quintile_rows), "",
        "### 评分 Top3 与全池平均（1 日前瞻）", "",
        _md_table(["区间", "Top3 均值", "全池均值", "差值", "差值>0 占比", "天数"], top_rows), "",
        "## 3. 退出规则对照", "",
        "选股统一用综合评分；窗口 Top3 与 Top6 分别列示。"
        "固定持有 N 日指买入后第 N 个交易日收盘卖出。", "",
        exit_table_md, "",
        "## 4. 跨区间稳健性", "",
        "### 分组 × 退出（各区间总收益）", "",
        "统一用综合评分 Top6，只改分组和退出规则。", "",
        _md_table(group_headers, group_rows), "",
        "### 排序因子 × 窗口（各区间总收益）", "",
        "统一用旧口径退出规则，只改排序因子与候选窗口。"
        "这一张表用来判断排名优势是否跨区间稳定。", "",
        _md_table(rank_robust_headers, rank_robust_rows), "",
        "### 配置 × 区间", "",
        _md_table(robust_headers, robust_rows), "",
        "## 5. 净值曲线", "",
        "### 排名消融（最终形态）", "",
        svg_rank, "",
        "### 退出规则（最终形态 Top6）", "",
        svg_exit, "",
        "## 6. 限制", "",
        "- 未复权价格；历史 ST 使用当前名称；退市股票缺失，存在幸存者偏差。",
        "- 涨停只做高开 9.5% 的粗略过滤，未模拟跌停无法卖出、停牌复牌与排队。",
        "- 固定持有/跌破 MA5/止损均按当日收盘成交，存在轻微执行假设。",
        "- 2026 上半年样本与最终池规则的形成期重叠，不能当作完全样本外。",
        "- 多组实验存在多重比较问题；报告中单组最好结果不应直接当作可交易结论。", "",
    ]
    (out_dir / "report.md").write_text("\n".join(md), encoding="utf-8")

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>策略实验室：排名消融与退出规则</title>
<style>
body {{ font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; margin: 32px auto; max-width: 1240px; color: #111827; }}
h1 {{ font-size: 24px; }} h2 {{ font-size: 17px; margin-top: 30px; border-bottom: 1px solid #e5e7eb; padding-bottom: 6px; }}
h3 {{ font-size: 14px; margin-top: 22px; }}
table {{ border-collapse: collapse; width: 100%; margin: 10px 0 18px; font-family: ui-monospace, monospace; font-size: 11px; }}
th, td {{ border-bottom: 1px solid #e5e7eb; padding: 5px 8px; text-align: right; }}
th:first-child, td:first-child {{ text-align: left; }}
th {{ color: #6b7280; font-weight: 600; background: #f9fafb; }}
.note {{ color: #4b5563; font-size: 12px; line-height: 1.7; }}
ul {{ font-size: 13px; line-height: 1.8; }}
svg {{ max-width: 100%; height: auto; border: 1px solid #e5e7eb; border-radius: 6px; margin-bottom: 18px; }}
</style></head><body>
<h1>策略实验室：排名消融与退出规则</h1>
<p class="note">区间 {start} 至 {end}；每组独立 {INITIAL_CAPITAL:,.0f} 元；最多 {MAX_POSITIONS} 只；单次目标仓位 {POSITION_PCT:.0%}；T 日收盘信号、T+1 开盘买入；佣金 0.025%（最低 5 元）、卖出印花税 0.05%、双边滑点 0.1%。<br>
基准（各区间全主板等权，未计费用）：{escape("；".join(f"{name} {_fmt_pct(benchmark_pcts[name])}" for name in robust_periods))}。</p>
<h2>自动摘要</h2><ul>{''.join(f'<li>{escape(line[2:])}</li>' for line in summary_lines)}</ul>
<h2>1. 排名消融</h2>
<p class="note">同一退出规则（转负当日收盘卖）下，只改排序因子与候选窗口。「全部」表示不截断候选，但仍最多持有 3 只。</p>
{''.join(rank_sections_html)}
<h2>2. Rank IC 与分组收益</h2>
<p class="note">IC 为每日最终池内因子值与前瞻收益的 Spearman 相关，再对区间取均值。t 值绝对值越大越不像噪声；|t| &lt; 2 时应视为无法区分于 0。</p>
{''.join(ic_sections_html)}
<h3>综合评分五分位（T+1 开盘买入）</h3>
{_html_table(quintile_headers, quintile_rows)}
<h3>评分 Top3 与全池平均（1 日前瞻）</h3>
{_html_table(["区间", "Top3 均值", "全池均值", "差值", "差值>0 占比", "天数"], top_rows)}
<h2>3. 退出规则对照</h2>
<p class="note">选股统一用综合评分；窗口 Top3 与 Top6 分别列示。固定持有 N 日指买入后第 N 个交易日收盘卖出。</p>
{exit_table_html}
<h2>4. 跨区间稳健性</h2>
<h3>分组 × 退出（各区间总收益）</h3>
<p class="note">统一用综合评分 Top6，只改分组和退出规则。</p>
{_html_table(group_headers, group_rows)}
<h3>排序因子 × 窗口（各区间总收益）</h3>
<p class="note">统一用旧口径退出规则，只改排序因子与候选窗口。这一张表用来判断排名优势是否跨区间稳定。</p>
{_html_table(rank_robust_headers, rank_robust_rows)}
<h3>配置 × 区间</h3>
{_html_table(robust_headers, robust_rows)}
<h2>5. 净值曲线</h2>
<h3>排名消融（最终形态）</h3>
{svg_rank}
<h3>退出规则（最终形态 Top6）</h3>
{svg_exit}
<h2>6. 限制</h2>
<p class="note">未复权价格；历史 ST 使用当前名称；退市股票缺失；涨停仅做高开 9.5% 过滤，未模拟跌停与停牌复牌；固定持有/MA5/止损按当日收盘成交；2026 上半年与规则形成期重叠；多组实验存在多重比较问题。</p>
</body></html>"""
    (out_dir / "report.html").write_text(html, encoding="utf-8")
    return md


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2026-01-01")
    parser.add_argument("--end", default="2026-10-19")
    parser.add_argument("--tag", default="2026-01_10")
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--refresh", action="store_true",
                        help="忽略本地 data-cache.pkl，重新从数据库载入")
    args = parser.parse_args()

    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    out_dir = TRADING_DIR / "results" / f"lab-{args.tag}"
    out_dir.mkdir(parents=True, exist_ok=True)

    cache_path = out_dir / "data-cache.pkl"
    if cache_path.exists() and not args.refresh:
        all_dates, dates, bars, benchmark_daily, pools = load_cache(cache_path)
        print(f"[lab] 读取缓存 {cache_path}（{len(dates)} 个交易日）", flush=True)
    else:
        db, tunnel = setup_database()
        try:
            all_dates, dates, bars, benchmark_daily = load_market(db, start, end)
            if not dates:
                raise RuntimeError("区间内没有交易日数据")
            pools = load_pools(db, dates)
        finally:
            db.close()
            if tunnel is not None:
                tunnel.terminate()
                try:
                    tunnel.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    tunnel.kill()
        with cache_path.open("wb") as handle:
            pickle.dump((all_dates, dates, bars, benchmark_daily, pools), handle,
                        protocol=pickle.HIGHEST_PROTOCOL)
        print(f"[lab] 数据缓存：{cache_path}", flush=True)

    global _all_sim_dates
    _all_sim_dates = dates
    periods = _period_defs(start, end)
    print(f"[lab] 区间：{list(periods)}", flush=True)
    benchmark_pcts = {name: round(benchmark_return(benchmark_daily, values), 3)
                      for name, values in periods.items()}
    print(f"[lab] 基准：{benchmark_pcts}", flush=True)
    all_pos = {trade_date: index for index, trade_date in enumerate(all_dates)}

    # 1) 排名消融（主区间 7—8 月）
    primary_name = "2026-07—08" if "2026-07—08" in periods else list(periods)[-1]
    primary_dates = periods[primary_name]
    rank_results = {}
    for universe in ("all", "ge5"):
        for order, _ in RANK_ORDERS:
            for window in RANK_WINDOWS:
                experiment = Experiment(universe, order, window, "neg_close")
                result = simulate(experiment, primary_dates, all_dates,
                                  all_pos, bars, pools)
                rank_results[(universe, order, window)] = summarize(result)
    print(f"[lab] 排名消融完成 {len(rank_results)} 组", flush=True)

    # 2) 退出规则（Top3 / Top6）
    exit_results = {}
    for universe in ("all", "ge5"):
        for window in (3, 6):
            for rule in EXIT_ORDER:
                experiment = Experiment(universe, "score", window, rule)
                result = simulate(experiment, primary_dates, all_dates,
                                  all_pos, bars, pools)
                exit_results[(universe, window, rule)] = summarize(result)
    print(f"[lab] 退出规则完成 {len(exit_results)} 组", flush=True)

    # 3) IC / 五分位 / Top3
    ic = factor_ic(pools, dates, bars, periods)
    quintiles = score_quintiles(pools, dates, bars, periods)
    top_pool = top_vs_pool(pools, dates, bars, periods)
    print(f"[lab] IC {len(ic)} 项，五分位 {len(quintiles)} 项", flush=True)

    # 4) 跨区间稳健性
    robustness = {}
    configs = [
        ("score Top6 / 转负收盘(旧口径)", Experiment("all", "score", 6, "neg_close")),
        ("score Top6 / 转负收盘(严格T+1)", Experiment("all", "score", 6, "neg_close_strict")),
        ("score Top3 / 转负收盘(旧口径)", Experiment("all", "score", 3, "neg_close")),
        ("score Top5 / 转负收盘(旧口径)", Experiment("all", "score", 5, "neg_close")),
        ("score 全部 / 转负收盘(旧口径)", Experiment("all", "score", None, "neg_close")),
        ("成交额 Top6 / 转负收盘", Experiment("all", "amount", 6, "neg_close")),
        ("量比 Top6 / 转负收盘", Experiment("all", "volume_ratio", 6, "neg_close")),
        ("涨幅 Top6 / 转负收盘", Experiment("all", "pct_chg", 6, "neg_close")),
        ("随机 Top6 / 转负收盘", Experiment("all", "random", 6, "neg_close")),
        ("score Top6 / 冷却2日", Experiment("all", "score", 6, "neg_close", 2)),
        ("score Top6 / 跌破MA5", Experiment("all", "score", 6, "ma5")),
        ("score Top6 / 持有1日", Experiment("all", "score", 6, "hold1")),
        ("score Top6 / 持有3日", Experiment("all", "score", 6, "hold3")),
        ("score Top6 / 持有5日", Experiment("all", "score", 6, "hold5")),
        ("score Top6 / 止损5%", Experiment("all", "score", 6, "stop5")),
        ("更高 score Top6 / 转负收盘", Experiment("ge5", "score", 6, "neg_close")),
        ("更高 score Top6 / 严格T+1", Experiment("ge5", "score", 6, "neg_close_strict")),
        ("更高 score Top6 / 持有1日", Experiment("ge5", "score", 6, "hold1")),
        ("更高 score Top3 / 转负收盘", Experiment("ge5", "score", 3, "neg_close")),
        ("更高 score Top6 / 持有3日", Experiment("ge5", "score", 6, "hold3")),
    ]
    for label, experiment in configs:
        values = {}
        for period_name, period_dates in periods.items():
            if len(period_dates) < 5:
                continue
            results = simulate(experiment, period_dates, all_dates,
                               all_pos, bars, pools)
            values[period_name] = summarize(results)
        robustness[label] = values
    print(f"[lab] 稳健性完成 {len(robustness)} 组 × {len(periods)} 区间", flush=True)

    rank_robustness = {}
    for order, _ in RANK_ORDERS:
        for window in (1, 3, 6):
            values = {}
            for period_name, period_dates in periods.items():
                if len(period_dates) < 5:
                    continue
                results = simulate(Experiment("all", order, window, "neg_close"),
                                   period_dates, all_dates, all_pos, bars, pools)
                values[period_name] = summarize(results)
            rank_robustness[(order, window)] = values
    print(f"[lab] 排名跨区间完成 {len(rank_robustness)} 组", flush=True)

    group_robustness = {}
    for universe in ("all", "eq2", "eq3", "eq4", "ge5"):
        for rule in ("neg_close", "neg_close_strict"):
            values = {}
            for period_name, period_dates in periods.items():
                if len(period_dates) < 5:
                    continue
                results = simulate(Experiment(universe, "score", 6, rule),
                                   period_dates, all_dates, all_pos, bars, pools)
                values[period_name] = summarize(results)
            group_robustness[(universe, rule)] = values
    print(f"[lab] 分组跨区间完成 {len(group_robustness)} 组", flush=True)

    # 5) 图表：排名窗口 + 退出规则
    rank_curve_results = []
    for window in (1, 3, 5, 6, 10, None):
        label = f"综合评分 {'全部' if window is None else f'Top{window}'}"
        experiment = Experiment("all", "score", window, "neg_close", label=label)
        result = simulate(experiment, primary_dates, all_dates, all_pos, bars, pools)
        rank_curve_results.append(result)
    svg_rank = equity_svg(rank_curve_results,
                          f"综合评分候选窗口（{primary_name}）")

    exit_curve_results = []
    for rule in ("neg_close", "neg_close_strict", "ma5", "hold3", "hold5"):
        experiment = Experiment("all", "score", 6, rule)
        result = simulate(experiment, primary_dates, all_dates, all_pos, bars, pools)
        exit_curve_results.append(result)
    svg_exit = equity_svg(exit_curve_results,
                          f"退出规则对照（{primary_name}，最终形态 Top6）")

    # 6) 输出
    build_report(out_dir, start, end, periods, benchmark_pcts, rank_results,
                 exit_results, robustness, rank_robustness, group_robustness,
                 ic, quintiles, top_pool, svg_rank, svg_exit)

    baseline = simulate(Experiment("all", "score", 6, "neg_close"),
                        primary_dates, all_dates, all_pos, bars, pools)
    payload = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "primary_period": primary_name,
        "benchmark_pct": benchmark_pcts,
        "initial_capital": INITIAL_CAPITAL,
        "position_pct": POSITION_PCT,
        "max_positions": MAX_POSITIONS,
        "fees": {
            "commission_rate": COMMISSION_RATE,
            "min_commission": MIN_COMMISSION,
            "stamp_rate": STAMP_RATE,
            "slippage": SLIPPAGE,
        },
        "rank_results": [
            {**summary, "key": list(key)}
            for key, summary in rank_results.items()
        ],
        "exit_results": [
            {**summary, "key": list(key)}
            for key, summary in exit_results.items()
        ],
        "robustness": {
            label: {name: summary for name, summary in values.items()}
            for label, values in robustness.items()
        },
        "rank_robustness": [
            {"order": order, "window": window,
             "periods": {name: summary for name, summary in values.items()}}
            for (order, window), values in rank_robustness.items()
        ],
        "group_robustness": [
            {"universe": universe, "exit_rule": rule,
             "periods": {name: summary for name, summary in values.items()}}
            for (universe, rule), values in group_robustness.items()
        ],
        "ic": [
            {"period": period, "horizon": horizon, "factor": factor, **data}
            for (period, horizon, factor), data in ic.items()
        ],
        "quintiles": [
            {"period": period, "horizon": horizon, **data}
            for (period, horizon), data in quintiles.items()
        ],
        "top_vs_pool": top_pool,
        "baseline_trades": baseline["trades"],
        "baseline_curve": baseline["curve"],
    }
    (out_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")

    with (out_dir / "experiments.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["suite", "universe", "order", "window", "exit_rule",
                         "cooldown", "total_return_pct", "max_drawdown_pct",
                         "trades", "win_rate_pct", "profit_factor",
                         "avg_hold_days", "avg_invested_pct"])
        for summary in rank_results.values():
            writer.writerow(["rank", summary["universe"], summary["order"],
                             summary["window"], summary["exit_rule"],
                             summary["cooldown"], summary["total_return_pct"],
                             summary["max_drawdown_pct"], summary["trades"],
                             summary["win_rate_pct"], summary["profit_factor"],
                             summary["avg_hold_days"], summary["avg_invested_pct"]])
        for summary in exit_results.values():
            writer.writerow(["exit", summary["universe"], summary["order"],
                             summary["window"], summary["exit_rule"],
                             summary["cooldown"], summary["total_return_pct"],
                             summary["max_drawdown_pct"], summary["trades"],
                             summary["win_rate_pct"], summary["profit_factor"],
                             summary["avg_hold_days"], summary["avg_invested_pct"]])
        for label, values in robustness.items():
            for period_name, summary in values.items():
                writer.writerow(["robust", f"{label} @ {period_name}", "", "", "", "",
                                 summary["total_return_pct"],
                                 summary["max_drawdown_pct"], summary["trades"],
                                 summary["win_rate_pct"], summary["profit_factor"],
                                 summary["avg_hold_days"], summary["avg_invested_pct"]])

    report_path = out_dir / "report.html"
    print(f"[lab] 报告：{report_path}", flush=True)
    if not args.no_open:
        if EDGE.exists():
            subprocess.Popen([str(EDGE), "--new-window", report_path.as_uri()],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.startfile(report_path)  # noqa: S606


if __name__ == "__main__":
    main()
