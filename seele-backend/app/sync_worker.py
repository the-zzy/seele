"""
同步任务子进程工作模块

与主路由模块完全隔离，确保 ProcessPoolExecutor 子进程启动时不触发
FastAPI 路由注册、数据库引擎创建等副作用。

每个子进程函数都是自包含的（import 在函数内部），可独立被 pickle 序列化。
"""

import logging
import socket
import threading

logger = logging.getLogger(__name__)


def _fetch_akshare_batch(symbols: list, trade_date: str, preclose_map: dict) -> tuple:
    """子进程：批量获取 akshare 数据。返回 (records, skipped, failed)"""
    import akshare as ak
    import pandas as pd
    from datetime import datetime

    target_dt = datetime.strptime(trade_date, '%Y%m%d')
    target_date_obj = target_dt.date()

    records = []
    skipped = []
    failed = []

    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(15)
    try:
        for symbol in symbols:
            prefix = 'sh' if symbol.startswith('6') else 'sz'
            ak_symbol = f'{prefix}{symbol}'
            try:
                df = ak.stock_zh_a_daily(symbol=ak_symbol, start_date=trade_date, end_date=trade_date, adjust='qfq')
            except Exception as e:
                failed.append({'symbol': symbol, 'reason': str(e)})
                continue

            if df.empty:
                skipped.append(symbol)
                continue

            target_rows = df[df['date'] == target_date_obj]
            if target_rows.empty:
                skipped.append(symbol)
                continue

            row = target_rows.iloc[-1]
            close = row['close']
            if not pd.notna(close) or float(close) == 0:
                skipped.append(symbol)
                continue

            preclose = preclose_map.get(symbol)
            pct_chg = None
            if preclose is not None:
                pct_chg = round((float(close) - preclose) / preclose * 100, 4)

            high = row['high']
            low = row['low']

            record = {
                'trade_date': target_date_obj,
                'symbol': symbol,
                'open': float(row['open']) if pd.notna(row['open']) else None,
                'high': float(high) if pd.notna(high) else None,
                'low': float(low) if pd.notna(low) else None,
                'close': float(close),
                'volume': int(float(row['volume'])) if pd.notna(row['volume']) else None,
                'amount': float(row['amount']) if pd.notna(row['amount']) else None,
                'amplitude': round((float(high) - float(low)) / preclose * 100, 4) if preclose and high is not None and low is not None else 0.0,
                'pct_chg': pct_chg,
                'price_change': round(float(close) - preclose, 4) if preclose else 0.0,
                'turnover': float(row['turnover']) * 100 if pd.notna(row['turnover']) else None,
            }
            records.append(record)
    finally:
        socket.setdefaulttimeout(old_timeout)

    return records, skipped, failed


