"""用项目 dbsh 只读查询第 0 层或未加换手成交过滤的对照范围。"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from html import escape
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
DBSH = ROOT / "db-ops" / "dbsh.py"
PROJECT_PYTHON = ROOT / "seele-backend" / ".venv" / "Scripts" / "python.exe"
HORIZONS = (1, 3, 5, 7)
COLORS = {1: "#2563eb", 3: "#059669", 5: "#d97706", 7: "#dc2626"}


def query_month(month: str, reference: bool) -> list[dict]:
    start = date.fromisoformat(f"{month}-01")
    if start.strftime("%Y-%m") != month:
        raise ValueError("月份格式应为 YYYY-MM")
    next_month = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    calendar_end = next_month + timedelta(days=45)
    layer_filter = "" if reference else "AND d.turnover > 2 AND d.amount > 100000000"
    # 日历以整个市场的交易日期为准。个股停牌或缺价时，该个股对应期限不计入均值。
    sql = f"""
WITH dates AS (
    SELECT DISTINCT trade_date
    FROM stock_daily
    WHERE trade_date >= '{start}' AND trade_date < '{calendar_end}'
), calendar AS (
    SELECT trade_date,
           LEAD(trade_date, 1) OVER (ORDER BY trade_date) AS day_1,
           LEAD(trade_date, 3) OVER (ORDER BY trade_date) AS day_3,
           LEAD(trade_date, 5) OVER (ORDER BY trade_date) AS day_5,
           LEAD(trade_date, 7) OVER (ORDER BY trade_date) AS day_7
    FROM dates
), base AS (
    SELECT d.symbol, d.trade_date, d.close,
           c.day_1, c.day_3, c.day_5, c.day_7
    FROM stock_daily d
    JOIN stock_basic b ON b.symbol = d.symbol
    JOIN calendar c ON c.trade_date = d.trade_date
    WHERE d.trade_date >= '{start}' AND d.trade_date < '{next_month}'
      AND b.market = '主板'
      AND b.symbol REGEXP '^(00|60)[0-9]{{4}}$'
      AND b.name IS NOT NULL AND b.name <> ''
      AND UPPER(b.name) NOT LIKE '%ST%'
      AND b.name NOT LIKE '%ＳＴ%'
      AND d.close > 0
      {layer_filter}
)
SELECT b.trade_date,
       COUNT(*) AS base_count,
       SUM(CASE WHEN f1.close > 0 THEN 1 ELSE 0 END) AS n_1,
       AVG(CASE WHEN f1.close > 0 THEN (f1.close / b.close - 1) * 100 END) AS avg_1,
       SUM(CASE WHEN f3.close > 0 THEN 1 ELSE 0 END) AS n_3,
       AVG(CASE WHEN f3.close > 0 THEN (f3.close / b.close - 1) * 100 END) AS avg_3,
       SUM(CASE WHEN f5.close > 0 THEN 1 ELSE 0 END) AS n_5,
       AVG(CASE WHEN f5.close > 0 THEN (f5.close / b.close - 1) * 100 END) AS avg_5,
       SUM(CASE WHEN f7.close > 0 THEN 1 ELSE 0 END) AS n_7,
       AVG(CASE WHEN f7.close > 0 THEN (f7.close / b.close - 1) * 100 END) AS avg_7
