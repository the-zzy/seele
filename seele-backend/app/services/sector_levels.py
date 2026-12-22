"""东方财富三级行业及其成分股同步。"""
import concurrent.futures
import logging
import socket
from datetime import datetime

import requests
from sqlalchemy.dialects.mysql import insert

from app import models

log = logging.getLogger(__name__)
URL = 'https://push2.eastmoney.com/api/qt/clist/get'
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/'}
LEVEL_FILTERS = {1: 'm:90+s:2+f:!50', 2: 'm:90+s:4+f:!50', 3: 'm:90+s:8+f:!50'}


def _fetch(fs, fields='f12,f14,f3'):
    rows = []
    page = 1
    while True:
        response = requests.get(URL, params={
            'pn': page, 'pz': 200, 'po': 1, 'np': 1,
            'ut': 'bd1d9ddb04089700cf9c27f6f7426281',
            'fltt': 2, 'invt': 2, 'fid': 'f3', 'fs': fs, 'fields': fields,
        }, headers=HEADERS, timeout=20)
        response.raise_for_status()
        payload = response.json()
        if payload.get('rc') != 0 or not payload.get('data'):
            raise RuntimeError(f'东方财富板块接口返回异常: {payload.get("rc")}')
        data = payload['data']
        batch = data.get('diff') or []
        rows.extend(batch.values() if isinstance(batch, dict) else batch)
        if not batch or len(rows) >= data['total']:
            return rows
        page += 1


def fetch_sector_levels(progress=None):
    """先拉取全部板块，再并发拉取成分股。失败时不返回不完整快照。"""
    previous_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20)
    try:
        boards = [(level, row) for level, fs in LEVEL_FILTERS.items() for row in _fetch(fs)]
        if progress:
            progress(0, len(boards))
        members = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = {executor.submit(_fetch, f'b:{row["f12"]}+f:!50', 'f12'): (level, row)
                       for level, row in boards}
            for future in concurrent.futures.as_completed(futures):
                level, board = futures[future]
                try:
                    members[(level, board['f12'])] = [str(item['f12']) for item in future.result()]
                except Exception:
                    log.exception('板块成分同步失败: %s', board['f12'])
                    raise
                if progress:
                    progress(len(members), len(boards))
        return boards, members
    finally:
        socket.setdefaulttimeout(previous_timeout)


def save_sector_levels(db, boards, members):
    """原子替换整套分类；涨跌幅和分类来自同一次抓取。"""
    rows = []
    now = datetime.now()
    for level, board in boards:
        pct = board.get('f3')
        pct = float(pct) if isinstance(pct, (int, float)) else None
        for symbol in members[(level, board['f12'])]:
            rows.append(dict(symbol=symbol, level=level, board_code=board['f12'],
                             board_name=board['f14'], change_pct=pct, quoted_at=now))
    if not rows:
        raise ValueError('板块成分为空，拒绝覆盖旧数据')
    offset = 0
    try:
        board_rows = [dict(code=board['f12'], name=board['f14'], category=f'industry_l{level}',
                           source=f'eastmoney_level_{level}') for level, board in boards]
        board_insert = insert(models.BoardInfo).values(board_rows)
        db.execute(board_insert.on_duplicate_key_update(
            name=board_insert.inserted.name,
            category=board_insert.inserted.category,
            source=board_insert.inserted.source,
        ))
        db.query(models.StockSectorLevel).delete(synchronize_session=False)
        for offset in range(0, len(rows), 500):
            db.execute(insert(models.StockSectorLevel), rows[offset:offset + 500])
        db.commit()
    except Exception:
        db.rollback()
        log.exception('三级行业写入失败，批次起点 %s', offset)
        raise
    return {'boards': len(boards), 'memberships': len(rows), 'stocks': len({r['symbol'] for r in rows})}


def levels_for_symbols(db, symbols):
    result = {symbol: [] for symbol in symbols}
    if symbols:
        for row in db.query(models.StockSectorLevel).filter(models.StockSectorLevel.symbol.in_(symbols)).order_by(models.StockSectorLevel.level).all():
            result[row.symbol].append({'level': row.level, 'code': row.board_code,
                                       'name': row.board_name, 'change_pct': float(row.change_pct) if row.change_pct is not None else None,
                                       'quoted_at': row.quoted_at.isoformat() if row.quoted_at else None})
    return result


def sync_concept_catalog(db, progress=None):
    """同步东方财富概念板块列表和当前成分；保留原同花顺概念数据。"""
    previous_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20)
    try:
        boards = _fetch('m:90+t:3+f:!50')
        if len(boards) < 300:
            raise ValueError(f'概念板块仅返回 {len(boards)} 个，拒绝覆盖')
        members = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = {executor.submit(_fetch, f'b:{board["f12"]}+f:!50', 'f12,f14'): board
                       for board in boards}
            for done, future in enumerate(concurrent.futures.as_completed(futures), 1):
                board = futures[future]
                members[board['f12']] = future.result()
                if progress:
                    progress(done, len(boards))
    finally:
        socket.setdefaulttimeout(previous_timeout)

    codes = [board['f12'] for board in boards]
    board_rows = [dict(code=board['f12'], name=board['f14'], category='concept', source='em')
                  for board in boards]
    constituent_rows = [dict(board_code=board['f12'], constituent_symbol=str(stock['f12']),
                             name=stock.get('f14'), update_date=datetime.now().date())
                        for board in boards for stock in members[board['f12']]]
    if len(constituent_rows) < 10000:
        raise ValueError(f'概念成分仅 {len(constituent_rows)} 条，拒绝覆盖')
    offset = 0
    try:
        stmt = insert(models.BoardInfo).values(board_rows)
        db.execute(stmt.on_duplicate_key_update(name=stmt.inserted.name,
                                                 category=stmt.inserted.category,
                                                 source=stmt.inserted.source))
        db.query(models.BoardConstituent).filter(models.BoardConstituent.board_code.in_(codes)).delete(synchronize_session=False)
        for offset in range(0, len(constituent_rows), 500):
            db.execute(insert(models.BoardConstituent), constituent_rows[offset:offset + 500])
        db.commit()
    except Exception:
        db.rollback()
        log.exception('概念板块入库失败，批次起点 %s', offset)
        raise
    return {'boards': len(boards), 'memberships': len(constituent_rows)}
