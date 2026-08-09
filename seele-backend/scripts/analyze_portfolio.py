"""分析真实持仓/交易数据，输出交易诊断指标。"""
import os
import sys
from collections import defaultdict

os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, '.')

from app.database import SessionLocal
from app import models


def fmt(v, digits=2):
    if v is None:
        return '-'
    return f'{v:,.{digits}f}'


def main():
    db = SessionLocal()
    try:
        config = db.query(models.PortfolioConfig).first()
        trades = db.query(models.PortfolioTrade).order_by(
            models.PortfolioTrade.trade_date, models.PortfolioTrade.id
        ).all()
        positions = db.query(models.PortfolioPosition).order_by(
            models.PortfolioPosition.symbol
        ).all()
        closed = db.query(models.PortfolioClosed).order_by(
            models.PortfolioClosed.close_date
        ).all()
        summary = db.query(models.PortfolioDailySummary).order_by(
            models.PortfolioDailySummary.trade_date
        ).all()
    finally:
        db.close()

    initial_capital = float(config.initial_capital) if config else 35000.0
    print(f'== 配置 ==')
    print(f'初始资金: {fmt(initial_capital)}')
    if config:
        print(f'佣金率: {config.commission_rate}, 印花税率: {config.stamp_tax_rate}, 过户费率: {config.transfer_rate}')

    print(f'\n== 交易记录总数 ==')
    print(f'总交易笔数: {len(trades)}')
    buys = [t for t in trades if t.trade_type == 'BUY']
    sells = [t for t in trades if t.trade_type == 'SELL']
    print(f'买入笔数: {len(buys)}, 卖出笔数: {len(sells)}')
    if trades:
        print(f'首笔交易: {trades[0].trade_date}, 末笔交易: {trades[-1].trade_date}')

    print(f'\n== 当前持仓 ({len(positions)}) ==')
    total_mv = 0.0
    total_cost = 0.0
    for p in positions:
        mv = float(p.market_value or 0)
        cost = float(p.avg_cost) * int(p.quantity)
        total_mv += mv
        total_cost += cost
        pnl_pct = (float(p.unrealized_pnl) / cost * 100) if cost else 0
        print(f'{p.symbol} {p.name}: {p.quantity}股 成本{p.avg_cost} 现价{p.current_price} '
              f'市值{fmt(mv)} 浮盈{fmt(p.unrealized_pnl)}({fmt(pnl_pct)}%) '
              f'组={p.group} 首买={p.first_buy_date} 止损={p.stop_loss_price} 止盈={p.take_profit_price}')
    print(f'持仓总成本: {fmt(total_cost)}, 持仓总市值: {fmt(total_mv)}')
    print(f'平均持仓成本占总资产比: {fmt(total_cost / initial_capital * 100)}%')

    print(f'\n== 已清仓 ({len(closed)}) ==')
    wins = [c for c in closed if c.realized_pnl > 0]
    losses = [c for c in closed if c.realized_pnl <= 0]
    print(f'盈利笔数: {len(wins)}, 亏损笔数: {len(losses)}, 胜率: {fmt(len(wins) / len(closed) * 100 if closed else 0)}%')
    total_realized = sum(float(c.realized_pnl) for c in closed)
    print(f'已实现总盈亏: {fmt(total_realized)}')
    for c in sorted(closed, key=lambda x: x.realized_pnl):
        hold_days = (c.close_date - c.open_date).days
        print(f'{c.symbol} {c.name}: 持仓{hold_days}天 ({c.open_date}~{c.close_date}) '
              f'买均价{c.avg_buy_price} 卖均价{c.avg_sell_price} '
              f'盈亏{fmt(c.realized_pnl)} ({fmt(c.pnl_pct)}%) 费用{fmt(c.total_fee)}')

    print(f'\n== 每日资产汇总 ==')
    print(f'天数: {len(summary)}')
    if summary:
        print(f'区间: {summary[0].trade_date} ~ {summary[-1].trade_date}')
        final = summary[-1]
        print(f'期末: 投入成本{fmt(final.total_invested)} 市值{fmt(final.total_market_value)} '
              f'当日盈亏{fmt(final.daily_pnl)} 累计盈亏{fmt(final.cumulative_pnl)} '
              f'已实现{fmt(final.realized_pnl)} 浮动{fmt(final.unrealized_pnl)}')
        cum = [float(s.cumulative_pnl) for s in summary]
        peak = max(cum)
        drawdowns = []
        run_peak = cum[0]
        for v in cum:
            run_peak = max(run_peak, v)
            if run_peak != 0:
                drawdowns.append((v - run_peak) / abs(run_peak) * 100)
        max_dd = min(drawdowns) if drawdowns else 0
        peak_date = summary[cum.index(peak)].trade_date
        print(f'累计盈亏峰值: {fmt(peak)} ({peak_date})')
        print(f'最大回撤(按累计盈亏): {fmt(max_dd)}%')
        # 计算日盈亏正负分布
        dailies = [float(s.daily_pnl) for s in summary]
        up_days = sum(1 for d in dailies if d > 0)
        down_days = sum(1 for d in dailies if d < 0)
        flat_days = sum(1 for d in dailies if d == 0)
        print(f'盈利日: {up_days}, 亏损日: {down_days}, 持平日: {flat_days}')
        if up_days + down_days:
            print(f'日胜率: {fmt(up_days / (up_days + down_days) * 100)}%')
        print(f'日均盈亏: {fmt(sum(dailies) / len(dailies))}, 日盈亏标准差: {fmt((sum((d - sum(dailies)/len(dailies))**2 for d in dailies)/len(dailies))**0.5)}')
        print(f'最大单日盈利: {fmt(max(dailies))}, 最大单日亏损: {fmt(min(dailies))}')

    print(f'\n== 费用统计 ==')
    total_fee = sum(float(t.commission or 0) + float(t.stamp_tax or 0) + float(t.transfer_fee or 0) for t in trades)
    total_amount = sum(float(t.amount) for t in trades)
    print(f'总手续费: {fmt(total_fee)}, 总成交额: {fmt(total_amount)}, 费率占比: {fmt(total_fee / total_amount * 100 if total_amount else 0, 3)}%')
    print(f'其中佣金: {fmt(sum(float(t.commission or 0) for t in trades))}, '
          f'印花税: {fmt(sum(float(t.stamp_tax or 0) for t in trades))}, '
          f'过户费: {fmt(sum(float(t.transfer_fee or 0) for t in trades))}')

    print(f'\n== 按股票统计 ==')
    by_symbol = defaultdict(list)
    for t in trades:
        by_symbol[t.symbol].append(t)
    for sym, ts in sorted(by_symbol.items()):
        nb = sum(1 for t in ts if t.trade_type == 'BUY')
        ns = sum(1 for t in ts if t.trade_type == 'SELL')
        qty = sum(t.quantity for t in ts if t.trade_type == 'BUY') - sum(t.quantity for t in ts if t.trade_type == 'SELL')
        amt = sum(float(t.amount) for t in ts)
        days = sorted(set(str(t.trade_date) for t in ts))
        span = (ts[-1].trade_date - ts[0].trade_date).days if len(ts) > 1 else 0
        print(f'{sym} {ts[0].name}: {len(ts)}笔(B{nb}/S{ns}) 余{qty}股 成交额{fmt(amt)} 区间{days[0]}~{days[-1]} ({span}天)')

    print(f'\n== 单笔金额分布 ==')
    amounts = sorted(float(t.amount) for t in trades)
    if amounts:
        n = len(amounts)
        print(f'最小: {fmt(amounts[0])}, 25分位: {fmt(amounts[n//4])}, 中位: {fmt(amounts[n//2])}, '
              f'75分位: {fmt(amounts[3*n//4])}, 最大: {fmt(amounts[-1])}')
        print(f'单笔<1000元: {sum(1 for a in amounts if a < 1000)}, '
              f'1000-5000: {sum(1 for a in amounts if 1000 <= a < 5000)}, '
              f'5000-10000: {sum(1 for a in amounts if 5000 <= a < 10000)}, '
              f'>10000: {sum(1 for a in amounts if a >= 10000)}')

    # 同一交易日同一股票买卖（疑似T+0/做T）
    print(f'\n== 同日买卖（做T/网格）统计 ==')
    day_trades = defaultdict(lambda: {'b': 0, 's': 0, 'b_amt': 0.0, 's_amt': 0.0, 'b_qty': 0, 's_qty': 0})
    for t in trades:
        key = (str(t.trade_date), t.symbol)
        if t.trade_type == 'BUY':
            day_trades[key]['b'] += 1
            day_trades[key]['b_amt'] += float(t.amount)
            day_trades[key]['b_qty'] += t.quantity
        else:
            day_trades[key]['s'] += 1
            day_trades[key]['s_amt'] += float(t.amount)
            day_trades[key]['s_qty'] += t.quantity
    same_day = {k: v for k, v in day_trades.items() if v['b'] > 0 and v['s'] > 0}
    print(f'同日有买卖的日-股票组合: {len(same_day)}')
    t0_profit = 0.0
    for (d, s), v in sorted(same_day.items()):
        pnl = v['s_amt'] - v['b_amt']
        t0_profit += pnl
        print(f'{d} {s}: 买{v["b_qty"]}股{v["b_amt"]:.0f}元 卖{v["s_qty"]}股{v["s_amt"]:.0f}元 净{v["b_qty"] - v["s_qty"]}股 差{pnl:+.0f}元')
    print(f'做T累计差价: {fmt(t0_profit)}')

    # 持仓周期（从建仓到清仓）
    print(f'\n== 持仓周期统计 (已清仓) ==')
    if closed:
        holds = [(c.close_date - c.open_date).days for c in closed]
        holds.sort()
        print(f'最短: {holds[0]}天, 中位: {holds[len(holds)//2]}天, 最长: {holds[-1]}天')
        print(f'<=5天: {sum(1 for h in holds if h <= 5)}, 6-20天: {sum(1 for h in holds if 6 <= h <= 20)}, '
              f'21-60天: {sum(1 for h in holds if 21 <= h <= 60)}, >60天: {sum(1 for h in holds if h > 60)}')

    print(f'\n== 组合汇总 ==')
    realized = total_realized
    unrealized = sum(float(p.unrealized_pnl or 0) for p in positions)
    total_pnl = realized + unrealized
    print(f'已实现盈亏: {fmt(realized)}')
    print(f'浮动盈亏: {fmt(unrealized)}')
    print(f'总盈亏: {fmt(total_pnl)}')
    print(f'相对初始资金收益率: {fmt(total_pnl / initial_capital * 100 if initial_capital else 0)}%')
    print(f'相对当前投入成本收益率: {fmt(total_pnl / total_cost * 100 if total_cost else 0)}%')


if __name__ == '__main__':
    main()
