"""只读验证最终池：涨幅、K 线与量比条件均含等号。"""

import json
from datetime import date, timedelta
from pathlib import Path

from test_downtrend_filter import HORIZONS, db_rows
from test_positive_signal_day import stats


ROOT = Path(__file__).resolve().parent
MONTHS = [f"2026-{month:02d}" for month in range(1, 10)]


def run_month(month: str) -> dict:
    first = date.fromisoformat(f"{month}-01")
    next_month = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    calendar_start = first - timedelta(days=45)
    nonnegative_rows = db_rows(
        f"SELECT symbol, trade_date FROM stock_daily WHERE trade_date >= '{first}' "
        f"AND trade_date < '{next_month}' AND pct_chg >= 0", 200000)
    nonnegative_keys = {(row["symbol"], row["trade_date"]) for row in nonnegative_rows}
    sql = f"""
        WITH market_days AS (
          SELECT trade_date, LAG(trade_date) OVER (ORDER BY trade_date) AS prev_date
          FROM (SELECT DISTINCT trade_date FROM stock_daily
                WHERE trade_date >= '{calendar_start}' AND trade_date < '{next_month}') dates
        )
        SELECT d.symbol, d.trade_date, md.prev_date,
               d.pct_chg AS today_pct_chg, p.pct_chg AS prev_pct_chg,
               d.volume AS today_volume, p.volume AS prev_volume,
               d.open AS today_open, d.close AS today_close,
               p.open AS prev_open, p.close AS prev_close
        FROM stock_daily d
        JOIN market_days md ON md.trade_date = d.trade_date
        JOIN stock_daily p ON p.symbol = d.symbol AND p.trade_date = md.prev_date
        WHERE d.trade_date >= '{first}' AND d.trade_date < '{next_month}'
          AND d.pct_chg >= 0 AND p.pct_chg >= 0
          AND d.volume > 0 AND p.volume > 0 AND d.volume >= p.volume * 0.8
          AND d.open > 0 AND p.open > 0
          AND d.close >= d.open AND p.close >= p.open
    """
    eligible = db_rows(sql, 200000)
    by_key = {(row["symbol"], row["trade_date"]): row for row in eligible}
    assert len(by_key) == len(eligible), "数据库同一股票日出现重复行"
    records = json.loads((ROOT / "results" / month / "ma3569-filter" / "明细.json").read_text(encoding="utf-8"))
    ma_pool = [row for row in records if row["status"] == "retained"]
    layer2 = [row for row in ma_pool if (row["symbol"], row["trade_date"]) in nonnegative_keys]
    final = []
    for row in ma_pool:
        info = by_key.get((row["symbol"], row["trade_date"]))
        if info is None:
            continue
        final.append({**row, "prev_market_date": info["prev_date"],
                      "today_pct_chg": float(info["today_pct_chg"]),
                      "prev_pct_chg": float(info["prev_pct_chg"]),
                      "today_volume": float(info["today_volume"]),
                      "prev_volume": float(info["prev_volume"]),
                      "volume_ratio": float(info["today_volume"]) / float(info["prev_volume"]),
                      "today_open": float(info["today_open"]),
                      "today_close": float(info["today_close"]),
                      "prev_open": float(info["prev_open"]),
                      "prev_close": float(info["prev_close"])})
    before_strict = json.loads((ROOT / "results" / month / "final-layer3-bullish" / "汇总.json").read_text(encoding="utf-8"))
    summary = {"layer1_ma": stats(ma_pool), "layer2_nonnegative_today": stats(layer2),
               "layer3_strict_before": before_strict["layer3_final"],
               "layer3_final": stats(final)}
    assert summary["layer3_final"]["stock_days"] <= summary["layer2_nonnegative_today"]["stock_days"]
    assert summary["layer3_final"]["stock_days"] >= summary["layer3_strict_before"]["stock_days"]
    out = ROOT / "results" / month / "final-layer3-inclusive"
    out.mkdir(parents=True, exist_ok=True)
    (out / "明细.json").write_text(json.dumps(final, ensure_ascii=False), encoding="utf-8")
    (out / "汇总.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    days = summary["layer1_ma"]["days"]
    lines = [f"# {month} 最终池验证", "",
             "第 0 层 + 第 1 层（收盘价 ≥ MA5 且 MA3 ≥ MA6 ≥ MA9）+ 第 2 层（信号日涨幅 ≥ 0）+ 第 3 层（前一市场交易日涨幅 ≥ 0、两日收盘价均 ≥ 各自开盘价、信号日成交量 ≥ 前一日成交量的 80%）。允许平盘和开收盘同价；两日成交量须为正，停牌或数据缺失不通过。", "",
             "| 层级 | 股票日 | 日均只数 | 去重股票 |",
             "|---|---:|---:|---:|"]
    for key, label in (("layer1_ma", "第 1 层均线池"), ("layer2_nonnegative_today", "第 2 层当日非跌"),
                       ("layer3_strict_before", "旧版严格大于"), ("layer3_final", "当前含等号最终池")):
        item = summary[key]
        lines.append(f'| {label} | {item["stock_days"]:,} | {item["stock_days"] / days:.1f} | {item["distinct_stocks"]:,} |')
    lines += ["", "| 后续交易日 | 旧版严格大于 | 当前含等号 | 差值（百分点） | 当前池日均为正 |",
              "|---:|---:|---:|---:|---:|"]
    for horizon in HORIZONS:
        key = str(horizon)
        before = summary["layer3_strict_before"]["future"][key]
        after = summary["layer3_final"]["future"][key]
        lines.append(f"| {horizon} | {before['average_return_pct']:+.3f}% | {after['average_return_pct']:+.3f}% | {after['average_return_pct'] - before['average_return_pct']:+.3f} | {after['positive_average_days']}/{after['valid_days']} ({after['positive_average_days'] / after['valid_days']:.1%}) |")
    lines += ["", "## 方法限制", "",
              "- 规则在信号日收盘后才能完整判断；收益却从当日收盘价起算，未模拟次日成交价。",
              "- 未复权价格可能扭曲均线和收益，历史 ST 使用当前名称；未来窗口重叠，未计费用、滑点和涨跌停限制。", ""]
    (out / "报告.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def pooled(items: list[dict], group: str, horizon: int) -> tuple[int, float, int, int]:
    values = [item[group]["future"][str(horizon)] for item in items]
    n = sum(value["n"] for value in values)
    avg = sum(value["n"] * value["average_return_pct"] for value in values) / n
    return n, avg, sum(value["positive_average_days"] for value in values), sum(value["valid_days"] for value in values)


def aggregate(data: dict[str, dict]):
    lines = ["# 2026 年 1—9 月最终股票池：比较条件含等号", "",
             "累计规则：第 0 层沪深主板非 ST、换手率 > 2%、成交额 > 1 亿元；第 1 层收盘价 ≥ MA5 且 MA3 ≥ MA6 ≥ MA9；第 2 层信号日涨幅 ≥ 0；第 3 层前一市场交易日涨幅 ≥ 0、**两天收盘价均 ≥ 各自开盘价**，且信号日成交量 ≥ 前日的 80%。允许平盘与开收盘同价；前一市场交易日缺少该股日线或量价无效则不通过。", ""]
    for label, months in (("1—8 月", MONTHS[:8]), ("1—9 月", MONTHS), ("9 月", MONTHS[-1:])):
        items = [data[month] for month in months]
        days = sum(item["layer1_ma"]["days"] for item in items)
        counts = {group: sum(item[group]["stock_days"] for item in items)
                  for group in ("layer1_ma", "layer2_nonnegative_today", "layer3_strict_before", "layer3_final")}
        lines += [f"## {label}", "",
                  f"{days} 个信号日；第 1 层日均 {counts['layer1_ma'] / days:.1f} 只，第 2 层日均 {counts['layer2_nonnegative_today'] / days:.1f} 只；旧版严格大于日均 {counts['layer3_strict_before'] / days:.1f} 只；**当前最终池 {counts['layer3_final']:,} 股票日，日均 {counts['layer3_final'] / days:.1f} 只**。", "",
                  "| 后续交易日 | 旧版严格大于 | 当前含等号 | 差值（百分点） | 当前池日均为正 |",
                  "|---:|---:|---:|---:|---:|"]
        for horizon in HORIZONS:
            _, before, _, _ = pooled(items, "layer3_strict_before", horizon)
            _, c, good, valid = pooled(items, "layer3_final", horizon)
            lines.append(f"| {horizon} | {before:+.3f}% | {c:+.3f}% | {c - before:+.3f} | {good}/{valid} ({good / valid:.1%}) |")
        lines.append("")
    lines += ["## 逐月数量", "", "| 月份 | 第 2 层日均 | 旧版严格大于日均 | 当前池日均 | 当前池去重股票 |",
              "|---|---:|---:|---:|---:|"]
    for month, item in data.items():
        days = item["layer1_ma"]["days"]
        lines.append(f"| [{month}](../{month}/final-layer3-inclusive/报告.md) | {item['layer2_nonnegative_today']['stock_days'] / days:.1f} | {item['layer3_strict_before']['stock_days'] / days:.1f} | {item['layer3_final']['stock_days'] / days:.1f} | {item['layer3_final']['distinct_stocks']:,} |")
    lines += ["", "## 限制", "",
              "- 以上为历史股票日统计，股票和未来持有窗口重复；逐日均值为正的频率不等于实盘交易胜率。",
              "- 信号日收盘价参与均线和当日涨幅判断，未来收益仍从该收盘价起算，未模拟次日成交。价格未复权，历史 ST 使用当前名称，未计费用与成交限制。", ""]
    output = ROOT / "results" / "2026-01_09" / "最终池-含等号-汇总.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(output)


def main():
    data = {}
    for month in MONTHS:
        data[month] = run_month(month)
        print(month, {key: data[month][key]["stock_days"] for key in data[month]}, flush=True)
    aggregate(data)


if __name__ == "__main__":
    main()
