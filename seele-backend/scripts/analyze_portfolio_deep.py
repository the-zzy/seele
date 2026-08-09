"""深入分析：月度盈亏、盈亏比、T+0、回撤时间线、华天科技建仓轨迹、数据一致性。"""
import os
import sys
from collections import defaultdict

os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, '.')

from app.database import SessionLocal
from app import models


def fmt(v, digits=2):
    return '-' if v is None else f'{v:,.{digits}f}'


def main():
    db = SessionLocal()
    try:
        trades = db.query(models.PortfolioTrade).order_by(
            models.PortfolioTrade.trade_date, models.PortfolioTrade.id
        ).all()
        positions = db.query(models.PortfolioPosition).all()
        closed = db.query(models.PortfolioClosed).all()
        summary = db.query(models.PortfolioDailySummary).order_by(
            models.PortfolioDailySummary.trade_date
        ).all()
    finally:
        db.close()

    # ========== 1. 月度实现盈亏 ==========
    print('== 月度已实现盈亏（按清仓记录） ==')
    by_month = defaultdict(lambda: {'pnl': 0.0, 'n': 0, 'w': 0})
    for c in closed:
        m = c.close_date.strftime('%Y-%m')
        by_month[m]['pnl'] += float(c.realized_pnl)
        by_month[m]['n'] += 1
        if c.realized_pnl > 0:
            by_month[m]['w'] += 1
    for m in sorted(by_month):
        v = by_month[m]
        print(f'{m}: {v["n"]}笔清仓 盈亏{fmt(v["pnl"])} 胜{v["w"]}/{v["n"]}')

    print('\n== 月度成交额与交易笔数（按交易日） ==')
    by_month_trade = defaultdict(lambda: {'n': 0, 'amt': 0.0})
    for t in trades:
        m = t.trade_date.strftime('%Y-%m')
        by_month_trade[m]['n'] += 1
        by_month_trade[m]['amt'] += float(t.amount)
    for m in sorted(by_month_trade):
        v = by_month_trade[m]
        print(f'{m}: {v["n"]}笔 成交额{fmt(v["amt"], 0)}')

    # ========== 2. 盈亏比/期望 ==========
    print('\n== 已清仓盈亏分布 ==')
    wins = [float(c.realized_pnl) for c in closed if c.realized_pnl > 0]
    losses = [float(c.realized_pnl) for c in closed if c.realized_pnl <= 0]
    avg_win = sum(wins) / len(wins) if wins else 0
    avg_loss = sum(losses) / len(losses) if losses else 0
    pf = sum(wins) / abs(sum(losses)) if losses else float('inf')
    print(f'盈利笔均: {fmt(avg_win)}, 亏损笔均: {fmt(avg_loss)}, 盈亏比: {fmt(avg_win / abs(avg_loss) if avg_loss else 0)}')
    print(f'利润因子: {fmt(pf)}')
    print(f'单笔期望: {fmt(sum(float(c.realized_pnl) for c in closed) / len(closed))}')
    print(f'盈利笔合计: {fmt(sum(wins))}, 亏损笔合计: {fmt(sum(losses))}')

    # 按持仓天数分组
    print('\n== 按持仓周期分组胜率与盈亏 ==')
    groups = {'<=2天': (0, 2), '3-7天': (3, 7), '8-20天': (8, 20), '>20天': (21, 10**9)}
    for label, (lo, hi) in groups.items():
        sel = [c for c in closed if lo <= (c.close_date - c.open_date).days <= hi]
        if not sel:
            continue
        w = sum(1 for c in sel if c.realized_pnl > 0)
        pnl = sum(float(c.realized_pnl) for c in sel)
        print(f'{label}: {len(sel)}笔 胜率{fmt(w / len(sel) * 100)}% 盈亏{fmt(pnl)}')

    # ========== 3. 纯 T+0（同日买卖、净股数=0） ==========
    print('\n== 纯 T+0 回转（同日买卖且净股数=0） ==')
    day_map = defaultdict(lambda: {'b_amt': 0.0, 's_amt': 0.0, 'b_qty': 0, 's_qty': 0})
    for t in trades:
        key = (t.trade_date, t.symbol)
        if t.trade_type == 'BUY':
            day_map[key]['b_amt'] += float(t.amount)
            day_map[key]['b_qty'] += t.quantity
        else:
            day_map[key]['s_amt'] += float(t.amount)
            day_map[key]['s_qty'] += t.quantity
    t0_items = []
    for (d, s), v in sorted(day_map.items()):
        if v['b_qty'] > 0 and v['s_qty'] > 0 and v['b_qty'] == v['s_qty']:
            t0_items.append((d, s, v['s_amt'] - v['b_amt']))
    t0_pnl = sum(x[2] for x in t0_items)
    t0_wins = sum(1 for x in t0_items if x[2] > 0)
    print(f'次数: {len(t0_items)}, 胜率: {fmt(t0_wins / len(t0_items) * 100 if t0_items else 0)}%')
    print(f'合计差价(未扣费): {fmt(t0_pnl)}')
    for d, s, p in t0_items:
        print(f'  {d} {s}: {fmt(p, 0)}')

    # ========== 4. 华天科技建仓轨迹 ==========
    print('\n== 002185 华天科技全部交易 ==')
    ht = [t for t in trades if t.symbol == '002185']
    for t in sorted(ht, key=lambda x: (x.trade_date, x.id)):
        print(f'{t.trade_date} {t.trade_type} {t.quantity}股 @{t.price} 金额{fmt(t.amount, 0)} {t.remark or ""}')

    # ========== 5. 日度汇总 vs 交易记录一致性 ==========
    print('\n== 数据一致性检查 ==')
    print(f'portfolio_position 表: 持仓市值={fmt(sum(float(p.market_value or 0) for p in positions))}, '
          f'浮盈={fmt(sum(float(p.unrealized_pnl or 0) for p in positions))}')
    print(f'portfolio_daily_summary 末行: 市值={fmt(summary[-1].total_market_value) if summary else "-"}, '
          f'已实现={fmt(summary[-1].realized_pnl) if summary else "-"}, '
          f'累计={fmt(summary[-1].cumulative_pnl) if summary else "-"}')
    print(f'portfolio_closed 已实现合计: {fmt(sum(float(c.realized_pnl) for c in closed))}')
    print(f'每日汇总已实现合计: {fmt(sum(float(s.realized_pnl) for s in summary))}')

    # 每日汇总与手工计算的每日累计对比（用 trade 记录重建）
    print('\n== 每日汇总序列（最近15个交易日） ==')
    for s in summary[-15:]:
        print(f'{s.trade_date}: 市值{fmt(s.total_market_value)} 当日{fmt(s.daily_pnl)} 累计{fmt(s.cumulative_pnl)}')

    # ========== 6. 最大亏损股票贡献 ==========
    print('\n== 亏损贡献排名（已清仓） ==')
    for c in sorted(closed, key=lambda x: x.realized_pnl)[:10]:
        print(f'{c.symbol} {c.name}: {fmt(c.realized_pnl)}')

    print('\n== 盈利贡献排名（已清仓） ==')
    for c in sorted(closed, key=lambda x: -x.realized_pnl)[:10]:
        print(f'{c.symbol} {c.name}: {fmt(c.realized_pnl)}')

    # ========== 7. 每日交易频率 ==========
    print('\n== 交易频率 ==')
    trade_days = defaultdict(int)
    for t in trades:
        trade_days[t.trade_date] += 1
    counts = sorted(trade_days.values())
    total_days = len(counts)
    print(f'有交易的交易日: {total_days}天, 总笔数: {len(trades)}, 平均每天{fmt(len(trades) / total_days, 1)}笔')
    print(f'单日最多: {counts[-1]}笔, 最少: {counts[0]}笔')
    print(f'>=5笔的天数: {sum(1 for c in counts if c >= 5)}, >=8笔: {sum(1 for c in counts if c >= 8)}')

    # 连续亏损交易日统计
    print('\n== 连续亏损/盈利日（按每日汇总） ==')
    streak = 0
    max_loss_streak = 0
    max_win_streak = 0
    cur_win = 0
    for s in summary:
        if float(s.daily_pnl) < 0:
            streak += 1
            cur_win = 0
            max_loss_streak = max(max_loss_streak, streak)
        else:
            streak = 0
            cur_win += 1
            max_win_streak = max(max_win_streak, cur_win)
    print(f'最长连续亏损日: {max_loss_streak}, 最长连续盈利日: {max_win_streak}')


if __name__ == '__main__':
    main()
