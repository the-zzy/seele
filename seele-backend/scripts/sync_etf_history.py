"""回填持仓 ETF 的历史日线（东方财富源）到 board_daily。

用法：
    .venv/Scripts/python scripts/sync_etf_history.py                  # 自动处理持仓中缺数据的 ETF
    .venv/Scripts/python scripts/sync_etf_history.py 562590           # 指定代码
    .venv/Scripts/python scripts/sync_etf_history.py 562590 --start 20260601 --end 20260809
"""
import argparse
import os
import socket
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DEPLOY_ENV', 'dev')

import pandas as pd

from app import models
from app.crud import board_daily_crud
from app.database import SessionLocal


def _as_float(val):
    if val is None:
        return None
    try:
        if val != val:  # NaN
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


def _fetch_hist(code: str, start: str, end: str):
    """拉取 ETF 历史日线：东方财富优先，失败回退新浪。"""
    import akshare as ak

    last_err = None
    for attempt in range(3):
        old = socket.getdefaulttimeout()
        socket.setdefaulttimeout(30)
        try:
            df = ak.fund_etf_hist_em(
                symbol=code, period='daily', start_date=start, end_date=end
            )
            if df is not None and not df.empty:
                return df, None
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
        finally:
            socket.setdefaulttimeout(old)

    # 回退新浪源：fund_etf_hist_sina 无日期参数，需全量拉取后按区间过滤
    prefix = 'sh' if code.startswith('5') else 'sz'
    symbol = f'{prefix}{code}'
    for attempt in range(3):
        old = socket.getdefaulttimeout()
        socket.setdefaulttimeout(30)
        try:
            df = ak.fund_etf_hist_sina(symbol=symbol)
            if df is not None and not df.empty:
                date_str = df['date'].astype(str).str.replace('-', '')
                df = df[(date_str >= start) & (date_str <= end)]
                return df, None
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
        finally:
            socket.setdefaulttimeout(old)

    return None, str(last_err)


def _normalize(df) -> pd.DataFrame:
    """统一 EM / 新浪两种列名为 (trade_date, open, high, low, close, volume, amount, pct_chg)"""
    if '日期' in df.columns:
        return pd.DataFrame({
            'trade_date': df['日期'].astype(str).str.strip(),
            'open': df['开盘'],
            'high': df['最高'],
            'low': df['最低'],
            'close': df['收盘'],
            'volume': df['成交量'],
            'amount': df['成交额'],
            'pct_chg': df['涨跌幅'],
        })
    df = df.sort_values('date').reset_index(drop=True)
    prev = df['close'].shift(1)
    pct = ((df['close'] - prev) / prev * 100).round(4)
    return pd.DataFrame({
        'trade_date': df['date'].astype(str).str.strip(),
        'open': df['open'],
        'high': df['high'],
        'low': df['low'],
        'close': df['close'],
        'volume': df['volume'],
        'amount': df['amount'],
        'pct_chg': pct,
    })


def _to_records(code: str, df) -> list[dict]:
    df = _normalize(df)
    records = []
    for _, row in df.iterrows():
        records.append({
            'code': code,
            'trade_date': row['trade_date'],
            'open': _as_float(row.get('open')),
            'high': _as_float(row.get('high')),
            'low': _as_float(row.get('low')),
            'close': _as_float(row.get('close')),
            'volume': _as_float(row.get('volume')),
            'amount': _as_float(row.get('amount')),
            'pct_chg': _as_float(row.get('pct_chg')),
        })
    return records


def _portfolio_etf_codes(db) -> list[str]:
    trade_symbols = [
        r[0]
        for r in db.query(models.PortfolioTrade.symbol).distinct().all()
    ]
    if not trade_symbols:
        return []
    etf_rows = db.query(models.BoardInfo.code).filter(
        models.BoardInfo.category == 'etf',
        models.BoardInfo.code.in_(trade_symbols),
    ).all()
    codes = {r[0] for r in etf_rows}
    for s in trade_symbols:
        if s.isdigit() and s.startswith(('5', '1')):
            codes.add(s)
    return sorted(codes)


def main():
    parser = argparse.ArgumentParser(description='回填持仓 ETF 历史日线到 board_daily')
    parser.add_argument(
        'codes', nargs='*', help='ETF 代码；缺省自动取持仓中的 ETF'
    )
    parser.add_argument(
        '--start', default=None,
        help='开始日期 YYYYMMDD，缺省取该 ETF 在持仓中的最早交易日',
    )
    parser.add_argument(
        '--end', default=None,
        help='结束日期 YYYYMMDD，缺省今天',
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        codes = args.codes or _portfolio_etf_codes(db)
        if not codes:
            print('没有需要回填的 ETF 代码')
            return

        total_records = 0
        for code in codes:
            trade_dates = [
                r[0]
                for r in db.query(models.PortfolioTrade.trade_date)
                .filter(models.PortfolioTrade.symbol == code)
                .all()
            ]
            if not trade_dates:
                print(f'{code}: 持仓中无交易记录，跳过')
                continue

            earliest = min(trade_dates)
            start = args.start or earliest.strftime('%Y%m%d')
            end = args.end or datetime.now().strftime('%Y%m%d')

            df, err = _fetch_hist(code, start, end)
            if err:
                print(f'{code}: 拉取失败 {err}')
                continue
            if df is None or df.empty:
                print(f'{code}: {start}~{end} 无数据')
                continue

            records = _to_records(code, df)
            board_daily_crud.upsert_batch(db, records)
            db.commit()
            total_records += len(records)
            print(
                f'{code}: 写入 {len(records)} 条 '
                f'({records[0]["trade_date"]} ~ {records[-1]["trade_date"]})'
            )
    finally:
        db.close()

    print(f'完成，共写入 {total_records} 条')


if __name__ == '__main__':
    main()
