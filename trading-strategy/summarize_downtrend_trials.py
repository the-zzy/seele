"""汇总已保存的逐月下跌通道试验，不访问数据库。"""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent
MONTHS = [f"2026-{month:02d}" for month in range(1, 9)]
HORIZONS = (1, 3, 5, 7)


def pooled(monthly, group, horizon):
    values = [item[group]["future"][str(horizon)] for item in monthly]
    n = sum(value["n"] for value in values)
    return n, sum(value["n"] * value["average_return_pct"] for value in values) / n


def main():
    monthly = []
    for month in MONTHS:
        path = ROOT / "results" / month / "downtrend-trial" / "汇总.json"
        item = json.loads(path.read_text(encoding="utf-8"))
        assert item["all"]["stock_days"] == item["declining"]["stock_days"] + item["after_exclusion"]["stock_days"]
        for horizon in HORIZONS:
            key = str(horizon)
            assert item["all"]["future"][key]["n"] == item["declining"]["future"][key]["n"] + item["after_exclusion"]["future"][key]["n"]
        monthly.append(item)

    total = sum(item["all"]["stock_days"] for item in monthly)
    removed = sum(item["declining"]["stock_days"] for item in monthly)
    lines = [
        "# 2026 年 1—8 月下跌通道过滤试验",
        "",
        "第 0 层固定为沪深主板非 ST，信号日换手率 > 2%、成交额 > 1 亿元。每个股票日只用当日及以前数据判定下跌通道；收益是信号日收盘至之后第 1、3、5、7 个市场交易日收盘的简单涨幅。",
        "",
        f"合计 **{total:,} 个股票日**；判为下跌通道并拟剔除 **{removed:,} 个（{removed / total:.1%}）**，剩余 **{total - removed:,} 个**。同一股票可在不同日期反复入样，数字不是独立股票数。",
        "",
        "## 合并结果（按有未来收盘价的股票日加权）",
        "",
        "| 持有交易日 | 全部第 0 层 | 剔除后 | 差值（百分点） | 全部样本数 | 剔除后样本数 |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for horizon in HORIZONS:
        n_all, all_avg = pooled(monthly, "all", horizon)
        n_after, after_avg = pooled(monthly, "after_exclusion", horizon)
        lines.append(f"| {horizon} | {all_avg:+.3f}% | {after_avg:+.3f}% | {after_avg - all_avg:+.3f} | {n_all:,} | {n_after:,} |")

    lines += [
        "",
        "## 逐月对比",
        "",
        "下表差值 = 剔除后平均涨幅 − 全部第 0 层平均涨幅；正数表示过滤改善该月均值。",
        "",
        "| 月份 | 第 0 层股票日 | 判为下跌通道 | 比例 | 1 日差值 | 3 日差值 | 5 日差值 | 7 日差值 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for month, item in zip(MONTHS, monthly):
        count = item["all"]["stock_days"]
        removed_count = item["declining"]["stock_days"]
        diffs = [item["after_exclusion"]["future"][str(h)]["average_return_pct"] - item["all"]["future"][str(h)]["average_return_pct"] for h in HORIZONS]
        lines.append(f"| [{month}](../{month}/downtrend-trial/报告.md) | {count:,} | {removed_count:,} | {removed_count / count:.1%} | " + " | ".join(f"{diff:+.3f}" for diff in diffs) + " |")

    wins = {h: sum(item["after_exclusion"]["future"][str(h)]["average_return_pct"] > item["all"]["future"][str(h)]["average_return_pct"] for item in monthly) for h in HORIZONS}
    lines += [
        "",
        "## 判断与限制",
        "",
        "- 逐月均值改善次数：" + "、".join(f"{h} 日 {wins[h]}/8" for h in HORIZONS) + "。该过滤的方向随月份变化，不能作为已验证有效的第 1 层规则。",
        "- 7 月尤其值得警惕：下跌通道组的后续平均表现优于保留组，剔除会显著拉低均值。",
        "- 收盘价未复权，除权除息可能扭曲峰谷和收益；非 ST 使用当前名称，存在历史时点偏差。这里未计手续费、滑点、涨跌停成交可行性，也不是实际交易收益。",
        "- 日期和股票日的收益相互重叠，不能把上述样本数当作独立试验次数。正式使用前需修正价格口径，再做参数固定的样本外检验。",
        "",
    ]
    output = ROOT / "results" / "2026-01_08" / "报告.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(output)
    print(f"stock_days={total} removed={removed} wins={wins}")
    for horizon in HORIZONS:
        _, a = pooled(monthly, "all", horizon)
        _, b = pooled(monthly, "after_exclusion", horizon)
        print(f"{horizon}d all={a:.6f}% after={b:.6f}% delta={b-a:+.6f}pp")


if __name__ == "__main__":
    main()
