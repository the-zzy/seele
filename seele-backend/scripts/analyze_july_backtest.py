"""归因分析 2026-07 回测（run_id=3）：
1. 每笔已平仓交易盈亏 + 卖出后走势（是否卖飞）
2. 7 月全市场最强股票（区间涨幅/峰值涨幅）
3. 重建每天候选池，检查强势股是否在池内、AI 是否买过
"""

import json
import sys
from collections import defaultdict
from datetime import date, timedelta

sys.path.insert(0, '.')

from app import models
from app.database import SessionLocal
from app.services import backtest_engine

RUN_ID = 3
D1 = date(2026, 7, 1)
D2 = date(2026, 7, 31)


def get_trade_days(db):
    return [
        r[0]
        for r in db.query(models.TradeCalendar.trade_date)
        .filter(
            models.TradeCalendar.is_trading_day == 1,
            models.TradeCalendar.trade_date >= D1,
            models.TradeCalendar.trade_date <= D2,
        )
        .order_by(models.TradeCalendar.trade_date.asc())
        .all()
    ]


def fifo_round_trips(trades):
    """按 FIFO 匹配买卖，返回已平仓回合列表。"""
    by_symbol = defaultdict(list)
    for t in trades:
        by_symbol[t.symbol].append(t)
    trips = []
    for symbol, ts in by_symbol.items():
        ts.sort(key=lambda t: (t.trade_date, t.id))
        queue = []  # [(qty, entry_date, entry_price)]
        for t in ts:
            if t.trade_type == 'BUY':
                queue.append([t.quantity, t.trade_date, float(t.price)])
            else:
                remain = t.quantity
                while remain > 0 and queue:
                    lot = queue[0]
                    take = min(remain, lot[0])
                    pnl = (float(t.price) - lot[2]) * take
                    trips.append({
                        'symbol': symbol,
                        'name': t.name or symbol,
                        'entry_date': lot[1],
                        'entry_price': lot[2],
                        'qty': take,
                        'exit_date': t.trade_date,
                        'exit_price': float(t.price),
                        'pnl': pnl,
                    })
                    lot[0] -= take
                    remain -= take
                    if lot[0] == 0:
                        queue.pop(0)
    return trips


def main():
    db = SessionLocal()
    try:
        days = get_trade_days(db)
        trades = (
            db.query(models.BacktestTrade)
            .filter(models.BacktestTrade.run_id == RUN_ID)
            .order_by(models.BacktestTrade.trade_date.asc(), models.BacktestTrade.id.asc())
            .all()
        )
        trips = fifo_round_trips(trades)

        print('=== 1. 已平仓回合盈亏（按亏损排序）===')
        trips.sort(key=lambda x: x['pnl'])
        for x in trips:
            hold = (x['exit_date'] - x['entry_date']).days
            print(
                f"{x['symbol']} {x['name']} 买{x['entry_date']}@{x['entry_price']:.2f} "
                f"卖{x['exit_date']}@{x['exit_price']:.2f} 持仓{hold}天 "
                f"盈亏{x['pnl']:+.0f} ({(x['exit_price']/x['entry_price']-1)*100:+.1f}%)"
            )
        print(f'已实现合计: {sum(x["pnl"] for x in trips):+.0f}')

        print('\n=== 2. 卖出后走势（是否卖飞，7 月内）===')
        for x in trips:
            rows = (
                db.query(models.StockDaily)
                .filter(
                    models.StockDaily.symbol == x['symbol'],
                    models.StockDaily.trade_date > x['exit_date'],
                    models.StockDaily.trade_date <= D2,
                )
                .order_by(models.StockDaily.trade_date.asc())
                .all()
            )
            if not rows:
                print(f"{x['symbol']} 卖出后无后续数据")
                continue
            last_close = float(rows[-1].close)
            peak = max(float(r.close) for r in rows)
            peak_date = next(r.trade_date for r in rows if float(r.close) == peak)
            print(
                f"{x['symbol']} {x['name']} 卖出价{x['exit_price']:.2f} → "
                f"7/31 收{last_close:.2f} ({(last_close/x['exit_price']-1)*100:+.1f}%) "
                f"卖出后最高{peak:.2f}@{peak_date} ({(peak/x['exit_price']-1)*100:+.1f}%)"
            )

        print('\n=== 3. 7 月全市场强势股（有首末收盘）===')
        all_rows = (
            db.query(models.StockDaily)
            .filter(
                models.StockDaily.trade_date >= D1,
                models.StockDaily.trade_date <= D2,
            )
            .all()
        )
        by_symbol = defaultdict(list)
        for r in all_rows:
            by_symbol[r.symbol].append(r)
        name_map = {}
        for sym in by_symbol:
            sb = (
                db.query(models.StockBasic.name)
                .filter(models.StockBasic.symbol == sym)
                .first()
            )
            name_map[sym] = sb[0] if sb else sym

        stats = []
        for sym, rows in by_symbol.items():
            rows.sort(key=lambda r: r.trade_date)
            if rows[0].trade_date > D1 or rows[-1].trade_date < D2:
                continue
            start = float(rows[0].close)
            end = float(rows[-1].close)
            if start <= 0:
                continue
            peak = max(float(r.close) for r in rows)
            stats.append({
                'symbol': sym,
                'name': name_map[sym],
                'start': start,
                'end': end,
                'ret': (end / start - 1) * 100,
                'peak_gain': (peak / start - 1) * 100,
            })
        stats.sort(key=lambda s: s['ret'], reverse=True)
        print('区间涨幅 TOP 30：')
        for s in stats[:30]:
            print(
                f"{s['symbol']} {s['name']:<8} {s['start']:.2f}→{s['end']:.2f} "
                f"涨{s['ret']:+.1f}% 峰值{s['peak_gain']:+.1f}%"
            )

        print('\n=== 4. 每天候选池（重建，确认强势股是否可买）===')
        pool_by_day = {}
        for d in days:
            pool, _ = backtest_engine._get_pool(db, d)
            pool_by_day[d] = {s['symbol'] for s in pool}
            print(f"{d} 池子{len(pool)}只: {','.join(sorted(pool_by_day[d]))}", flush=True)

        print('\n=== 5. 强势股是否进过池子 ===')
        strong = [s for s in stats[:50] if s['ret'] > 5]
        for s in strong:
            in_days = [str(d) for d in days if s['symbol'] in pool_by_day.get(d, set())]
            traded = any(t.symbol == s['symbol'] for t in trades)
            if in_days or traded:
                print(
                    f"{s['symbol']} {s['name']} 涨{s['ret']:+.1f}% 池内{len(in_days)}天 "
                    f"{','.join(in_days[:12])} 是否交易过:{traded}"
                )
    finally:
        db.close()


if __name__ == '__main__':
    main()
