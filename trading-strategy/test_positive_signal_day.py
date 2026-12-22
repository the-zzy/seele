"""试验：当前 MA3/5/6/9 池再只保留信号日 pct_chg > 0 的股票。"""

import json
from collections import defaultdict
from datetime import date
from pathlib import Path

from test_downtrend_filter import HORIZONS, db_rows


ROOT = Path(__file__).resolve().parent
MONTHS = [f"2026-{month:02d}" for month in range(1, 10)]


def stats(records: list[dict]) -> dict:
    result = {"stock_days": len(records), "distinct_stocks": len({r["symbol"] for r in records}),
              "days": len({r["trade_date"] for r in records}), "future": {}}
    for horizon in HORIZONS:
        by_day = defaultdict(list)
        for row in records:
            value = row["future"][str(horizon)]
            if value is not None:
                by_day[row["trade_date"]].append(value)
        vals = [value for day_values in by_day.values() for value in day_values]
        positive_days = sum(sum(day_values) / len(day_values) > 0 for day_values in by_day.values())
        result["future"][str(horizon)] = {
            "n": len(vals), "average_return_pct": sum(vals) / len(vals),
            "positive_stock_days": sum(value > 0 for value in vals),
            "positive_average_days": positive_days, "valid_days": len(by_day),
        }
    return result


def month_data(month: str) -> dict:
    first = date.fromisoformat(f"{month}-01")
    next_month = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    records = json.loads((ROOT / "results" / month / "ma3569-filter" / "明细.json").read_text(encoding="utf-8"))
    current = [row for row in records if row["status"] == "retained"]
    positive_rows = db_rows(
        f"SELECT symbol, trade_date FROM stock_daily WHERE trade_date >= '{first}' "
        f"AND trade_date < '{next_month}' AND pct_chg > 0", 200000)
    positive_keys = {(row["symbol"], row["trade_date"]) for row in positive_rows}
    passed = [row for row in current if (row["symbol"], row["trade_date"]) in positive_keys]
    summary = {"current": stats(current), "positive_signal": stats(passed)}
    assert summary["positive_signal"]["stock_days"] <= summary["current"]["stock_days"]
    out = ROOT / "results" / month / "positive-signal-trial"
    out.mkdir(parents=True, exist_ok=True)
    (out / "汇总.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {month} 信号日涨幅 > 0 试验", "",
             "当前池固定为第 0 层 + 收盘价 ≥ MA5 且 MA3 ≥ MA6 ≥ MA9。试验只保留同一信号日数据库 `stock_daily.pct_chg > 0` 的股票；等于 0、负数和缺失都不通过。**这是额外条件试验，尚未加入正式第 1 层。**", "",
             f"当前池 {len(current):,} 个股票日，信号日上涨后剩 {len(passed):,} 个（{len(passed) / len(current):.1%}）；当月 {summary['current']['days']} 个信号日，日均从 {len(current) / summary['current']['days']:.1f} 降至 {len(passed) / summary['current']['days']:.1f} 只。", "",
             "| 后续交易日 | 当前池平均涨幅 | 信号日上涨组平均涨幅 | 差值（百分点） | 上涨组日均为正比例 |",
             "|---:|---:|---:|---:|---:|"]
    for horizon in HORIZONS:
        a = summary["current"]["future"][str(horizon)]
        b = summary["positive_signal"]["future"][str(horizon)]
        lines.append(f"| {horizon} | {a['average_return_pct']:+.3f}% | {b['average_return_pct']:+.3f}% | {b['average_return_pct'] - a['average_return_pct']:+.3f} | {b['positive_average_days']}/{b['valid_days']} ({b['positive_average_days'] / b['valid_days']:.1%}) |")
    lines += ["", "信号日收盘价参与均线判断，后续收益仍从该收盘价起算，未模拟次日成交；价格未复权，也未计交易成本。", ""]
    (out / "报告.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def pooled(items: list[dict], group: str, horizon: int) -> tuple[int, float, int, int]:
    values = [item[group]["future"][str(horizon)] for item in items]
    n = sum(value["n"] for value in values)
    avg = sum(value["n"] * value["average_return_pct"] for value in values) / n
    return n, avg, sum(value["positive_average_days"] for value in values), sum(value["valid_days"] for value in values)


def main():
    data = {month: month_data(month) for month in MONTHS}
    for month, item in data.items():
        print(month, item["current"]["stock_days"], item["positive_signal"]["stock_days"], flush=True)
    lines = ["# 信号日涨幅 > 0：候选过滤试验", "",
             "在现行第 0 层和 MA3/5/6/9 池上，额外要求**信号日当天 `stock_daily.pct_chg > 0`**。这是当日收盘后可观察的条件；未来 1、3、5、7 日涨幅只用于评估。该条件尚未纳入正式规则。", ""]
    for label, months in (("1—8 月", MONTHS[:8]), ("1—9 月", MONTHS), ("9 月", MONTHS[-1:])):
        items = [data[month] for month in months]
        current = sum(item["current"]["stock_days"] for item in items)
        passed = sum(item["positive_signal"]["stock_days"] for item in items)
        days = sum(item["current"]["days"] for item in items)
        lines += [f"## {label}", "",
                  f"当前池 {current:,} 个股票日；信号日上涨组 {passed:,} 个（{passed / current:.1%}）；日均从 {current / days:.1f} 只降至 **{passed / days:.1f} 只**。", "",
                  "| 后续交易日 | 当前池平均涨幅 | 上涨组平均涨幅 | 差值（百分点） | 上涨组日均为正 |",
                  "|---:|---:|---:|---:|---:|"]
        for horizon in HORIZONS:
            _, a, _, _ = pooled(items, "current", horizon)
            _, b, good, valid = pooled(items, "positive_signal", horizon)
            lines.append(f"| {horizon} | {a:+.3f}% | {b:+.3f}% | {b - a:+.3f} | {good}/{valid} ({good / valid:.1%}) |")
        lines.append("")
    lines += ["## 逐月数量", "", "| 月份 | 当前池股票日 | 上涨组股票日 | 信号日数 | 上涨组日均只数 |",
              "|---|---:|---:|---:|---:|"]
    for month, item in data.items():
        a, b = item["current"], item["positive_signal"]
        lines.append(f"| [{month}](../{month}/positive-signal-trial/报告.md) | {a['stock_days']:,} | {b['stock_days']:,} | {a['days']} | {b['stock_days'] / a['days']:.1f} |")
    lines += ["", "## 限制", "",
              "- 这是固定额外过滤条件的历史描述统计；同一股票和未来窗口多次重叠，日均为正比例不是实盘胜率。",
              "- 当日收盘价参与均线与当日涨幅判断，以当日收盘价起算未来收益未模拟次日实际成交。价格未复权，历史 ST 使用当前名称，未计费用与成交限制。", ""]
    output = ROOT / "results" / "2026-01_09" / "信号日涨幅为正-试验.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
