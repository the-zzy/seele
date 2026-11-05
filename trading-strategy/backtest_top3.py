"""Top3 轮动回测：五个连阳分组各自独立，10 万本金，7—8 月。

规则：
- T 日收盘生成信号，T+1 开盘买入，遵守 T+1。
- 退出：
  - close：收盘涨幅转负当日收盘卖；当天买入的顺延到次日开盘卖。
  - strict：收盘涨幅转负当日收盘卖；当天买入的不在次日开盘强制卖出，
    等到买入后的下一交易日收盘再判断。
  - open：收盘涨幅转负后，次日开盘卖。
- 最多 3 只；每次买入目标为当前总资产的 30%，向上取整到 100 股，
  现金不足时按 100 股递减。
- 每只股票独立复利；五个分组分别从 100,000 元开始。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "seele-backend"
RESULT_DIR = ROOT / "trading-strategy" / "results" / "2026-07_08" / "top3-backtest"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

START = date(2026, 7, 1)
END = date(2026, 8, 31)
INITIAL_CAPITAL = 100_000.0
POSITION_PCT = 0.30
MIN_BUY_AMOUNT = 0.0
MAX_POSITIONS = 3
LOT = 100
COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
STAMP_RATE = 0.0005
SLIPPAGE = 0.001
LIMIT_UP_GUARD = 0.095

GROUPS = [
    ("最终形态", 0),
    ("2连阳", 2),
    ("3连阳", 3),
    ("4连阳", 4),
    ("更高", 5),
]
COLORS = ["#2563eb", "#059669", "#d97706", "#dc2626", "#7c3aed"]


@dataclass
class Bar:
    open: float | None
    close: float | None
    pct_chg: float | None
    ma10: float | None = None


@dataclass
class Position:
    symbol: str
    name: str
    shares: int
    cost: float
    buy_date: date
    buy_price: float


def _f(value):
    return float(value) if value is not None else None


def setup_database():
    """复用 start.py 的 SSH 隧道，保证脚本和运行中的后端一致。"""
    sys.path.insert(0, str(BACKEND))
    os.chdir(BACKEND)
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
        print(f"[backtest] SSH 隧道 127.0.0.1:{local_port}", flush=True)

    from app.database import SessionLocal

    return SessionLocal(), tunnel


def load_market_data(db):
    from sqlalchemy import func
    from app import models

    dates = [row[0] for row in (
        db.query(models.StockDaily.trade_date)
        .filter(models.StockDaily.trade_date >= START,
                models.StockDaily.trade_date <= END)
        .distinct().order_by(models.StockDaily.trade_date).all()
    )]
    bars = {}
    for symbol, trade_date, open_price, close, pct_chg, ma10 in (
        db.query(models.StockDaily.symbol, models.StockDaily.trade_date,
                 models.StockDaily.open, models.StockDaily.close,
                 models.StockDaily.pct_chg, models.StockDailyIndicator.ma10)
        .outerjoin(models.StockDailyIndicator,
                   (models.StockDailyIndicator.symbol == models.StockDaily.symbol)
                   & (models.StockDailyIndicator.trade_date == models.StockDaily.trade_date))
        .filter(models.StockDaily.trade_date >= START,
                models.StockDaily.trade_date <= END).all()
    ):
        bars[(symbol, trade_date)] = Bar(_f(open_price), _f(close), _f(pct_chg), _f(ma10))

    benchmark_rows = (
        db.query(models.StockDaily.trade_date, func.avg(models.StockDaily.pct_chg))
        .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
        .filter(models.StockDaily.trade_date >= START,
                models.StockDaily.trade_date <= END,
                models.StockBasic.market == "主板",
                models.StockBasic.symbol.op("REGEXP")(r"^(00|60)[0-9]{4}$"))
        .group_by(models.StockDaily.trade_date)
        .order_by(models.StockDaily.trade_date).all()
    )
    benchmark = 1.0
    for _, average in benchmark_rows:
        benchmark *= 1 + float(average or 0) / 100
    benchmark_pct = (benchmark - 1) * 100
    print(f"[backtest] {len(dates)} 个交易日，{len(bars):,} 条日线；"
          f"等权主板基准 {benchmark_pct:+.2f}%", flush=True)
    return dates, bars, benchmark_pct


def load_signals(db, dates):
    from app.services.trading_strategy_pool import get_strategy_pool

    signals = {}
    for index, trade_date in enumerate(dates, start=1):
        for name, streak in GROUPS:
            data = get_strategy_pool(
                db, trade_date=trade_date, layer=3, streak=streak,
                page_size=20, sort_field="rank", sort_order="asc",
            )
            signals[(trade_date, streak)] = data["list"]
        if index % 5 == 0 or index == len(dates):
            print(f"[backtest] 信号 {index}/{len(dates)} {trade_date}", flush=True)
    return signals


def commission(amount: float) -> float:
    return max(MIN_COMMISSION, amount * COMMISSION_RATE)


def simulate(name: str, streak: int, dates, bars, signals, exit_mode: str = "close"):
    cash = INITIAL_CAPITAL
    positions: dict[str, Position] = {}
    pending_sells: set[str] = set()
    pending_buys: list[str] = []
    last_close: dict[str, float] = {}
    curve = []
    trades = []
    corporate_actions = 0

    def execute_sell(symbol: str, sell_date: date, raw_price: float):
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
            "shares": position.shares,
            "buy_price": round(position.buy_price, 4),
            "sell_price": round(price, 4),
            "pnl": round(proceeds - position.cost, 2),
            "return_pct": round((proceeds / position.cost - 1) * 100, 3),
        })

    for index, trade_date in enumerate(dates):
        previous_date = dates[index - 1] if index > 0 else None

        # 0. 除权/拆股：用昨收 / 今开还原持股数，避免把除权缺口当成亏损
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

        # 1. 开盘卖出（前一日未能按收盘价卖出的持仓）
        for symbol in list(pending_sells):
            bar = bars.get((symbol, trade_date))
            if not bar or not bar.open or bar.open <= 0:
                continue
            execute_sell(symbol, trade_date, bar.open)
            pending_sells.discard(symbol)

        # 2. 开盘买入（前一日收盘信号）
        equity_open = cash
        for symbol, position in positions.items():
            bar = bars.get((symbol, trade_date))
            price = bar.open if bar and bar.open else last_close.get(symbol, position.buy_price)
            equity_open += position.shares * price

        for symbol in pending_buys:
            if len(positions) >= MAX_POSITIONS:
                break
            if symbol in positions or symbol in pending_sells:
                continue
            bar = bars.get((symbol, trade_date))
            if not bar or not bar.open or bar.open <= 0:
                continue
            previous = bars.get((symbol, dates[index - 1])) if index > 0 else None
            if previous and previous.close:
                gap = bar.open / previous.close - 1
                if abs(gap) > 0.11 or gap >= LIMIT_UP_GUARD:
                    continue
            price = bar.open * (1 + SLIPPAGE)
            target = max(equity_open * POSITION_PCT, MIN_BUY_AMOUNT)
            shares = max(LOT, math.ceil(target / price / LOT) * LOT)
            while shares >= LOT:
                amount = shares * price
                cost = amount + commission(amount)
                if cost <= cash and cost > MIN_BUY_AMOUNT:
                    break
                shares -= LOT
            if shares < LOT:
                continue
            signal_row = next((row for row in signals.get((dates[index - 1], streak), [])
                               if row["symbol"] == symbol), {})
            positions[symbol] = Position(
                symbol=symbol,
                name=signal_row.get("name", symbol),
                shares=shares,
                cost=cost,
                buy_date=trade_date,
                buy_price=price,
            )
            cash -= cost
        pending_buys = []

        # 2.5 收盘前再核对一次除权/拆股，并按复权涨幅校准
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

        # 2.6 收盘卖出：持仓涨幅 < 0 时按当日收盘卖出（当天买入的留到次日，满足 T+1）
        # close=旧口径，当日买入的次日开盘强制卖出；strict=严格 T+1，等到买入后的
        # 下一交易日收盘再判断，不在次日开盘无条件卖出。
        if exit_mode in ("close", "strict"):
            for symbol in list(positions):
                position = positions[symbol]
                bar = bars.get((symbol, trade_date))
                if (position.buy_date < trade_date and bar and bar.close
                        and bar.pct_chg is not None and bar.pct_chg < 0):
                    execute_sell(symbol, trade_date, bar.close)

        # 3. 收盘估值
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

        # 4. 收盘卖出信号：open 全部顺延次日开盘；close 只把当天买入的顺延；
        #    strict 不排队，当天买入的等下一交易日收盘再判断。
        for symbol, position in positions.items():
            bar = bars.get((symbol, trade_date))
            if exit_mode == "profit_ma10":
                if (position.buy_date <= trade_date and bar and bar.close and bar.ma10
                        and bar.close < bar.ma10):
                    amount = position.shares * bar.close * (1 - SLIPPAGE)
                    net_proceeds = amount - commission(amount) - amount * STAMP_RATE
                    if net_proceeds > position.cost:
                        pending_sells.add(symbol)
                continue
            if not bar or bar.pct_chg is None or bar.pct_chg >= 0:
                continue
            if exit_mode == "open" or (
                    exit_mode == "close" and position.buy_date == trade_date):
                pending_sells.add(symbol)

        # 5. 收盘买入信号：给次日开盘留出预计空位
        if index < len(dates) - 1:
            slots = MAX_POSITIONS - (len(positions) - len(pending_sells))
            if slots > 0:
                candidates = []
                for row in signals.get((trade_date, streak), []):
                    symbol = row["symbol"]
                    if symbol in positions or symbol in pending_sells:
                        continue
                    candidates.append(symbol)
                    if len(candidates) >= max(slots * 2, 3):
                        break
                pending_buys = candidates

    return {
        "name": name,
        "streak": streak,
        "exit_mode": exit_mode,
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
                "market_value": round(position.shares * last_close.get(position.symbol, position.buy_price), 2),
            }
            for position in positions.values()
        ],
    }


def summarize(result):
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

    monthly = {}
    for point in curve:
        monthly[point["date"][:7]] = point["equity"]
    month_returns = {}
    previous = INITIAL_CAPITAL
    for month, equity in sorted(monthly.items()):
        month_returns[month] = (equity / previous - 1) * 100
        previous = equity

    daily_returns = []
    for before, after in zip(curve, curve[1:]):
        if before["equity"] > 0:
            daily_returns.append(after["equity"] / before["equity"] - 1)
    avg_daily = sum(daily_returns) / len(daily_returns) if daily_returns else 0.0
    variance = (sum((value - avg_daily) ** 2 for value in daily_returns) /
                (len(daily_returns) - 1)) if len(daily_returns) > 1 else 0.0
    sharpe = (avg_daily / math.sqrt(variance) * math.sqrt(252)) if variance > 0 else 0.0

    return {
        "name": result["name"],
        "streak": result["streak"],
        "exit_mode": result.get("exit_mode", "close"),
        "corporate_actions": result.get("corporate_actions", 0),
        "initial_capital": INITIAL_CAPITAL,
        "final_equity": round(final_equity, 2),
        "total_return_pct": round((final_equity / INITIAL_CAPITAL - 1) * 100, 3),
        "max_drawdown_pct": round(max_drawdown * 100, 3),
        "sharpe": round(sharpe, 2),
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if trades else None,
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss > 0 else None,
        "avg_trade_pct": round(sum(trade["return_pct"] for trade in trades) / len(trades), 3) if trades else None,
        "avg_positions": round(sum(point["positions"] for point in curve) / len(curve), 2) if curve else 0,
        "avg_invested_pct": round(sum(point["invested"] / point["equity"] for point in curve) / len(curve) * 100, 1) if curve else 0,
        "month_returns_pct": {month: round(value, 3) for month, value in month_returns.items()},
        "open_positions": result["open_positions"],
    }


def equity_svg(results):
    width, height = 1120, 540
    left, right, top, bottom = 82, 150, 44, 60
    plot_w, plot_h = width - left - right, height - top - bottom
    dates = [point["date"] for point in results[0]["curve"]]
    all_values = [point["equity"] for result in results for point in result["curve"]]
    low, high = min(all_values + [INITIAL_CAPITAL]), max(all_values + [INITIAL_CAPITAL])
    pad = max((high - low) * 0.08, 1000)
    low, high = low - pad, high + pad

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
            parts.append(f'<text x="{x_pos(index):.1f}" y="{height - 22}" text-anchor="middle" '
                         f'font-family="monospace" font-size="9" fill="#6b7280">{trade_date[5:]}</text>')
    for result, color in zip(results, COLORS):
        points = " ".join(f"{x_pos(index):.1f},{y_pos(point['equity']):.1f}"
                          for index, point in enumerate(result["curve"]))
        parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"/>')
    for index, (result, color) in enumerate(zip(results, COLORS)):
        y = top + 18 + index * 22
        parts.append(f'<line x1="{left + plot_w + 18}" y1="{y}" x2="{left + plot_w + 42}" y2="{y}" '
                     f'stroke="{color}" stroke-width="2"/>')
        parts.append(f'<text x="{left + plot_w + 48}" y="{y + 4}" font-family="sans-serif" '
                     f'font-size="11" fill="#374151">{escape(result["name"])}</text>')
    parts.append(f'<text x="{left}" y="22" font-family="sans-serif" font-size="14" '
                 f'font-weight="600" fill="#111827">Top3 组合净值（初始 {INITIAL_CAPITAL:,.0f} 元，2026-07—08）</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def markdown_report(results, summaries, svg, benchmark_pct):
    exit_mode = results[0].get("exit_mode")
    if exit_mode == "close":
        exit_text = "持仓涨幅 < 0 时当日收盘卖出（当天买入的顺延到次日开盘，满足 T+1）"
    elif exit_mode == "strict":
        exit_text = "持仓涨幅 < 0 时当日收盘卖出（当天买入的不在次日开盘强制卖出，等到下一交易日收盘再判断）"
    elif exit_mode == "profit_ma10":
        exit_text = "收盘价跌破 MA10 且扣费后盈利时，次日开盘卖出"
    else:
        exit_text = "持仓涨幅 < 0 时次日开盘卖出"
    lines = [
        "# Top3 五组回测（2026-07—08）", "",
        f"- 初始本金：{INITIAL_CAPITAL:,.0f} 元/组",
        f"- 测试区间：{START} 至 {END}，{len(results[0]['curve'])} 个交易日",
        f"- 同期全主板等权（每日再平衡，未计费用）基准：{benchmark_pct:+.2f}%",
        f"- 最多持仓：{MAX_POSITIONS} 只；单次目标仓位：总资产的 {POSITION_PCT:.0%}，向上取整到 {LOT} 股",
        f"- 单笔买入总成本必须严格大于 {MIN_BUY_AMOUNT:,.0f} 元",
        f"- 信号：T 日收盘生成，T+1 开盘买入；{exit_text}",
        "- 费用：佣金 0.025%（最低 5 元）、卖出印花税 0.05%、双边滑点 0.1%",
        "- 开盘接近涨停（高开 ≥ 9.5%）不买入；停牌/缺当日行情不成交",
        "- 开盘相对昨收跳变 >11% 视为除权/拆股：按昨收/今开还原持股数，再用当日涨幅校准，避免把除权缺口当成亏损", "",
        "## 总览", "",
        "| 分组 | 期末权益 | 总收益 | 最大回撤 | 交易次数 | 胜率 | 盈亏比 | 平均仓位 | 平均持仓 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for summary in summaries:
        win_rate = f"{summary['win_rate_pct']:.1f}%" if summary["win_rate_pct"] is not None else "—"
        profit_factor = f"{summary['profit_factor']:.2f}" if summary["profit_factor"] is not None else "—"
        lines.append(
            f"| {summary['name']} | {summary['final_equity']:,.0f} | "
            f"{summary['total_return_pct']:+.2f}% | {summary['max_drawdown_pct']:.2f}% | "
            f"{summary['trades']} | {win_rate} | {profit_factor} | "
            f"{summary['avg_invested_pct']:.1f}% | {summary['avg_positions']:.2f} |"
        )
    lines += ["", "## 月度收益", "", "| 分组 | 2026-07 | 2026-08 |", "|---|---:|---:|"]
    for summary in summaries:
        months = summary["month_returns_pct"]
        lines.append(f"| {summary['name']} | {months.get('2026-07', 0):+.2f}% | {months.get('2026-08', 0):+.2f}% |")
    lines += ["", "## 期末持仓（2026-08-31 收盘）", ""]
    for summary in summaries:
        lines += [f"### {summary['name']}", ""]
        if not summary["open_positions"]:
            lines += ["无", ""]
            continue
        lines += ["| 代码 | 名称 | 股数 | 买入日 | 买入价 | 期末价 | 市值 |",
                  "|---|---|---:|---|---:|---:|---:|"]
        for position in summary["open_positions"]:
            lines.append(
                f"| {position['symbol']} | {escape(position['name'])} | {position['shares']} | "
                f"{position['buy_date']} | {position['buy_price']:.2f} | "
                f"{position['last_close']:.2f} | {position['market_value']:,.0f} |"
            )
        lines.append("")
    lines += ["## 净值曲线", "", svg, ""]
    for result, summary in zip(results, summaries):
        lines += [f"## {summary['name']} 交易明细", "",
                  "| 买入日 | 卖出日 | 代码 | 名称 | 股数 | 买入价 | 卖出价 | 盈亏 | 收益率 |",
                  "|---|---|---|---|---:|---:|---:|---:|---:|"]
        for trade in result["trades"][:30]:
            lines.append(
                f"| {trade['buy_date']} | {trade['sell_date']} | {trade['symbol']} | "
                f"{escape(trade['name'])} | {trade['shares']} | {trade['buy_price']:.2f} | "
                f"{trade['sell_price']:.2f} | {trade['pnl']:+,.0f} | {trade['return_pct']:+.2f}% |"
            )
        if not result["trades"]:
            lines.append("| — | — | — | 无成交 | — | — | — | — | — |")
        lines.append("")
    lines += ["## 限制", "",
              "- 使用未复权收盘价/开盘价；分红送转会影响价格与收益。",
              "- 历史 ST 使用当前股票名称；退市股票不在库，存在幸存者偏差。",
              "- 涨停只做高开 9.5% 的粗略过滤，未模拟排队、跌停无法卖出、停牌复牌等情况。",
              "- 排名评分是启发式因子，不是已验证的收益预测；本报告只验证该规则在 7—8 月的表现。", ""]
    return "\n".join(lines)


def html_report(summaries, results, svg, benchmark_pct):
    exit_mode = results[0].get("exit_mode")
    if exit_mode == "close":
        exit_text = "持仓涨幅 &lt; 0 时当日收盘卖出（当天买入的顺延到次日开盘）"
    elif exit_mode == "strict":
        exit_text = "持仓涨幅 &lt; 0 时当日收盘卖出（当天买入的不在次日开盘强制卖出，等到下一交易日收盘再判断）"
    elif exit_mode == "profit_ma10":
        exit_text = "收盘价跌破 MA10 且扣费后盈利时，次日开盘卖出"
    else:
        exit_text = "持仓涨幅 &lt; 0 时次日开盘卖出"
    summary_rows = []
    for summary in summaries:
        win_rate = f"{summary['win_rate_pct']:.1f}%" if summary["win_rate_pct"] is not None else "—"
        profit_factor = f"{summary['profit_factor']:.2f}" if summary["profit_factor"] is not None else "—"
        summary_rows.append(
            "<tr>"
            f"<td>{escape(summary['name'])}</td>"
            f"<td>{summary['final_equity']:,.0f}</td>"
            f"<td>{summary['total_return_pct']:+.2f}%</td>"
            f"<td>{summary['max_drawdown_pct']:.2f}%</td>"
            f"<td>{summary['trades']}</td>"
            f"<td>{win_rate}</td>"
            f"<td>{profit_factor}</td>"
            f"<td>{summary['avg_invested_pct']:.1f}%</td>"
            f"<td>{summary['avg_positions']:.2f}</td>"
            "</tr>"
        )
    month_rows = []
    for summary in summaries:
        months = summary["month_returns_pct"]
        month_rows.append(
            f"<tr><td>{escape(summary['name'])}</td>"
            f"<td>{months.get('2026-07', 0):+.2f}%</td>"
            f"<td>{months.get('2026-08', 0):+.2f}%</td></tr>"
        )
    position_sections = []
    for summary in summaries:
        position_rows = []
        for position in summary["open_positions"]:
            position_rows.append(
                "<tr>"
                f"<td>{position['symbol']}</td><td>{escape(position['name'])}</td>"
                f"<td>{position['shares']}</td><td>{position['buy_date']}</td>"
                f"<td>{position['buy_price']:.2f}</td><td>{position['last_close']:.2f}</td>"
                f"<td>{position['market_value']:,.0f}</td>"
                "</tr>"
            )
        if not position_rows:
            position_rows.append("<tr><td colspan='7'>无</td></tr>")
        position_sections.append(
            f"<h3>{escape(summary['name'])}</h3>"
            "<table><thead><tr><th>代码</th><th>名称</th><th>股数</th><th>买入日</th>"
            "<th>买入价</th><th>期末价</th><th>市值</th></tr></thead>"
            f"<tbody>{''.join(position_rows)}</tbody></table>"
        )
    trade_sections = []
    for result in results:
        rows = []
        for trade in result["trades"]:
            rows.append(
                "<tr>"
                f"<td>{trade['buy_date']}</td><td>{trade['sell_date']}</td>"
                f"<td>{trade['symbol']}</td><td>{escape(trade['name'])}</td>"
                f"<td>{trade['shares']}</td><td>{trade['buy_price']:.2f}</td>"
                f"<td>{trade['sell_price']:.2f}</td><td>{trade['pnl']:+,.0f}</td>"
                f"<td>{trade['return_pct']:+.2f}%</td>"
                "</tr>"
            )
        if not rows:
            rows.append("<tr><td colspan='9'>无成交</td></tr>")
        trade_sections.append(
            f"<h3>{escape(result['name'])} 交易明细</h3>"
            "<table><thead><tr><th>买入日</th><th>卖出日</th><th>代码</th><th>名称</th>"
            "<th>股数</th><th>买入价</th><th>卖出价</th><th>盈亏</th><th>收益率</th>"
            f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
        )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Top3 五组回测</title>
<style>
body {{ font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; margin: 32px auto; max-width: 1180px; color: #111827; }}
h1 {{ font-size: 24px; }} h2 {{ font-size: 16px; margin-top: 28px; border-bottom: 1px solid #e5e7eb; padding-bottom: 6px; }}
h3 {{ font-size: 14px; margin-top: 20px; }}
table {{ border-collapse: collapse; width: 100%; margin: 10px 0 18px; font-family: ui-monospace, monospace; font-size: 11px; }}
th, td {{ border-bottom: 1px solid #e5e7eb; padding: 6px 8px; text-align: right; }}
th:first-child, td:first-child, th:nth-child(4), td:nth-child(4) {{ text-align: left; }}
th {{ color: #6b7280; font-weight: 600; background: #f9fafb; }}
.note {{ color: #4b5563; font-size: 12px; margin: 4px 0; }}
svg {{ max-width: 100%; height: auto; border: 1px solid #e5e7eb; border-radius: 6px; }}
</style></head><body>
<h1>Top3 五组回测（2026-07—08）</h1>
<p class="note">初始本金 {INITIAL_CAPITAL:,.0f} 元/组；最多 3 只；单次目标仓位为总资产的 30%，买入总成本严格大于 {MIN_BUY_AMOUNT:,.0f} 元，向上取整到 100 股；T 日收盘信号，T+1 开盘买入；{exit_text}；佣金 0.025%（最低 5 元）、卖出印花税 0.05%、双边滑点 0.1%；开盘相对昨收跳变 &gt;11% 视为除权/拆股并还原持股数。<br>同期全主板等权（每日再平衡，未计费用）基准：{benchmark_pct:+.2f}%。</p>
<h2>总览</h2>
<table><thead><tr><th>分组</th><th>期末权益</th><th>总收益</th><th>最大回撤</th><th>交易次数</th><th>胜率</th><th>盈亏比</th><th>平均仓位</th><th>平均持仓</th></tr></thead>
<tbody>{''.join(summary_rows)}</tbody></table>
<h2>月度收益</h2>
<table><thead><tr><th>分组</th><th>2026-07</th><th>2026-08</th></tr></thead>
<tbody>{''.join(month_rows)}</tbody></table>
<h2>期末持仓（2026-08-31 收盘）</h2>
{''.join(position_sections)}
<h2>净值曲线</h2>
{svg}
{''.join(trade_sections)}
<h2>限制</h2>
<p class="note">未复权价格；历史 ST 使用当前名称；退市股票缺失；涨停仅做高开 9.5% 过滤，未模拟排队、跌停与停牌复牌。</p>
</body></html>"""


