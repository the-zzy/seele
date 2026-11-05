"""汇总已保存的 MA3/5/6/9 月度试验，并与旧版 MA5/10 对比。"""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent
MONTHS = [f"2026-{month:02d}" for month in range(1, 10)]
HORIZONS = (1, 3, 5, 7)


def pooled(items, group, horizon):
    values = [item[group]["future"][str(horizon)] for item in items]
    n = sum(value["n"] for value in values)
    return n, sum(value["n"] * value["average_return_pct"] for value in values) / n


def main():
    data = {month: json.loads((ROOT / "results" / month / "ma3569-filter" / "汇总.json").read_text(encoding="utf-8"))
            for month in MONTHS}
    old = {month: json.loads((ROOT / "results" / month / "ma-filter" / "汇总.json").read_text(encoding="utf-8"))
           for month in MONTHS}
    for month in MONTHS:
        assert data[month]["all"]["stock_days"] == old[month]["all"]["stock_days"]
        assert data[month]["all"]["stock_days"] == sum(data[month][key]["stock_days"] for key in ("retained", "excluded", "unknown"))
    output = ROOT / "results" / "2026-01_09" / "MA3569-汇总.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 2026 年 1—9 月 MA3/5/6/9 过滤试验", "",
             "第 0 层固定为沪深主板非 ST、换手率 > 2%、成交额 > 1 亿元。新第 1 层仅保留 **信号日收盘价 ≥ MA5 且 MA3 ≥ MA6 ≥ MA9** 的股票日；相等允许通过，数据不足暂缓。旧版对照为收盘价 > MA10 且 MA5 > MA10。两版均未叠加下跌通道草案。", ""]
    for label, months in (("1—8 月", MONTHS[:8]), ("1—9 月", MONTHS)):
        items = [data[month] for month in months]
        old_items = [old[month] for month in months]
        total = sum(item["all"]["stock_days"] for item in items)
        retained = sum(item["retained"]["stock_days"] for item in items)
        excluded = sum(item["excluded"]["stock_days"] for item in items)
        unknown = sum(item["unknown"]["stock_days"] for item in items)
        lines += [f"## {label}合并", "",
                  f"第 0 层 **{total:,} 个股票日**；MA3/5/6/9 通过 **{retained:,} 个（{retained / total:.1%}）**，排除 **{excluded:,} 个**，数据不足暂缓 **{unknown:,} 个**。同一股票可在不同日期反复入样。", "",
                  "| 后续交易日 | 第 0 层平均涨幅 | 旧版 MA5/10 | 新版 MA3/5/6/9 | 新版 − 旧版（百分点） | 新版有效样本 |",
                  "|---:|---:|---:|---:|---:|---:|"]
        for horizon in HORIZONS:
            _, base_avg = pooled(items, "all", horizon)
            _, old_avg = pooled(old_items, "retained", horizon)
            n, new_avg = pooled(items, "retained", horizon)
            lines.append(f"| {horizon} | {base_avg:+.3f}% | {old_avg:+.3f}% | {new_avg:+.3f}% | {new_avg - old_avg:+.3f} | {n:,} |")
        lines.append("")
    lines += ["## 逐月数量与 7 日表现", "",
              "每日平均只数 = 当月通过股票日 ÷ 该月第 0 层有数据的交易日数；7 日差值为新版 − 旧版平均涨幅。", "",
              "| 月份 | 第 0 层股票日 | 通过股票日 | 日均只数 | 去重股票 | 排除比例 | 7 日差值（百分点） |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for month in MONTHS:
        item = data[month]
        records = json.loads((ROOT / "results" / month / "ma3569-filter" / "明细.json").read_text(encoding="utf-8"))
        days = len({row["trade_date"] for row in records})
        total = item["all"]["stock_days"]
        kept = item["retained"]["stock_days"]
        new7 = item["retained"]["future"]["7"]["average_return_pct"]
        old7 = old[month]["retained"]["future"]["7"]["average_return_pct"]
        lines.append(f"| [{month}](../{month}/ma3569-filter/报告.md) | {total:,} | {kept:,} | {kept / days:.1f} | {item['retained']['distinct_stocks']:,} | {item['excluded']['stock_days'] / total:.1%} | {new7 - old7:+.3f} |")
    wins = {h: sum(data[month]["retained"]["future"][str(h)]["average_return_pct"] > old[month]["retained"]["future"][str(h)]["average_return_pct"] for month in MONTHS) for h in HORIZONS}
    lines += ["", "## 解读限制", "",
              "- 新版比旧版逐月平均涨幅更高的月份数：" + "、".join(f"{h} 日 {wins[h]}/9" for h in HORIZONS) + "。月份方向若分化，合并均值不能说明效果稳定。",
              "- 信号日收盘价参与当日均线，只能收盘后判断；用信号日收盘价作收益起点未模拟次日成交价。",
              "- 收盘价未复权，除权除息可影响均线与收益；历史 ST 用当前名称，存在时点偏差。股票日及持有窗口相互重叠，未计手续费、滑点和涨跌停成交限制。", ""]
    output.write_text("\n".join(lines), encoding="utf-8")
    print(output)
    print("wins", wins)


if __name__ == "__main__":
    main()
