"""只读验证：第 0 层仅保留收盘价 >= MA5 且 MA3 >= MA6 >= MA9 的股票日。"""

from __future__ import annotations

import argparse
import json
from math import isclose
from pathlib import Path

from test_downtrend_filter import HORIZONS, load_data
from test_ma_filter import summarize


ROOT = Path(__file__).resolve().parent


def classify(closes: list[float | None]) -> tuple[str, dict[str, float | None]]:
    recent = closes[-9:]
    if len(recent) < 9 or any(value is None or value <= 0 for value in recent):
        return "unknown", {"ma3": None, "ma5": None, "ma6": None, "ma9": None}
    ma3 = sum(recent[-3:]) / 3
    ma5 = sum(recent[-5:]) / 5
    ma6 = sum(recent[-6:]) / 6
    ma9 = sum(recent) / 9
    def ge(left: float, right: float) -> bool:
        return left > right or isclose(left, right, rel_tol=0, abs_tol=1e-10)
    status = "retained" if ge(recent[-1], ma5) and ge(ma3, ma6) and ge(ma6, ma9) else "excluded"
    return status, {"ma3": ma3, "ma5": ma5, "ma6": ma6, "ma9": ma9}


def run_month(month: str) -> dict:
    candidates, by_symbol, calendar = load_data(month)
    calendar_index = {day: index for index, day in enumerate(calendar)}
    bars_index = {symbol: {day: index for index, (day, _) in enumerate(bars)}
                  for symbol, bars in by_symbol.items()}
    records = []
    for candidate in candidates:
        symbol, day = candidate["symbol"], candidate["trade_date"]
        bars = by_symbol[symbol]
        end = bars_index[symbol][day] + 1
        status, averages = classify([close for _, close in bars[max(0, end - 9):end]])
        close = float(candidate["close"])
        future = {}
        for horizon in HORIZONS:
            index = calendar_index[day] + horizon
            target = calendar[index] if index < len(calendar) else None
            target_index = bars_index[symbol].get(target) if target else None
            target_close = bars[target_index][1] if target_index is not None else None
            future[str(horizon)] = ((target_close / close - 1) * 100
                                    if target_close is not None and target_close > 0 else None)
        records.append({"symbol": symbol, "trade_date": day, "close": close,
                        **averages, "status": status, "future": future})
    summary = summarize(records)
    assert summary["all"]["stock_days"] == sum(summary[key]["stock_days"] for key in ("excluded", "retained", "unknown"))
    out = ROOT / "results" / month / "ma3569-filter"
    out.mkdir(parents=True, exist_ok=True)
    (out / "明细.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    (out / "汇总.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [f"# {month} MA3/5/6/9 过滤试验", "",
             "第 0 层：沪深主板非 ST，换手率 > 2%，成交额 > 1 亿元。只有信号日收盘价 ≥ MA5，且 MA3 ≥ MA6 ≥ MA9 时才通过；均线由截至信号日的最近 3、5、6、9 个有效未复权收盘价计算。相等允许通过；计算时对浮点舍入差使用 1e-10 的绝对容差。日线不足或异常则暂缓。",
             "", "| 分类 | 股票日 | 去重股票 |", "|---|---:|---:|"]
    for key, label in (("all", "第 0 层全部"), ("excluded", "未满足条件"),
                       ("retained", "通过 MA3/5/6/9"), ("unknown", "无法判断，暂缓")):
        item = summary[key]
        lines.append(f'| {label} | {item["stock_days"]:,} | {item["distinct_stocks"]:,} |')
    lines += ["", "| 之后交易日 | 第 0 层全部 | 通过 MA3/5/6/9 | 差值（百分点） | 通过组有效样本 |",
              "|---:|---:|---:|---:|---:|"]
    for horizon in HORIZONS:
        all_item = summary["all"]["future"][str(horizon)]
        kept = summary["retained"]["future"][str(horizon)]
        delta = kept["average_return_pct"] - all_item["average_return_pct"]
        lines.append(f'| {horizon} | {all_item["average_return_pct"]:+.3f}% | '
                     f'{kept["average_return_pct"]:+.3f}% | {delta:+.3f} | {kept["n"]:,} |')
    lines += ["", "## 方法限制", "",
              "- 信号日收盘价参与 MA3、MA5、MA6、MA9，只能收盘后判断；未来收益按信号日收盘价起算，未模拟次日实际成交价。",
              "- 收盘价未复权；除权除息可能扭曲均线和收益。历史 ST 使用当前名称，存在时点偏差。",
              "- 同一股票会在不同日期多次入样，未来窗口也会重叠；未计手续费、滑点、涨跌停成交可行性。", ""]
    (out / "报告.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("months", nargs="+", help="YYYY-MM，可依次传入多个月份")
    args = parser.parse_args()
    for month in args.months:
        summary = run_month(month)
        print(month, {key: item["stock_days"] for key, item in summary.items()}, flush=True)
        print("delta_pp", {h: round(summary["retained"]["future"][str(h)]["average_return_pct"] - summary["all"]["future"][str(h)]["average_return_pct"], 4) for h in HORIZONS}, flush=True)


if __name__ == "__main__":
    main()
