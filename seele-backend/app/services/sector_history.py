"""东方财富三级行业指数历史日线。"""
import concurrent.futures
import logging
import math
import socket
from datetime import timedelta

import requests
from sqlalchemy import func, or_, and_
from sqlalchemy.dialects.mysql import insert

from app import models
from app.config import get_settings
from app.database import SessionLocal

log = logging.getLogger(__name__)
URL = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/'}


class NoHistoryError(ValueError):
    """数据源未提供该代码/日期段的日线。"""


def fetch_board_history(code, start='19900101', end='20500101'):
    """返回数据库字段格式；空历史视为失败，避免误报同步成功。"""
    market = '90' if code.startswith('BK') else ('1' if code.startswith('5') else '0')
    response = requests.get(URL, params={
        'secid': f'{market}.{code}', 'fields1': 'f1,f2,f3,f4,f5,f6',
        'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61',
        'klt': 101, 'fqt': 0, 'beg': start, 'end': end, 'lmt': 1000000,
    }, headers=HEADERS, timeout=30)
    response.raise_for_status()
    payload = response.json()
    data = payload.get('data') or {}
    if payload.get('rc') == 100 and not data:
        raise NoHistoryError(f'{code} 在东方财富暂无历史日线')
    if payload.get('rc') != 0:
        raise RuntimeError(f'{code} 历史接口返回错误: {payload.get("rc")}')
    if not data.get('klines'):
        raise NoHistoryError(f'{code} 历史日线为空')
    records = []
    for line in data['klines']:
        fields = line.split(',')
        if len(fields) < 9:
            raise ValueError(f'{code} 日线字段不完整: {line[:80]}')
        values = [float(fields[i]) if fields[i] not in ('', '-') else None
                  for i in (1, 3, 4, 2, 5, 6, 8)]
        values = [value if value is None or math.isfinite(value) else None for value in values]
        records.append(dict(code=code, trade_date=fields[0], open=values[0], high=values[1],
                            low=values[2], close=values[3], volume=values[4],
                            amount=values[5], pct_chg=values[6]))
    return records


def sync_sector_history(progress=None, full=False, market=False):
    """按板块增量写入历史日线，失败板块会记录并在下次重试。"""
    db = SessionLocal()
    try:
        if market:
            codes = [row[0] for row in db.query(models.BoardInfo.code).filter(or_(
                and_(models.BoardInfo.category == 'concept', models.BoardInfo.source == 'em'),
                models.BoardInfo.category == 'etf',
            )).all()]
        else:
            codes = [row[0] for row in db.query(models.StockSectorLevel.board_code).distinct().all()]
        latest = dict(db.query(models.BoardDaily.code, func.max(models.BoardDaily.trade_date))
                      .filter(models.BoardDaily.code.in_(codes)).group_by(models.BoardDaily.code).all())
    finally:
        db.close()
    if not codes:
        raise ValueError('请先同步板块列表')
    total_rows = 0
    failures = {}
    skipped = []
    workers = min(8, max(2, get_settings().sync_max_workers))
    previous_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(30)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {}
            for code in codes:
                start = '19900101' if full or code not in latest else (latest[code] - timedelta(days=5)).strftime('%Y%m%d')
                futures[executor.submit(fetch_board_history, code, start)] = code
            for done, future in enumerate(concurrent.futures.as_completed(futures), 1):
                code = futures[future]
                try:
                    records = future.result()
                    db = SessionLocal()
                    try:
                        offset = 0
                        for offset in range(0, len(records), 500):
                            batch = records[offset:offset + 500]
                            statement = insert(models.BoardDaily).values(batch)
                            db.execute(statement.on_duplicate_key_update(**{
                                key: statement.inserted[key] for key in
                                ('open', 'high', 'low', 'close', 'volume', 'amount', 'pct_chg')
                            }))
                        db.commit()
                        total_rows += len(records)
                    except Exception:
                        db.rollback()
                        log.exception('板块 %s 日线写入失败，批次起点 %s', code, offset)
                        raise
                    finally:
                        db.close()
                except NoHistoryError:
                    skipped.append(code)
                except Exception as exc:
                    failures[code] = str(exc)
                    log.warning('板块 %s 历史同步失败: %s', code, exc)
                if progress:
                    progress(done, len(codes))
    finally:
        socket.setdefaulttimeout(previous_timeout)
    return {'boards': len(codes), 'success': len(codes) - len(failures) - len(skipped),
            'failed': len(failures), 'skipped_empty': len(skipped),
            'rows': total_rows, 'failed_codes': list(failures)}
