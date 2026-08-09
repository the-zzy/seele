"""
Baostock 日线拉取并发压测脚本

用于验证 baostock 单 session 内多线程并发是否安全，并找出合适的并发参数。

运行方式：
    cd seele-backend
    .venv/Scripts/python scripts/test_baostock_concurrency.py
"""

import os
import sys
import random
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from app.database import SessionLocal
from app import models
from app.sync_worker import _fetch_baostock_chunk

SAMPLE_SIZE = 150
TRADE_DATE = '20260707'


def get_sample_symbols(db, sample_size):
    rows = db.query(models.StockBasic.symbol, models.StockBasic.market).filter(
        models.StockBasic.market != '北交所'
    ).all()
    symbols = [r.symbol for r in rows]
    random.shuffle(symbols)
    return symbols[:min(sample_size, len(symbols))]


def run_once(symbols, trade_date, threads):
    start = time.monotonic()
    records, skipped, failed = _fetch_baostock_chunk(
        symbols, trade_date,
        chunk_threads=threads,
        per_request_timeout=8.0,
        retry_timeout=12.0,
        retry_attempts=1,
        request_delay=0.15,
    )
    elapsed = time.monotonic() - start
    return records, skipped, failed, elapsed


def main():
    db = SessionLocal()
    try:
        symbols = get_sample_symbols(db, SAMPLE_SIZE)
    finally:
        db.close()

    print(f'随机抽取 {len(symbols)} 只股票，交易日 {TRADE_DATE}')
    baseline = None
    for threads in [1, 3, 5, 8]:
        records, skipped, failed, elapsed = run_once(symbols, TRADE_DATE, threads)
        rate = len(records) / elapsed if elapsed else 0
        print(
            f'threads={threads:2d}: elapsed={elapsed:6.2f}s '
            f'records={len(records):4d} skipped={len(skipped):4d} failed={len(failed):4d} '
            f'rate={rate:.2f}只/秒'
        )
        if baseline is None:
            baseline = {r['symbol']: float(r['close']) for r in records if r.get('close') is not None}
        else:
            current = {r['symbol']: float(r['close']) for r in records if r.get('close') is not None}
            mismatch = sum(
                1 for symbol, close in baseline.items()
                if symbol in current and abs(current[symbol] - close) > 1e-6
            )
            missing = len(set(baseline.keys()) - set(current.keys()))
            print(f'  与单线程不一致 {mismatch} 只，缺失 {missing} 只')


if __name__ == '__main__':
    main()
