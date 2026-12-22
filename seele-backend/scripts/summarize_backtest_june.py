"""汇总 2026-06 回测（默认 run_id=7）结果。

用法（在 seele-backend 目录下）：
    .venv/Scripts/python.exe scripts/summarize_backtest_june.py [run_id]
"""

import json
import sys
from collections import defaultdict

sys.path.insert(0, '.')

from app.database import SessionLocal
from app import models

RUN_ID = int(sys.argv[1]) if len(sys.argv) > 1 else 7


def main() -> None:
    db = SessionLocal()
    try:
        run = db.query(models.BacktestRun).filter(models.BacktestRun.id == RUN_ID).first()
        if not run:
            print(f'run_id={RUN_ID} 不存在')
            return
        print('=== 回测概览 ===')
        print(
            f'run_id={run.id} status={run.status} 区间={run.start_date} ~ {run.end_date} '
            f'模型={run.ai_model}'
        )
        print(
            f'初始资金={float(run.initial_capital):,.2f} 期末现金={float(run.cash):,.2f} '
            f'持仓市值={float(run.total_market_value):,.2f} '
            f'总收益率={float(run.total_return_pct):.2f}%'
        )

        trades = (
            db.query(models.BacktestTrade)
            .filter(models.BacktestTrade.run_id == RUN_ID)
            .order_by(models.BacktestTrade.trade_date.asc(), models.BacktestTrade.id.asc())
            .all()
        )
        print(f'\n=== 交易明细（共 {len(trades)} 笔）===')
        print('日期        类型  代码      名称          价格     数量    金额')
        for t in trades:
            print(
                f'{t.trade_date}  {t.trade_type:<4} {t.symbol:<8} {t.name or "":<8} '
                f'{float(t.price):>8.2f} {t.quantity:>7} {float(t.amount):>10,.2f}'
            )

        pos = defaultdict(int)
        names = {}
        for t in trades:
            if t.trade_type == 'BUY':
                pos[t.symbol] += t.quantity
                names[t.symbol] = t.name or t.symbol
            else:
                pos[t.symbol] -= t.quantity
        print('\n=== 期末持仓 ===')
        for s, q in sorted(pos.items()):
            if q > 0:
                print(f'{s} {names[s]} {q} 股')

        snaps = (
            db.query(models.BacktestDailySnapshot)
            .filter(models.BacktestDailySnapshot.run_id == RUN_ID)
            .order_by(models.BacktestDailySnapshot.trade_date.asc())
            .all()
        )
        print(f'\n=== 每日净值（{len(snaps)} 条）===')
        print('日期        现金       市值      总资产    当日盈亏   累计盈亏')
        for s in snaps:
            print(
                f'{s.trade_date}  {float(s.cash):>9,.2f} {float(s.total_market_value):>9,.2f} '
                f'{float(s.total_asset):>9,.2f} {float(s.daily_pnl):>9,.2f} '
                f'{float(s.cumulative_pnl):>9,.2f}'
            )

        logs = (
            db.query(models.BacktestDecisionLog)
            .filter(models.BacktestDecisionLog.run_id == RUN_ID)
            .order_by(models.BacktestDecisionLog.trade_date.asc())
            .all()
        )
        print(f'\n=== AI 决策日志（{len(logs)} 条）===')
        for lg in logs:
            actions = {}
            reasoning = ''
            try:
                actions = json.loads(lg.parsed_actions or '{}')
                reasoning = actions.get('reasoning', '')
            except Exception:
                reasoning = lg.parsed_actions or ''
            buys = ','.join(f"{a['symbol']}x{a['quantity']}" for a in actions.get('buy', []))
            sells = ','.join(f"{a['symbol']}x{a['quantity']}" for a in actions.get('sell', []))
            print(
                f'{lg.trade_date} [{lg.latency_ms}ms] '
                f'买[{buys}] 卖[{sells}] | {reasoning}'
            )
    finally:
        db.close()


if __name__ == '__main__':
    main()
