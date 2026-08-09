#!/usr/bin/env python3
"""分析回测 #28 的真实数据"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text

from app.config import get_settings


def main():
    settings = get_settings()
    engine = create_engine(settings.database_url)
    run_id = 28
    output_path = Path(__file__).resolve().parent / 'backtest_28_analysis.txt'

    lines = []
    with engine.connect() as conn:
        # 1. run 基本信息
        run = conn.execute(
            text('SELECT * FROM backtest_run WHERE id = :id'),
            {'id': run_id},
        ).mappings().first()
        lines.append('=== 回测基本信息 ===')
        lines.append(str(dict(run)))
        lines.append('')

        # 2. 每日快照
        snapshots = conn.execute(
            text(
                'SELECT trade_date, cash, total_market_value, total_asset, '
                'daily_pnl, cumulative_pnl, unrealized_pnl '
                'FROM backtest_daily_snapshot WHERE run_id = :id ORDER BY trade_date'
            ),
            {'id': run_id},
        ).mappings().all()
        lines.append('=== 每日快照 ===')
        for s in snapshots:
            lines.append(
                f"{s['trade_date']} | 总资产={s['total_asset']:>12.2f} | "
                f"市值={s['total_market_value']:>12.2f} | 现金={s['cash']:>12.2f} | "
                f"当日盈亏={s['daily_pnl']:>10.2f} | 累计盈亏={s['cumulative_pnl']:>10.2f}"
            )
        lines.append('')

        # 3. 交易记录
        trades = conn.execute(
            text(
                'SELECT trade_date, symbol, name, trade_type, price, quantity, amount, fee '
                'FROM backtest_trade WHERE run_id = :id ORDER BY trade_date, id'
            ),
            {'id': run_id},
        ).mappings().all()
        lines.append('=== 交易记录 ===')
        for t in trades:
            lines.append(
                f"{t['trade_date']} | {t['trade_type']:>4} | {t['symbol']} {t['name']} | "
                f"价={t['price']:>10.4f} | 量={t['quantity']:>6} | "
                f"额={t['amount']:>12.2f} | 费={t['fee']:>8.4f}"
            )
        lines.append('')

        # 4. 按股票统计盈亏贡献
        symbol_pnl = {}
        for t in trades:
            symbol = t['symbol']
            name = t['name']
            if symbol not in symbol_pnl:
                symbol_pnl[symbol] = {'name': name, 'buy_amount': 0, 'sell_amount': 0, 'fee': 0, 'quantity': 0}
            if t['trade_type'] == 'BUY':
                symbol_pnl[symbol]['buy_amount'] += float(t['amount'])
                symbol_pnl[symbol]['quantity'] += t['quantity']
                symbol_pnl[symbol]['fee'] += float(t['fee'])
            else:
                symbol_pnl[symbol]['sell_amount'] += float(t['amount'])
                symbol_pnl[symbol]['quantity'] -= t['quantity']
                symbol_pnl[symbol]['fee'] += float(t['fee'])

        lines.append('=== 已清仓股票已实现盈亏统计（卖出金额 - 买入金额 - 手续费）===')
        for symbol, data in sorted(symbol_pnl.items(), key=lambda x: x[1]['sell_amount'] - x[1]['buy_amount'] - x[1]['fee']):
            if data['quantity'] == 0:
                pnl = data['sell_amount'] - data['buy_amount'] - data['fee']
                lines.append(f"{symbol} {data['name']} | 已实现盈亏={pnl:>10.2f}")
        lines.append('')

        # 5. AI 决策日志（全部）
        logs = conn.execute(
            text(
                'SELECT trade_date, llm_raw_response, parsed_actions '
                'FROM backtest_decision_log WHERE run_id = :id ORDER BY trade_date'
            ),
            {'id': run_id},
        ).mappings().all()
        lines.append('=== AI 决策日志 ===')
        for log in logs:
            lines.append(f"日期: {log['trade_date']}")
            lines.append(f"原始响应: {log['llm_raw_response']}")
            lines.append(f"解析动作: {log['parsed_actions']}")
            lines.append('---')

    output_path.write_text('\n'.join(lines), encoding='utf-8')
    print(f'分析结果已写入: {output_path}')


if __name__ == '__main__':
    main()