def main():
    global INITIAL_CAPITAL, MIN_BUY_AMOUNT
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-open", action="store_true", help="不自动打开报告窗口")
    parser.add_argument("--mode", choices=("close", "open", "strict", "profit_ma10"), default="close",
                        help="close=转负当日收盘卖（当天买入顺延次日开盘）；"
                             "strict=严格 T+1，当天买入的不在次日开盘强制卖出；"
                             "open=转负次日开盘卖")
    parser.add_argument("--tag", default="",
                        help="输出子目录后缀，避免覆盖默认报告，如 strict")
    parser.add_argument("--capital", type=float, default=INITIAL_CAPITAL)
    parser.add_argument("--min-buy", type=float, default=0.0,
                        help="每笔买入总成本必须严格大于此金额")
    args = parser.parse_args()
    INITIAL_CAPITAL = args.capital
    MIN_BUY_AMOUNT = args.min_buy

    out_dir = RESULT_DIR if not args.tag else RESULT_DIR.parent / f"top3-{args.tag}"
    db, tunnel = setup_database()
    try:
        dates, bars, benchmark_pct = load_market_data(db)
        if not dates:
            raise RuntimeError("2026-07—08 没有交易日数据")
        signals = load_signals(db, dates)

        results = []
        for name, streak in GROUPS:
            result = simulate(name, streak, dates, bars, signals, exit_mode=args.mode)
            results.append(result)
            summary = summarize(result)
            print(f"[backtest] {name}: {summary['final_equity']:,.0f} "
                  f"({summary['total_return_pct']:+.2f}%)", flush=True)

        summaries = [summarize(result) for result in results]
        out_dir.mkdir(parents=True, exist_ok=True)
        svg = equity_svg(results)
        (out_dir / "equity.svg").write_text(svg, encoding="utf-8")
        summary_payload = {
            "start": START.isoformat(),
            "end": END.isoformat(),
            "exit_mode": args.mode,
            "benchmark_pct": round(benchmark_pct, 3),
            "initial_capital": INITIAL_CAPITAL,
            "position_pct": POSITION_PCT,
            "min_buy_amount": MIN_BUY_AMOUNT,
            "max_positions": MAX_POSITIONS,
            "fees": {
                "commission_rate": COMMISSION_RATE,
                "min_commission": MIN_COMMISSION,
                "stamp_rate": STAMP_RATE,
                "slippage": SLIPPAGE,
            },
            "summaries": summaries,
            "trades": {result["name"]: result["trades"] for result in results},
            "curves": {result["name"]: result["curve"] for result in results},
        }
        (out_dir / "summary.json").write_text(
            json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        markdown_text = markdown_report(results, summaries, svg, benchmark_pct)
        (out_dir / "report.md").write_text(markdown_text, encoding="utf-8")

        with (out_dir / "trades.csv").open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(["group", "buy_date", "sell_date", "symbol", "name",
                             "shares", "buy_price", "sell_price", "pnl", "return_pct"])
            for result in results:
                for trade in result["trades"]:
                    writer.writerow([result["name"], trade["buy_date"], trade["sell_date"],
                                     trade["symbol"], trade["name"], trade["shares"],
                                     trade["buy_price"], trade["sell_price"],
                                     trade["pnl"], trade["return_pct"]])

        html_text = html_report(summaries, results, svg, benchmark_pct)
        report_path = out_dir / "report.html"
        report_path.write_text(html_text, encoding="utf-8")
        print(f"[backtest] 报告：{report_path}", flush=True)

        if not args.no_open:
            if EDGE.exists():
                subprocess.Popen([str(EDGE), "--new-window", report_path.as_uri()],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                os.startfile(report_path)  # noqa: S606
    finally:
        db.close()
        if tunnel is not None:
            tunnel.terminate()
            try:
                tunnel.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tunnel.kill()


if __name__ == "__main__":
    main()
