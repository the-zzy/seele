"""统计当前 MA3/5/6/9 股票池每天平均未来涨幅 > 0 的比例。"""

import json
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parent
MONTHS = [f"2026-{month:02d}" for month in range(1, 10)]
HORIZONS = (1, 3, 5, 7)


def calculate(records: list[dict], horizon: int, retained_only: bool) -> dict:
    grouped = defaultdict(list)
    for row in records:
        if retained_only and row["status"] != "retained":
            continue
        future = row["future"][str(horizon)]
        if future is not None:
            grouped[row["trade_date"]].append(future)
    stock_values = [value for values in grouped.values() for value in values]
    positive_days = sum(sum(values) / len(values) > 0 for values in grouped.values())
    positive_stocks = sum(value > 0 for value in stock_values)
    return {
        "days": len(grouped),
        "positive_days": positive_days,
        "positive_days_pct": positive_days / len(grouped) * 100,
        "stock_days": len(stock_values),
        "positive_stock_days": positive_stocks,
        "positive_stock_days_pct": positive_stocks / len(stock_values) * 100,
    }


def main():
    monthly = {month: json.loads((ROOT / "results" / month / "ma3569-filter" / "明细.json").read_text(encoding="utf-8"))
               for month in MONTHS}
    output = ROOT / "results" / "2026-01_09" / "MA3569-正收益日比例.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# MA3/5/6/9 池：日均涨幅为正的交易日占比", "",
             "按每个**信号日**分组：对当天通过第 0 层与 MA3/5/6/9 的股票，分别计算从该日收盘到之后第 1、3、5、7 个市场交易日收盘的简单涨幅，再取当天股票的等权平均。当天平均涨幅严格 **> 0** 才算一个正收益日。未来收盘价缺失的股票从该持有期均值中剔除。", ""]
    for label, months in (("1—8 月", MONTHS[:8]), ("1—9 月", MONTHS), ("9 月", MONTHS[-1:])):
        records = [row for month in months for row in monthly[month]]
        lines += [f"## {label}", "",
                  "| 后续交易日 | 当前池：日均为正 | 占比 | 第 0 层：日均为正 | 占比 | 当前池：上涨股票日占比 |",
                  "|---:|---:|---:|---:|---:|---:|"]
        for horizon in HORIZONS:
            current = calculate(records, horizon, True)
            base = calculate(records, horizon, False)
            lines.append(f"| {horizon} | {current['positive_days']}/{current['days']} | {current['positive_days_pct']:.1f}% | {base['positive_days']}/{base['days']} | {base['positive_days_pct']:.1f}% | {current['positive_stock_days_pct']:.1f}% |")
        lines.append("")
    lines += ["## 逐月：当前池日均为正的交易日占比", "",
              "| 月份 | 有候选的信号日 | 1 日 | 3 日 | 5 日 | 7 日 |",
              "|---|---:|---:|---:|---:|---:|"]
    for month in MONTHS:
        stats = {h: calculate(monthly[month], h, True) for h in HORIZONS}
        days = len({row["trade_date"] for row in monthly[month] if row["status"] == "retained"})
        lines.append(f"| [{month}](../{month}/ma3569-filter/报告.md) | {days} | " + " | ".join(f"{stats[h]['positive_days']}/{stats[h]['days']} ({stats[h]['positive_days_pct']:.1f}%)" for h in HORIZONS) + " |")
    lines += ["", "## 限制", "",
              "- 这是日均是否为正的频率，不是累计收益或实盘胜率；同一股票可在不同日期多次出现，3、5、7 日未来窗口彼此重叠。",
              "- 信号日收盘价参与当日均线判断；以该收盘价起算收益未模拟次日才能执行的价格。价格未复权，未计交易成本和成交限制。", ""]
    output.write_text("\n".join(lines), encoding="utf-8")
    print(output)
    for label, months in (("1-8", MONTHS[:8]), ("1-9", MONTHS), ("Sep", MONTHS[-1:])):
        records = [row for month in months for row in monthly[month]]
        print(label, {h: calculate(records, h, True) for h in HORIZONS})


if __name__ == "__main__":
    main()