def _fetch_baostock_chunk(
    symbols: list,
    trade_date: str,
    chunk_threads: int = 5,
    per_request_timeout: float = 8.0,
    retry_timeout: float = 12.0,
    retry_attempts: int = 1,
    request_delay: float = 0.15,
) -> tuple:
    """子进程：单 session 内多线程并发拉取 baostock。

    每个 chunk 只登录一次 baostock，chunk 内用 ThreadPoolExecutor 并发查询多只股，
    提交任务时带随机抖动，单只超时后重试一次。返回 (records, skipped, failed)
    """
    import concurrent.futures
    import random
    import time
    import baostock as bs
    import socket

    date_fmt = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}" if len(trade_date) == 8 else trade_date

    records = []
    skipped = []
    failed = []

    # baostock 客户端内部使用全局单例 socket（context.default_socket）收发数据且无锁，
    # 多线程并发 query_history_k_data_plus 会串数据（实测可复现：A 股查询收到 B 股行情），
    # 因此本 chunk 内所有查询必须串行化，并对返回 code 做一致性校验。
    _query_lock = threading.Lock()

    def _login(timeout: float = 10.0) -> tuple[bool, str]:
        old = socket.getdefaulttimeout()
        socket.setdefaulttimeout(timeout)
        te = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            ft = te.submit(bs.login)
            try:
                lg = ft.result(timeout=timeout)
                return lg.error_code == '0', lg.error_msg
            except concurrent.futures.TimeoutError:
                return False, 'baostock login timeout'
        finally:
            te.shutdown(wait=False)
            socket.setdefaulttimeout(old)

    def _fetch_one(symbol: str) -> tuple:
        """单只股票查询一次，返回 (record, skip_symbol, fail_dict)。不处理重试。"""
        if symbol.startswith('6'):
            prefix = 'sh'
        elif symbol.startswith(('0', '2', '3')):
            prefix = 'sz'
        else:
            prefix = 'bj'
        code = f'{prefix}.{symbol}'

        # 串行执行查询与读取：全局单例 socket 并发会串数据（张冠李戴）
        with _query_lock:
            rs = bs.query_history_k_data_plus(
                code,
                'date,code,open,high,low,close,preclose,volume,amount,turn,pctChg',
                start_date=date_fmt, end_date=date_fmt,
                frequency='d', adjustflag='2',
            )
            if rs.error_code != '0':
                return None, None, {'symbol': symbol, 'reason': rs.error_msg}

            rows = []
            count = 0
            while (rs.error_code == '0') and rs.next():
                rows.append(rs.get_row_data())
                count += 1
                if count >= 10:
                    break
        if not rows:
            return None, symbol, None

        row = rows[0]
        if row[1] != code:
            # 返回的 code 与查询代码不一致（并发串数据/服务端异常），标记失败走重试/akshare 兜底
            return None, None, {'symbol': symbol, 'reason': f'code mismatch: got {row[1]} for {code}'}
        if not row[5] or float(row[5]) == 0:
            return None, symbol, None

        preclose = float(row[6]) if row[6] else 0
        close = float(row[5])
        high = float(row[3]) if row[3] else None
        low = float(row[4]) if row[4] else None

        record = {
            'trade_date': row[0],
            'symbol': symbol,
            'open': float(row[2]) if row[2] else None,
            'high': high,
            'low': low,
            'close': close,
            'volume': int(float(row[7])) if row[7] else None,
            'amount': float(row[8]) if row[8] else None,
            'amplitude': round((high - low) / preclose * 100, 4) if preclose and high is not None and low is not None else 0.0,
            'pct_chg': float(row[10]) if row[10] else None,
            'price_change': round(close - preclose, 4) if preclose else 0.0,
            'turnover': float(row[9]) if row[9] else None,
        }
        return record, None, None

    def _run_batch(batch_symbols: list, timeout: float) -> dict:
        """并发跑一批股票，返回 symbol -> (record, skip, fail)"""
        old = socket.getdefaulttimeout()
        socket.setdefaulttimeout(timeout + 1)
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=chunk_threads)
        try:
            results: dict = {}
            futures = {}
            for symbol in batch_symbols:
                futures[executor.submit(_fetch_one, symbol)] = symbol
                if request_delay:
                    time.sleep(random.uniform(0, request_delay))
            for future in concurrent.futures.as_completed(futures):
                symbol = futures[future]
                try:
                    results[symbol] = future.result(timeout=timeout + 5)
                except concurrent.futures.TimeoutError:
                    results[symbol] = (None, None, {'symbol': symbol, 'reason': f'timeout ({timeout}s)'})
                except Exception as exc:
                    results[symbol] = (None, None, {'symbol': symbol, 'reason': str(exc)})
            return results
        finally:
            executor.shutdown(wait=False)
            socket.setdefaulttimeout(old)

    def _consume_result(record, skip, fail):
        if record:
            records.append(record)
        elif skip:
            skipped.append(skip)
        elif fail:
            failed.append(fail)

    start = time.monotonic()
    try:
        ok, msg = _login()
        if not ok:
            return [], [], [{'symbol': s, 'reason': f'Baostock login failed: {msg}'} for s in symbols]

        first_results = _run_batch(symbols, per_request_timeout)

        retry_symbols = []
        need_relogin = False
        for symbol in symbols:
            record, skip, fail = first_results[symbol]
            if record or skip:
                _consume_result(record, skip, fail)
                continue
            reason = (fail.get('reason') or '').lower() if fail else ''
            if '用户未登录' in reason or '用户未登陆' in reason:
                need_relogin = True
                retry_symbols.append(symbol)
            elif 'timeout' in reason or 'socket.timeout' in reason or 'code mismatch' in reason:
                # code mismatch 是并发串数据，重试一次通常即恢复
                retry_symbols.append(symbol)
            else:
                _consume_result(record, skip, fail)

        if retry_attempts > 0 and retry_symbols:
            if need_relogin:
                try:
                    bs.logout()
                except Exception:
                    pass
                _login()
            retry_results = _run_batch(retry_symbols, retry_timeout)
            for symbol in retry_symbols:
                record, skip, fail = retry_results[symbol]
                _consume_result(record, skip, fail)
    finally:
        try:
            bs.logout()
        except Exception:
            pass

    elapsed = time.monotonic() - start
    logger.info(
        '[BS_CHUNK] trade_date=%s symbols=%d records=%d skipped=%d failed=%d elapsed=%.2fs',
        trade_date, len(symbols), len(records), len(skipped), len(failed), elapsed
    )
    return records, skipped, failed


def _fetch_akshare_single(symbol: str, trade_date: str, preclose_map: dict) -> tuple:
    """单只股 akshare 回退获取。返回 (records列表, skipped列表, failed列表)"""
    import akshare as ak
    import pandas as pd
    from datetime import datetime

    target_dt = datetime.strptime(trade_date, '%Y%m%d')
    target_date_obj = target_dt.date()

    prefix = 'sh' if symbol.startswith('6') else 'sz'
    ak_symbol = f'{prefix}{symbol}'

    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(15)
    try:
        df = ak.stock_zh_a_daily(symbol=ak_symbol, start_date=trade_date, end_date=trade_date, adjust='qfq')
    except Exception as e:
        return [], [], [{'symbol': symbol, 'reason': f'akshare fallback: {e}'}]
    finally:
        socket.setdefaulttimeout(old_timeout)

    if df.empty:
        return [], [symbol], []

    target_rows = df[df['date'] == target_date_obj]
    if target_rows.empty:
        return [], [symbol], []

    row = target_rows.iloc[-1]
    close = row['close']
    if not pd.notna(close) or float(close) == 0:
        return [], [symbol], []

    preclose = preclose_map.get(symbol)
    pct_chg = None
    if preclose is not None:
        pct_chg = round((float(close) - preclose) / preclose * 100, 4)

    high = row['high']
    low = row['low']

    record = {
        'trade_date': target_date_obj,
        'symbol': symbol,
        'open': float(row['open']) if pd.notna(row['open']) else None,
        'high': float(high) if pd.notna(high) else None,
        'low': float(low) if pd.notna(low) else None,
        'close': float(close),
        'volume': int(float(row['volume'])) if pd.notna(row['volume']) else None,
        'amount': float(row['amount']) if pd.notna(row['amount']) else None,
        'amplitude': round((float(high) - float(low)) / preclose * 100, 4) if preclose and high is not None and low is not None else 0.0,
        'pct_chg': pct_chg,
        'price_change': round(close - preclose, 4) if preclose else 0.0,
        'turnover': float(row['turnover']) * 100 if pd.notna(row['turnover']) else None,
    }
    return [record], [], []