FROM base b
LEFT JOIN stock_daily f1 ON f1.symbol = b.symbol AND f1.trade_date = b.day_1
LEFT JOIN stock_daily f3 ON f3.symbol = b.symbol AND f3.trade_date = b.day_3
LEFT JOIN stock_daily f5 ON f5.symbol = b.symbol AND f5.trade_date = b.day_5
LEFT JOIN stock_daily f7 ON f7.symbol = b.symbol AND f7.trade_date = b.day_7
GROUP BY b.trade_date
ORDER BY b.trade_date
"""
    result = subprocess.run(
        [str(PROJECT_PYTHON), str(DBSH), "-e", sql, "--json", "--max-rows", "100"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"{month} 没有可用的日线数据")
    return rows


def summarize(rows: list[dict]) -> list[dict]:
    result = []
    for horizon in HORIZONS:
        n_key, avg_key = f"n_{horizon}", f"avg_{horizon}"
        n = sum(int(row[n_key] or 0) for row in rows)
        weighted = sum(float(row[avg_key]) * int(row[n_key])
                       for row in rows if row[avg_key] is not None)
        result.append({"trading_days": horizon, "samples": n,
                       "average_return_pct": weighted / n if n else None})
    return result


def line_chart(rows: list[dict], summary: list[dict], monthly: bool, month: str, reference: bool) -> str:
    width, height = 1080, 560
    left, right, top, bottom = 82, 28, 70, 75
    plot_w, plot_h = width - left - right, height - top - bottom
    label = "对照范围" if reference else "第 0 层"
    if monthly:
        series = [("月度均值", "#1d4ed8", [(item["trading_days"], item["average_return_pct"])
                                    for item in summary])]
        xs = list(HORIZONS)
        title, x_title = f"{month} {label}：平均未来涨幅", "之后第 N 个市场交易日"
    else:
        xs = list(range(len(rows)))
        series = [(f"{h} 日", COLORS[h], [(i, float(row[f"avg_{h}"]))
                   for i, row in enumerate(rows) if row[f"avg_{h}"] is not None])
                  for h in HORIZONS]
        title, x_title = f"{month} {label}各信号日：平均未来涨幅", "信号日（收盘到收盘）"
    values = [y for _, _, points in series for _, y in points if y is not None] + [0]
    low, high = min(values), max(values)
    pad = max((high - low) * 0.12, 0.15)
    low, high = low - pad, high + pad
    x_min, x_max = min(xs), max(xs)

    def x_pos(x: float) -> float:
        return left + plot_w * (x - x_min) / max(x_max - x_min, 1)

    def y_pos(y: float) -> float:
        return top + plot_h * (high - y) / (high - low)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="#fff"/>',
             f'<text x="{left}" y="34" font-family="Arial,sans-serif" font-size="23" font-weight="700" fill="#172033">{title}</text>',
             '<text x="82" y="55" font-family="Arial,sans-serif" font-size="13" fill="#667085">等权算术平均；现有名称筛选；未复权；不含交易费用</text>']
    for i in range(6):
        val = low + (high - low) * i / 5
        y = y_pos(val)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" font-size="12" fill="#667085">{val:.1f}%</text>')
    for x in xs:
        if not monthly and x % 2 and x != xs[-1]:
            continue
        label = str(x) if monthly else str(rows[x]["trade_date"])[5:]
        parts.append(f'<text x="{x_pos(x):.1f}" y="{height-bottom+23}" text-anchor="middle" font-size="11" fill="#667085">{escape(label)}</text>')
    if low < 0 < high:
        y = y_pos(0)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" stroke="#64748b" stroke-width="1.6"/>')
    for label, color, points in series:
        valid = [(x, y) for x, y in points if y is not None]
        if not valid:
            continue
        polyline = " ".join(f"{x_pos(x):.1f},{y_pos(y):.1f}" for x, y in valid)
        parts.append(f'<polyline points="{polyline}" fill="none" stroke="{color}" stroke-width="2.5" stroke-linejoin="round"/>')
        for x, y in valid:
            parts.append(f'<circle cx="{x_pos(x):.1f}" cy="{y_pos(y):.1f}" r="3.3" fill="{color}"/>')
        if monthly:
            for x, y in valid:
                parts.append(f'<text x="{x_pos(x):.1f}" y="{y_pos(y)-12:.1f}" text-anchor="middle" font-size="14" font-weight="600" fill="{color}">{y:+.2f}%</text>')
    if not monthly:
        for i, (label, color, _) in enumerate(series):
            lx = width - 350 + i * 82
            parts.append(f'<line x1="{lx}" y1="42" x2="{lx+23}" y2="42" stroke="{color}" stroke-width="3"/>')
            parts.append(f'<text x="{lx+28}" y="46" font-size="13" fill="#475467">{label}</text>')
    parts.append(f'<text x="{left+plot_w/2:.1f}" y="{height-15}" text-anchor="middle" font-size="13" fill="#475467">{x_title}</text>')
    parts.append('</svg>')
    return "\n".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("month", help="信号月份，格式 YYYY-MM")
    parser.add_argument("--reference", action="store_true",
                        help="查询仅主板非 ST 的对照范围；默认查询完整第 0 层")
    args = parser.parse_args()
    rows = query_month(args.month, args.reference)
    summary = summarize(rows)
    out = Path(__file__).resolve().parent / "results" / args.month / (
        "reference" if args.reference else "layer0")
    out.mkdir(parents=True, exist_ok=True)
    label = "对照范围" if args.reference else "第 0 层"
    (out / "数据.json").write_text(json.dumps({"month": args.month, "scope": label, "daily": rows,
                                             "summary": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "平均涨幅曲线.svg").write_text(line_chart(rows, summary, True, args.month, args.reference), encoding="utf-8")
    (out / "逐日曲线.svg").write_text(line_chart(rows, summary, False, args.month, args.reference), encoding="utf-8")
    sample_rule = ("；另要求同日 `turnover > 2`（%）且 `amount > 100000000`（元）"
                   if not args.reference else "")
    lines = [f"# {args.month} {label}未来涨幅统计", "",
             f"样本：每个 {args.month} 市场交易日收盘时，数据库中 `stock_basic.market='主板'`、代码为 `00/60` 开头、当前名称非 ST 且有有效收盘价的股票{sample_rule}。",
             "收益：同一股票在信号日收盘价到第 N 个**市场交易日**收盘价的简单收益率；当期缺价则不计入该期限。每日股票等权，月度值按全部有效股票日等权汇总。",
             "", "| 之后交易日 | 月度平均涨幅 | 有效股票日样本 |", "|---:|---:|---:|"]
    for item in summary:
        avg = item["average_return_pct"]
        lines.append(f'| {item["trading_days"]} | {avg:+.3f}% | {item["samples"]:,} |' if avg is not None
                     else f'| {item["trading_days"]} | 无数据 | 0 |')
    if not args.reference:
        baseline_path = out.parent / "reference" / "数据.json"
        if baseline_path.exists():
            baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
            baseline_summary = {item["trading_days"]: item for item in baseline["summary"]}
            baseline_n = sum(int(row["base_count"]) for row in baseline["daily"])
            filtered_n = sum(int(row["base_count"]) for row in rows)
            lines += ["", "## 与对照范围对比", "",
                      f"第 0 层保留 {filtered_n:,} / {baseline_n:,} 个股票日（{filtered_n / baseline_n:.1%}）。",
                      "", "| 之后交易日 | 对照范围 | 第 0 层 | 差值（百分点） |",
                      "|---:|---:|---:|---:|"]
            for item in summary:
                horizon = item["trading_days"]
                old = baseline_summary[horizon]["average_return_pct"]
                new = item["average_return_pct"]
                if old is not None and new is not None:
                    lines.append(f"| {horizon} | {old:+.3f}% | {new:+.3f}% | {new-old:+.3f} |")
            lines += ["", "这是同一月份的描述性对比，不能据此判定筛选在其他月份或真实交易中有效。"]
    lines += ["", f"信号日：{rows[0]['trade_date']} 至 {rows[-1]['trade_date']}，共 {len(rows)} 个交易日。",
              f"每日基础样本数：{min(int(r['base_count']) for r in rows):,} 至 {max(int(r['base_count']) for r in rows):,}。",
              "", "![平均涨幅曲线](平均涨幅曲线.svg)", "", "![逐日曲线](逐日曲线.svg)", "",
              "## 限制", "",
              "- `stock_basic` 保存当前名称和板块，缺少逐日历史 ST 状态。此处用当前名称回看 9 月，存在时点偏差和幸存者偏差。",
              "- `stock_daily.close` 未复权；除权除息会影响收盘价之比。",
              f"- 这是{label}股票的描述统计，没有买点、卖点、成交限制、费用或持仓规则，不能当作可执行策略收益。",
              "- 不同期限可用样本数可能不同；缺失第 N 个市场交易日价格的股票不计入该期限。", ""]
    (out / "报告.md").write_text("\n".join(lines), encoding="utf-8")
    print(out)
    for item in summary:
        print(f'{item["trading_days"]}d: {item["average_return_pct"]:+.4f}% (n={item["samples"]})')
    return 0


if __name__ == "__main__":
    sys.exit(main())
