"""只读验证：第 0 层中排除已确认的下降峰谷结构。"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
from html import escape
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / "seele-backend" / ".venv" / "Scripts" / "python.exe"
DBSH = ROOT / "db-ops" / "dbsh.py"
sys.path.insert(0, str(ROOT / "seele-backend"))
from app.services.volatility_swings import (  # noqa: E402
    find_confirmed_swings, has_declining_peaks_and_valleys,
)

HORIZONS = (1, 3, 5, 7)
STATUSES = ("retained", "declining", "breakout", "unknown")


def db_rows(sql: str, max_rows: int) -> list[dict]:
    result = subprocess.run(
        [str(PYTHON), str(DBSH), "-e", sql, "--json", "--max-rows", str(max_rows)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or len(rows) >= max_rows:
        raise RuntimeError("dbsh 查询可能被截断，请提高 --max-rows 或缩小查询范围")
    return rows


def load_data(month: str) -> tuple[list[dict], dict[str, list[tuple[str, float | None]]], list[str]]:
    first = date.fromisoformat(f"{month}-01")
    if first.strftime("%Y-%m") != month:
        raise ValueError("月份格式应为 YYYY-MM")
    next_month = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    history_start = first - timedelta(days=170)
    future_end = next_month + timedelta(days=45)
    eligibility = f"""
        SELECT d.symbol, d.trade_date, d.close
        FROM stock_daily d JOIN stock_basic b ON b.symbol = d.symbol
        WHERE d.trade_date >= '{first}' AND d.trade_date < '{next_month}'
          AND b.market = '主板' AND b.symbol REGEXP '^(00|60)[0-9]{{4}}$'
          AND b.name IS NOT NULL AND b.name <> ''
          AND UPPER(b.name) NOT LIKE '%ST%' AND b.name NOT LIKE '%ＳＴ%'
          AND d.close > 0 AND d.turnover > 2 AND d.amount > 100000000
    """
    candidates = db_rows(eligibility + " ORDER BY d.trade_date, d.symbol", 100000)
    if not candidates:
        raise RuntimeError(f"{month} 没有第 0 层候选")
    bars_sql = f"""
        SELECT d.symbol, d.trade_date, d.close FROM stock_daily d
        JOIN (SELECT DISTINCT symbol FROM ({eligibility}) eligible_days) e
          ON e.symbol = d.symbol
        WHERE d.trade_date >= '{history_start}' AND d.trade_date < '{future_end}'
        ORDER BY d.symbol, d.trade_date
    """
    bars_rows = db_rows(bars_sql, 1000000)
    by_symbol: dict[str, list[tuple[str, float | None]]] = defaultdict(list)
    for row in bars_rows:
        close = float(row["close"]) if row["close"] is not None else None
        by_symbol[row["symbol"]].append((row["trade_date"], close))
    dates = [row["trade_date"] for row in db_rows(
        f"SELECT DISTINCT trade_date FROM stock_daily WHERE trade_date >= '{first}' "
        f"AND trade_date < '{future_end}' ORDER BY trade_date", 1000)]
    if len(dates) < 8:
        raise RuntimeError("后续市场交易日不足，无法计算 7 日收益")
    return candidates, by_symbol, dates


def classify(bars: list[tuple[str, float | None]]) -> tuple[str, int]:
    if len(bars) < 80 or any(close is None or close <= 0 for _, close in bars):
        return "unknown", 0
    points = find_confirmed_swings(bars)
    if len(points) < 4:
        return "unknown", len(points)
    if not has_declining_peaks_and_valleys(points):
        return "retained", len(points)
    recent_peak = next(point["price"] for point in reversed(points)
                       if point["type"] == "peak")
    if bars[-1][1] > recent_peak:
        return "breakout", len(points)
    return "declining", len(points)


def summarize(records: list[dict]) -> dict[str, dict]:
    result = {}
    groups = {status: [record for record in records if record["status"] == status]
              for status in STATUSES}
    groups["all"] = records
    groups["after_exclusion"] = [record for record in records if record["status"] != "declining"]
    for status, group in groups.items():
        item = {"stock_days": len(group), "distinct_stocks": len({r["symbol"] for r in group}),
                "future": {}}
        for h in HORIZONS:
            vals = [r["future"][str(h)] for r in group if r["future"][str(h)] is not None]
            item["future"][str(h)] = {"n": len(vals),
                                      "average_return_pct": sum(vals) / len(vals) if vals else None}
        result[status] = item
    return result


def svg_curve(summary: dict[str, dict], month: str) -> str:
    width, height = 920, 500
    left, right, top, bottom = 78, 32, 66, 70
    series = [("第 0 层全部", "#64748b", "all"),
              ("排除后", "#2563eb", "after_exclusion"),
              ("下跌通道", "#dc2626", "declining")]
    values = [summary[key]["future"][str(h)]["average_return_pct"]
              for _, _, key in series for h in HORIZONS]
    values = [v for v in values if v is not None] + [0]
    low, high = min(values), max(values)
    pad = max((high - low) * 0.15, 0.2)
    low, high = low - pad, high + pad

    def x(h: int) -> float:
        return left + (width - left - right) * (h - 1) / 6

    def y(value: float) -> float:
        return top + (height - top - bottom) * (high - value) / (high - low)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="#fff"/>',
             f'<text x="{left}" y="34" font-family="Arial,sans-serif" font-size="22" font-weight="700" fill="#172033">{escape(month)} 下跌通道排除试验</text>',
             '<text x="78" y="54" font-size="12" fill="#667085">信号日收盘到未来第 N 个市场交易日收盘；等权平均；未复权</text>']
    for i in range(5):
        val = low + (high - low) * i / 4
        py = y(val)
        parts += [f'<line x1="{left}" y1="{py:.1f}" x2="{width-right}" y2="{py:.1f}" stroke="#e5e7eb"/>',
                  f'<text x="{left-10}" y="{py+4:.1f}" text-anchor="end" font-size="12" fill="#667085">{val:.1f}%</text>']
    if low < 0 < high:
        parts.append(f'<line x1="{left}" y1="{y(0):.1f}" x2="{width-right}" y2="{y(0):.1f}" stroke="#475467"/>')
    for h in HORIZONS:
        parts.append(f'<text x="{x(h):.1f}" y="{height-bottom+25}" text-anchor="middle" font-size="13" fill="#475467">{h} 日</text>')
    for i, (label, color, key) in enumerate(series):
        points = [(h, summary[key]["future"][str(h)]["average_return_pct"])
                  for h in HORIZONS]
        points = [(h, value) for h, value in points if value is not None]
        if points:
            coords = " ".join(f"{x(h):.1f},{y(value):.1f}" for h, value in points)
            parts.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="3"/>')
            parts.extend(f'<circle cx="{x(h):.1f}" cy="{y(value):.1f}" r="4" fill="{color}"/>'
                         for h, value in points)
        lx = width - 370 + i * 115
        parts += [f'<line x1="{lx}" y1="31" x2="{lx+18}" y2="31" stroke="{color}" stroke-width="3"/>',
                  f'<text x="{lx+23}" y="35" font-size="12" fill="#475467">{escape(label)}</text>']
    parts.append('</svg>')
    return "\n".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("month", help="信号月份 YYYY-MM")
    args = parser.parse_args()
    candidates, by_symbol, calendar = load_data(args.month)
    calendar_index = {day: index for index, day in enumerate(calendar)}
    bars_index = {symbol: {day: index for index, (day, _) in enumerate(bars)}
                  for symbol, bars in by_symbol.items()}
    records = []
    for candidate in candidates:
        symbol, day = candidate["symbol"], candidate["trade_date"]
        series = by_symbol[symbol]
        end = bars_index[symbol][day] + 1
        status, pivot_count = classify(series[max(0, end - 80):end])
        close = float(candidate["close"])
        future = {}
        for horizon in HORIZONS:
            index = calendar_index[day] + horizon
            target = calendar[index] if index < len(calendar) else None
            target_index = bars_index[symbol].get(target) if target else None
            target_close = series[target_index][1] if target_index is not None else None
            future[str(horizon)] = ((target_close / close - 1) * 100
                                    if target_close is not None and target_close > 0 else None)
        records.append({"symbol": symbol, "trade_date": day, "status": status,
                        "pivot_count": pivot_count, "future": future})
    summary = summarize(records)
    out = ROOT / "trading-strategy" / "results" / args.month / "downtrend-trial"
    out.mkdir(parents=True, exist_ok=True)
    (out / "明细.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    (out / "汇总.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "对比曲线.svg").write_text(svg_curve(summary, args.month), encoding="utf-8")
    lines = [f"# {args.month} 下跌通道排除试验", "",
             "第 0 层仍为沪深主板非 ST、换手率 > 2%、成交额 > 1 亿元。本报告仅试验额外排除已确认的下降峰谷结构，未将其启用为正式规则。",
             "", "| 分类 | 股票日 | 去重股票 |", "|---|---:|---:|"]
    for key, label in [("all", "第 0 层全部"), ("declining", "下跌通道"),
                       ("breakout", "可能突破"), ("retained", "其他"),
                       ("unknown", "无法判断"), ("after_exclusion", "只排除下跌通道后")]:
        item = summary[key]
        lines.append(f'| {label} | {item["stock_days"]:,} | {item["distinct_stocks"]:,} |')
    lines += ["", "| 之后交易日 | 第 0 层全部 | 下跌通道 | 排除后 | 排除后有效样本 |",
              "|---:|---:|---:|---:|---:|"]
    for h in HORIZONS:
        cells = [summary[key]["future"][str(h)] for key in ("all", "declining", "after_exclusion")]
        def fmt(value: float | None) -> str:
            return f"{value:+.3f}%" if value is not None else "无数据"
        lines.append(f'| {h} | {fmt(cells[0]["average_return_pct"])} | '
                     f'{fmt(cells[1]["average_return_pct"])} | '
                     f'{fmt(cells[2]["average_return_pct"])} | {cells[2]["n"]:,} |')
    lines += ["", "![对比曲线](对比曲线.svg)", "", "## 方法与限制", "",
              "- 每个股票日只取截至信号日的最近 80 根日 K，调用现有 `find_confirmed_swings` 与 `has_declining_peaks_and_valleys`；最后 4 个确认峰谷中两峰、两谷均下降且当日收盘未高于最新峰时，标为下跌通道。",
              "- 少于 80 根有效日 K 或不足 4 个确认峰谷归入‘无法判断’；‘只排除下跌通道后’保留可能突破、其他和无法判断三组。",
              "- 收盘价未复权，除权除息可能误判峰谷及后续收益；历史 ST 状态仍使用当前名称，存在时点偏差。",
              "- 这是同一月份的描述统计，未计买入时机、可成交性、费用或卖出规则，不能代表实盘收益；应在其他月份重复检验。", ""]
    (out / "报告.md").write_text("\n".join(lines), encoding="utf-8")
    print(out)
    print({status: item["stock_days"] for status, item in summary.items()})
    for h in HORIZONS:
        print(h, {status: summary[status]["future"][str(h)]
                  for status in ("all", "declining", "after_exclusion")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
