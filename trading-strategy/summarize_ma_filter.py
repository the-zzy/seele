"""汇总已保存的均线过滤月度报告，不访问数据库。"""

import json
from pathlib import Path
from statistics import pstdev


ROOT = Path(__file__).resolve().parent
MONTHS = [f"2026-{month:02d}" for month in range(1, 10)]
HORIZONS = (1, 3, 5, 7)


def pooled(items, group, horizon):
    vals = [item[group]["future"][str(horizon)] for item in items]
    n = sum(value["n"] for value in vals)
    return n, sum(value["n"] * value["average_return_pct"] for value in vals) / n


def risk_stats(records, horizon):
    values = sorted(row["future"][str(horizon)] for row in records
                    if row["future"][str(horizon)] is not None)
    return len(values), pstdev(values), values[int(len(values) * 0.05)], sum(value <= -5 for value in values) / len(values) * 100


def main():
    data = {month: json.loads((ROOT / "results" / month / "ma-filter" / "汇总.json").read_text(encoding="utf-8"))
            for month in MONTHS}
    output = ROOT / "results" / "2026-01_09" / "均线过滤汇总.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 2026 年 1—9 月均线排除规则试验", "",
             "第 0 层为沪深主板非 ST、信号日换手率 > 2%、成交额 > 1 亿元。新增条件：仅当信号日收盘价 > MA10 且 MA5 > MA10 时通过；任一项等于或低于 MA10 即排除。最近 10 根有效收盘价不足时暂缓。**没有叠加下跌通道草案。**", ""]
    for label, months in (("1—8 月", MONTHS[:8]), ("1—9 月", MONTHS)):
        items = [data[month] for month in months]
        total = sum(item["all"]["stock_days"] for item in items)
        removed = sum(item["excluded"]["stock_days"] for item in items)
        unknown = sum(item["unknown"]["stock_days"] for item in items)
        retained = sum(item["retained"]["stock_days"] for item in items)
        assert total == removed + unknown + retained
        lines += [f"## {label}合并", "",
                  f"第 0 层 **{total:,} 个股票日**；未同时满足两项均线条件，排除 **{removed:,} 个（{removed / total:.1%}）**；数据不足暂缓 **{unknown:,} 个**；通过 **{retained:,} 个**。同一股票可多次入样。", "",
                  "| 后续交易日 | 第 0 层平均涨幅 | 通过组平均涨幅 | 差值（百分点） | 通过组有效样本 |",
                  "|---:|---:|---:|---:|---:|"]
        for horizon in HORIZONS:
            _, all_avg = pooled(items, "all", horizon)
            n, after_avg = pooled(items, "retained", horizon)
            lines.append(f"| {horizon} | {all_avg:+.3f}% | {after_avg:+.3f}% | {after_avg - all_avg:+.3f} | {n:,} |")
        lines.append("")
    lines += ["## 逐月差值", "", "差值 = 通过组平均涨幅 − 第 0 层平均涨幅，单位为百分点。", "",
              "| 月份 | 第 0 层股票日 | 均线条件排除 | 排除比例 | 数据不足暂缓 | 1 日 | 3 日 | 5 日 | 7 日 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for month, item in data.items():
        count = item["all"]["stock_days"]
        removed = item["excluded"]["stock_days"]
        diffs = [item["retained"]["future"][str(h)]["average_return_pct"] - item["all"]["future"][str(h)]["average_return_pct"] for h in HORIZONS]
        lines.append(f"| [{month}](../{month}/ma-filter/报告.md) | {count:,} | {removed:,} | {removed / count:.1%} | {item['unknown']['stock_days']:,} | " + " | ".join(f"{value:+.3f}" for value in diffs) + " |")
    records = [row for month in MONTHS for row in json.loads((ROOT / "results" / month / "ma-filter" / "明细.json").read_text(encoding="utf-8"))]
    lines += ["", "## 收益波动与较大亏损（1—9 月）", "",
              "标准差、最差 5% 分位和亏损 ≥ 5% 占比，均按每个有效股票日的未来简单收益计算。最差 5% 分位是收益分布的第 5 百分位。", "",
              "| 后续交易日 | 组别 | 有效股票日 | 收益标准差 | 最差 5% 分位 | 亏损 ≥ 5% 占比 |",
              "|---:|---|---:|---:|---:|---:|"]
    for horizon in (1, 7):
        for group, label in (("all", "第 0 层全部"), ("retained", "通过均线筛选")):
            selected = records if group == "all" else [row for row in records if row["status"] == "retained"]
            n, std, p05, loss = risk_stats(selected, horizon)
            lines.append(f"| {horizon} | {label} | {n:,} | {std:.3f} 个百分点 | {p05:.3f}% | {loss:.2f}% |")
    wins = {h: sum(data[month]["retained"]["future"][str(h)]["average_return_pct"] > data[month]["all"]["future"][str(h)]["average_return_pct"] for month in MONTHS) for h in HORIZONS}
    lines += ["", "## 判断与限制", "",
              "- 1—9 月逐月改善次数：" + "、".join(f"{h} 日 {wins[h]}/9" for h in HORIZONS) + "。效果随月份变化，不能据此断定过滤能提高收益。",
              "- 平均涨幅曲线没有展示个股收益的离散程度；风险分布应同时参考上表的标准差、5% 分位和较大亏损占比。",
              "- 信号日收盘价本身参与 MA5 和 MA10 计算，只能在该日收盘后完整判断；若按收盘价计算收益，未模拟次日才可执行的价格。",
              "- 收盘价未复权；除权除息可能影响均线和收益。历史 ST 状态使用当前名称，有时点偏差。同一股票日和未来收益窗口相互重叠，不是独立试验。",
              "- 未计费用、滑点、涨跌停可成交性及买卖点，结果不是实盘收益。", ""]
    output.write_text("\n".join(lines), encoding="utf-8")
    print(output)
    for horizon in HORIZONS:
        _, all_avg = pooled([data[m] for m in MONTHS[:8]], "all", horizon)
        _, after_avg = pooled([data[m] for m in MONTHS[:8]], "retained", horizon)
        print(f"1-8 {horizon}d delta={after_avg-all_avg:+.4f}pp")
    print("wins", wins)


if __name__ == "__main__":
    main()
