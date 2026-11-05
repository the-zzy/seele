"""第 0 层候选上验证：仅当收盘价 > MA10 且 MA5 > MA10 时保留。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from test_downtrend_filter import HORIZONS, load_data


ROOT = Path(__file__).resolve().parent


def classify(closes: list[float | None]) -> tuple[str, float | None, float | None]:
    recent = closes[-10:]
    if len(recent) < 10 or any(value is None or value <= 0 for value in recent):
        return "unknown", None, None
    ma5 = sum(recent[-5:]) / 5
    ma10 = sum(recent) / 10
    return ("retained" if recent[-1] > ma10 and ma5 > ma10 else "excluded"), ma5, ma10


def classify_saved(record: dict) -> str:
    close, ma5, ma10 = record["close"], record["ma5"], record["ma10"]
    if ma5 is None or ma10 is None or close is None:
        return "unknown"
    return "retained" if close > ma10 and ma5 > ma10 else "excluded"


def summarize(records: list[dict]) -> dict:
    groups = {
        "all": records,
        "excluded": [row for row in records if row["status"] == "excluded"],
        "retained": [row for row in records if row["status"] == "retained"],
        "unknown": [row for row in records if row["status"] == "unknown"],
    }
    result = {}
    for group, rows in groups.items():
        future = {}
        for horizon in HORIZONS:
            vals = [row["future"][str(horizon)] for row in rows]
            vals = [value for value in vals if value is not None]
            future[str(horizon)] = {
                "n": len(vals),
                "average_return_pct": sum(vals) / len(vals) if vals else None,
            }
        result[group] = {
            "stock_days": len(rows),
            "distinct_stocks": len({row["symbol"] for row in rows}),
            "future": future,
        }
    return result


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
        status, ma5, ma10 = classify([close for _, close in bars[max(0, end - 10):end]])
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
                        "ma5": ma5, "ma10": ma10, "status": status, "future": future})

    return write_outputs(month, records)


def write_outputs(month: str, records: list[dict], write_details: bool = True) -> dict:
    summary = summarize(records)
    assert summary["all"]["stock_days"] == sum(summary[key]["stock_days"] for key in ("excluded", "retained", "unknown"))
    out = ROOT / "results" / month / "ma-filter"
    out.mkdir(parents=True, exist_ok=True)
    if write_details:
        (out / "明细.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    (out / "汇总.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# {month} 均线排除规则试验", "",
             "第 0 层：沪深主板非 ST，换手率 > 2%，成交额 > 1 亿元。只有收盘价 > 当日 MA10 且当日 MA5 > MA10 才通过；任一项等于或低于 MA10 即排除。MA 基于信号日及此前交易日的未复权收盘价。均线不足 10 根时归为无法判断，不进入可交易候选。未叠加下跌通道规则。",
             "", "| 组别 | 股票日 | 去重股票 |", "|---|---:|---:|"]
    for key, label in (("all", "第 0 层全部"), ("excluded", "满足均线排除条件"),
                       ("retained", "通过均线筛选"), ("unknown", "均线无法判断，暂缓")):
        item = summary[key]
        lines.append(f'| {label} | {item["stock_days"]:,} | {item["distinct_stocks"]:,} |')
    lines += ["", "| 之后交易日 | 第 0 层全部 | 被排除组 | 排除后 | 差值（百分点） | 排除后有效样本 |",
              "|---:|---:|---:|---:|---:|---:|"]
    for horizon in HORIZONS:
        all_item = summary["all"]["future"][str(horizon)]
        excluded = summary["excluded"]["future"][str(horizon)]
        retained = summary["retained"]["future"][str(horizon)]
        fmt = lambda value: f"{value:+.3f}%" if value is not None else "无数据"
        delta = retained["average_return_pct"] - all_item["average_return_pct"]
        lines.append(f'| {horizon} | {fmt(all_item["average_return_pct"])} | '
                     f'{fmt(excluded["average_return_pct"])} | '
                     f'{fmt(retained["average_return_pct"])} | {delta:+.3f} | {retained["n"]:,} |')
    lines += ["", "## 限制", "",
              "- 未来收益为信号日收盘到第 1、3、5、7 个市场交易日收盘的简单涨幅，同一股票和持有窗口会重复。",
              "- 未复权价格可能因除权除息扭曲均线和收益；非 ST 用当前名称，存在历史时点偏差。",
              "- 未计手续费、滑点、涨跌停成交限制或实际买卖点，结果不是实盘收益。", ""]
    (out / "报告.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("months", nargs="+", help="YYYY-MM，可传入多个，依次查询")
    parser.add_argument("--saved", action="store_true", help="从已保存的明细重建汇总及报告，不访问数据库")
    args = parser.parse_args()
    for month in args.months:
        if args.saved:
            path = ROOT / "results" / month / "ma-filter" / "明细.json"
            records = json.loads(path.read_text(encoding="utf-8"))
            for record in records:
                record["status"] = classify_saved(record)
            summary = write_outputs(month, records)
        else:
            summary = run_month(month)
        print(month, {key: item["stock_days"] for key, item in summary.items()}, flush=True)
        print("delta_pp", {h: round(summary["retained"]["future"][str(h)]["average_return_pct"] - summary["all"]["future"][str(h)]["average_return_pct"], 4) for h in HORIZONS}, flush=True)


if __name__ == "__main__":
    main()
