"""
月度池指标回填流水线
====================

背景（2026-09-20，用户需求「把回测需要的指标落库，只算每月满足条件的那几百只」）
--------------------------------------------------------------------------------
回测引擎（`tmp/v14_engine.py` / `tmp/v14_run.py`）真正需要的派生指标只有
`ma5 / ma10 / ma20 / turnover_ma5`（其余 `open/high/low/close/amount/pct_chg/turnover`
都在 `stock_daily`），但现状有三个问题：

1. `stock_daily_indicator` 2020~2025 一行都没有（只有 2026-04-28 起的约 51 万行）；
2. 已有行的 `ma*` 用**除权前价格**计算，与 `stock_daily.close` 不同源 ——
   样本 000921 两者比值恒为 1.0482（见 `docs/data-indicator-basis-mismatch.md`）；
3. 全市场 5000+ 只股票里，回测真正用到的只是「每月满足 L1 条件的几百只」
   （2020~2026 全期并集仅 893 只）。

本模块一次解决这三件事：

- :func:`build_monthly_pool` 按 `docs/strategy-v3.md` §2 口径算出每月快照名单；
- :func:`save_monthly_pool` 落 `stock_pool_monthly`，回测可直接 JOIN，不必再读 CSV；
- :func:`run_backfill` 只对名单**并集**从 `stock_daily` 同源自算指标，多线程 upsert 进
  `stock_daily_indicator`；
- :func:`verify_parity` 用独立 SQL 窗口函数复核「库值 == 同源滚动均值」。

口径细节
--------
- 均线 = **位置窗口**滚动均值，与回测引擎 `ma(cl, i, n)` 及 SQL
  `ROWS BETWEEN n-1 PRECEDING AND CURRENT ROW` 完全一致；窗口不足 N 根返回 NULL。
  刻意**不用** `app/routes/stock_indicator._build_indicator_for_symbol` 的做法
  （它先把 None 过滤掉再取前 N 个，等于压缩窗口，与引擎不一致）。
- 数值保留 4 位小数（表定义 `decimal(18,4)`）。既有全市场行是 2 位，重算后为 4 位，
  与回测引擎 float 结果差 < 1e-4，不会因舍入翻转 `ma5>ma10>ma20` 判定。
- `chg_5d / chg_10d` 沿用线上 `app/routes/stock_indicator.py` 的 5 根 / 10 根 K 线口径。
- MACD/RSI/KDJ/BOLL/ADX 不在回测需要范围内，本管线不写（已存在的老值保持不动）。
"""

from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import bindparam, func, text
from sqlalchemy.orm import Session

from app import models
from app.crud import stock_daily_indicator_crud
from app.database import SessionLocal

logger = logging.getLogger(__name__)

# ==================== L1 月度池口径（docs/strategy-v3.md §2）====================

POOL_MARKET = '主板'
POOL_MIN_TURNOVER = 2.0        # 快照日换手率下限(%)，严格大于
POOL_MIN_EST_CAP_YI = 200.0    # 快照日估算流通市值下限(亿元)，严格大于
EST_CAP_DIVISOR = 100000000.0  # amount(元) * 100 / turnover(%) / 1e8 = 流通市值(亿元)

# ==================== 指标口径 ====================

MA_PERIODS: Tuple[int, ...] = (5, 10, 20, 30, 60)

#: 回测所需的「core」指标字段（不含 MACD/RSI/KDJ/BOLL/ADX）
CORE_INDICATOR_FIELDS: Tuple[str, ...] = (
    'ma5', 'ma10', 'ma20', 'ma30', 'ma60',
    'vol_ma5', 'vol_ma10', 'amount_ma5', 'amount_ma10',
    'turnover_ma5', 'turnover_ma10',
    'chg_5d', 'chg_10d',
)

INT_FIELDS = frozenset({'vol_ma5', 'vol_ma10', 'amount_ma5', 'amount_ma10'})

INDICATOR_ROUND = 4            # decimal(18,4)
CHG_SHORT_BARS = 4             # chg_5d = 5 根 K 线（今日 vs 4 根前）
CHG_LONG_BARS = 9              # chg_10d = 10 根 K 线

DEFAULT_WARMUP_MONTHS = 2      # 窗口起点前的预热月数，供 MA20/MA30/MA60 使用
DEFAULT_WORKERS = 8
DEFAULT_SYMBOL_BATCH = 16
WRITE_CHUNK_SIZE = 500

#: 一致性校验的默认容差（表列是 decimal(18,4)，留一点舍入余量）
DEFAULT_TOLERANCE = 0.001


# ==================== 工具函数 ====================

def _month_start(d: date) -> date:
    return d.replace(day=1)


def _shift_months(d: date, months: int) -> date:
    """把日期所在月的 1 号整体平移 months 个月（保留 1 号）。"""
    index = d.year * 12 + (d.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def _parse_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).replace('/', '-')[:10], '%Y-%m-%d').date()


def _round_num(value, digits: int = INDICATOR_ROUND):
    """转原生 Python float 并四舍五入；None / NaN / inf → None。"""
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return round(num, digits)


def _to_int(value):
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return int(round(num))


def _float_series(values: Sequence) -> List[float]:
    """把可能含 None / Decimal 的序列转成 float 列表（None → nan，保持位置不变）。"""
    out: List[float] = []
    for v in values:
        if v is None:
            out.append(float('nan'))
            continue
        try:
            num = float(v)
        except (TypeError, ValueError):
            num = float('nan')
        out.append(num if math.isfinite(num) else float('nan'))
    return out


# ==================== 1. 月度池名单 ====================

def build_monthly_pool(db: Session, start: date, end: date) -> List[dict]:
    """按 L1 口径算出 [start, end] 内每个月的快照成员。

    快照日取每月第一个交易日，由 `stock_daily` 自身推导（`trade_calendar` 只覆盖
    2024 起，回看 2020~2023 会得到空快照）。

    Returns:
        list[dict]，键：ym / snap_date / symbol / name / close / turnover / amount / est_cap_yi
    """
    start = _parse_date(start)
    end = _parse_date(end)

    # 快照日 = 每月第一个交易日。不要写成 GROUP BY date_format(trade_date,'%Y-%m')：
    # 那会在 750 万行的 stock_daily 上做全表扫描（实测 3 个月就要 20s）。
    # 先用 trade_date 索引拿到区间内所有交易日（约 1600 行），再在 Python 里按月取首个。
    date_rows = (
        db.query(models.StockDaily.trade_date)
        .filter(
            models.StockDaily.trade_date >= start,
            models.StockDaily.trade_date <= end,
        )
        .distinct()
        .order_by(models.StockDaily.trade_date.asc())
        .all()
    )
    snap_by_date: Dict[date, str] = {}
    for (trade_date,) in date_rows:
        trade_date = _parse_date(trade_date)
        snap_by_date.setdefault(trade_date.strftime('%Y-%m'), trade_date)
    if not snap_by_date:
        return []
    # 每月第一个交易日 → 该月
    ym_by_snap: Dict[date, str] = {v: k for k, v in snap_by_date.items()}
    snap_dates = sorted(ym_by_snap)

    est_cap = (
        models.StockDaily.amount * 100.0 / models.StockDaily.turnover / EST_CAP_DIVISOR
    )

    rows = (
        db.query(
            models.StockDaily.trade_date,
            models.StockDaily.symbol,
            models.StockBasic.name,
            models.StockDaily.close,
            models.StockDaily.turnover,
            models.StockDaily.amount,
            est_cap.label('est_cap_yi'),
        )
        .join(models.StockBasic, models.StockBasic.symbol == models.StockDaily.symbol)
        .filter(
            models.StockDaily.trade_date.in_(snap_dates),
            models.StockBasic.market == POOL_MARKET,
            ~models.StockBasic.name.like('%ST%'),
            ~models.StockBasic.name.like('%ＳＴ%'),
            ~models.StockBasic.name.like('%退%'),
            models.StockDaily.turnover > POOL_MIN_TURNOVER,
            est_cap > POOL_MIN_EST_CAP_YI,
        )
        .order_by(models.StockDaily.trade_date.asc(), models.StockDaily.symbol.asc())
        .all()
    )

    return [
        {
            'ym': ym_by_snap[_parse_date(r[0])],
            'snap_date': _parse_date(r[0]),
            'symbol': r[1],
            'name': r[2],
            'close': _round_num(r[3], 4),
            'turnover': _round_num(r[4], 4),
            'amount': _round_num(r[5], 4),
            'est_cap_yi': _round_num(r[6], 4),
        }
        for r in rows
    ]


def save_monthly_pool(db: Session, rows: Sequence[dict], chunk_size: int = 1000) -> dict:
    """把月度池成员写入 `stock_pool_monthly`（按 ym 先删后插，保证可重复执行）。"""
    if not rows:
        return {'months': 0, 'rows': 0}

    yms = sorted({r['ym'] for r in rows})
    deleted = (
        db.query(models.StockPoolMonthly)
        .filter(models.StockPoolMonthly.ym.in_(yms))
        .delete(synchronize_session=False)
    )
    db.flush()

    objects = [models.StockPoolMonthly(**r) for r in rows]
    for i in range(0, len(objects), chunk_size):
        db.bulk_save_objects(objects[i:i + chunk_size])
    db.commit()
    logger.info(
        '[POOL] stock_pool_monthly 已刷新：%d 个月 / %d 条（清理旧记录 %d 条）',
        len(yms), len(rows), deleted,
    )
    return {'months': len(yms), 'rows': len(rows), 'deleted': deleted}


def list_pool_symbols(
    db: Session,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> List[str]:
    """读取 [start, end] 月份区间内出现过的池成员代码并集。"""
    q = db.query(models.StockPoolMonthly.symbol).distinct()
    if start is not None:
        q = q.filter(models.StockPoolMonthly.ym >= _parse_date(start).strftime('%Y-%m'))
    if end is not None:
        q = q.filter(models.StockPoolMonthly.ym <= _parse_date(end).strftime('%Y-%m'))
    return sorted(r[0] for r in q.all())


def list_pool_members(db: Session, trade_date: date) -> List[str]:
    """读取某交易日所属月份的池成员（月度固定口径）。"""
    ym = _parse_date(trade_date).strftime('%Y-%m')
    rows = (
        db.query(models.StockPoolMonthly.symbol)
        .filter(models.StockPoolMonthly.ym == ym)
        .order_by(models.StockPoolMonthly.symbol.asc())
        .all()
    )
    return [r[0] for r in rows]


def pool_calendar(db: Session, start: Optional[date] = None, end: Optional[date] = None) -> List[dict]:
    """返回月份级别的池子概览：ym / snap_date / 成员数。"""
    q = db.query(
        models.StockPoolMonthly.ym,
        func.min(models.StockPoolMonthly.snap_date).label('snap_date'),
        func.count(models.StockPoolMonthly.id).label('members'),
    ).group_by(models.StockPoolMonthly.ym).order_by(models.StockPoolMonthly.ym.asc())
    if start is not None:
        q = q.filter(models.StockPoolMonthly.ym >= _parse_date(start).strftime('%Y-%m'))
    if end is not None:
        q = q.filter(models.StockPoolMonthly.ym <= _parse_date(end).strftime('%Y-%m'))
    return [
        {'ym': r[0], 'snap_date': _parse_date(r[1]), 'members': int(r[2])}
        for r in q.all()
    ]


# ==================== 2. 指标计算（与 stock_daily.close 同源）====================

def compute_indicator_rows(symbol: str, rows: Sequence[Sequence]) -> List[dict]:
    """为单只股票计算 core 指标。

    Args:
        symbol: 股票代码
        rows: 按 trade_date **升序**排列的
              `(trade_date, close, volume, amount, turnover)` 序列

    Returns:
        list[dict]，每条含 `symbol` / `trade_date` + :data:`CORE_INDICATOR_FIELDS`，
        全部为原生 Python 类型（numpy 类型不入库，见 AGENTS.md 数据规范）。
    """
    if not rows:
        return []

    import pandas as pd

    dates = [r[0] for r in rows]
    close = pd.Series(_float_series([r[1] for r in rows]), dtype='float64')
    volume = pd.Series(_float_series([r[2] for r in rows]), dtype='float64')
    amount = pd.Series(_float_series([r[3] for r in rows]), dtype='float64')
    turnover = pd.Series(_float_series([r[4] for r in rows]), dtype='float64')

    series = {}
    for period in MA_PERIODS:
        series[f'ma{period}'] = close.rolling(period).mean()
    series['vol_ma5'] = volume.rolling(5).mean()
    series['vol_ma10'] = volume.rolling(10).mean()
    series['amount_ma5'] = amount.rolling(5).mean()
    series['amount_ma10'] = amount.rolling(10).mean()
    series['turnover_ma5'] = turnover.rolling(5).mean()
    series['turnover_ma10'] = turnover.rolling(10).mean()
    # 与 app/routes/stock_indicator.py 一致：5 根 / 10 根 K 线口径
    base5 = close.shift(CHG_SHORT_BARS)
    base10 = close.shift(CHG_LONG_BARS)
    series['chg_5d'] = (close - base5) / base5 * 100
    series['chg_10d'] = (close - base10) / base10 * 100

    arrays = {k: v.to_numpy(dtype='float64', na_value=float('nan')) for k, v in series.items()}

    records: List[dict] = []
    for i, trade_date in enumerate(dates):
        record: Dict[str, object] = {'symbol': symbol, 'trade_date': trade_date}
        for field, arr in arrays.items():
            value = arr[i]
            record[field] = _to_int(value) if field in INT_FIELDS else _round_num(value)
        records.append(record)
    return records


def _load_daily(
    db: Session,
    symbols: Sequence[str],
    start: date,
    end: date,
) -> Dict[str, List[Tuple]]:
    """按股票分组读取日线（升序），字段只取算指标需要的 5 列。"""
    if not symbols:
        return {}
    rows = (
        db.query(
            models.StockDaily.symbol,
            models.StockDaily.trade_date,
            models.StockDaily.close,
            models.StockDaily.volume,
            models.StockDaily.amount,
            models.StockDaily.turnover,
        )
        .filter(
            models.StockDaily.symbol.in_(list(symbols)),
            models.StockDaily.trade_date >= start,
            models.StockDaily.trade_date <= end,
        )
        .order_by(models.StockDaily.symbol.asc(), models.StockDaily.trade_date.asc())
        .all()
    )
    grouped: Dict[str, List[Tuple]] = {}
    for r in rows:
        grouped.setdefault(r[0], []).append(
            (_parse_date(r[1]), r[2], r[3], r[4], r[5])
        )
    return grouped


def _filter_incomplete(
    db: Session,
    symbols: Sequence[str],
    start: date,
    end: date,
) -> List[str]:
    """--resume 用：只保留指标行数 < 日线行数的股票。

    注意：这是**覆盖度**判断而非口径判断。若某段区间在旧口径下已写满，
    `--resume` 会跳过它（旧口径值保持不动）——要强制重算就不要带 `--resume`。
    """
    if not symbols:
        return []
    symbols = list(symbols)
    expected = dict(
        db.query(models.StockDaily.symbol, func.count(models.StockDaily.id))
        .filter(
            models.StockDaily.symbol.in_(symbols),
            models.StockDaily.trade_date >= start,
            models.StockDaily.trade_date <= end,
        )
        .group_by(models.StockDaily.symbol)
        .all()
    )
    have = dict(
        db.query(models.StockDailyIndicator.symbol, func.count(models.StockDailyIndicator.id))
        .filter(
            models.StockDailyIndicator.symbol.in_(symbols),
            models.StockDailyIndicator.trade_date >= start,
            models.StockDailyIndicator.trade_date <= end,
        )
        .group_by(models.StockDailyIndicator.symbol)
        .all()
    )
    return [
        s for s in symbols
        if expected.get(s, 0) > 0 and have.get(s, 0) < expected[s]
    ]


def _write_records(db: Session, records: Sequence[dict], chunk_size: int = WRITE_CHUNK_SIZE) -> dict:
    """分批 upsert（每批单独提交，避免单批失败回滚掉整段）。"""
    written = 0
    failed = 0
    for i in range(0, len(records), chunk_size):
        part = list(records[i:i + chunk_size])
        result = stock_daily_indicator_crud.create_or_update_batch(db, part, batch_size=chunk_size)
        db.commit()
        written += result['success']
        failed += result['failed']
    return {'written': written, 'failed': failed}


def _process_symbol_batch(
    symbols: Sequence[str],
    start: date,
    end: date,
    resume: bool,
) -> dict:
    """线程 worker：读日线 → 算指标 → upsert（自带独立 Session）。"""
    db = SessionLocal()
    try:
        todo = list(symbols)
        skipped = 0
        if resume:
            todo = _filter_incomplete(db, todo, start, end)
            skipped = len(symbols) - len(todo)
        if not todo:
            return {'symbols': 0, 'skipped': skipped, 'rows': 0, 'failed': 0, 'symbol_done': list(symbols)}

        grouped = _load_daily(db, todo, start, end)
        records: List[dict] = []
        processed: List[str] = []
        for symbol in todo:
            rows = grouped.get(symbol) or []
            if not rows:
                continue
            records.extend(compute_indicator_rows(symbol, rows))
            processed.append(symbol)

        result = _write_records(db, records) if records else {'written': 0, 'failed': 0}
        return {
            'symbols': len(processed),
            'skipped': skipped,
            'rows': result['written'],
            'failed': result['failed'],
            'symbol_done': list(symbols),
        }
    finally:
        db.close()


# ==================== 3. 编排入口 ====================

def run_backfill(
    start: date,
    end: Optional[date] = None,
    warmup_months: int = DEFAULT_WARMUP_MONTHS,
    workers: int = DEFAULT_WORKERS,
    symbol_batch: int = DEFAULT_SYMBOL_BATCH,
    resume: bool = False,
    build_pool: bool = True,
    symbols: Optional[Sequence[str]] = None,
    on_progress: Optional[Callable[[int, int, dict], None]] = None,
) -> dict:
    """回填「月度池并集」的 core 指标。

    Args:
        start: 起始日期（含）
        end: 结束日期（含），None 表示取 `stock_daily` 最新交易日
        warmup_months: 指标计算窗口向前预热的月数（MA60 需要足够前置数据）
        workers: 线程数
        symbol_batch: 每个线程任务携带的股票数
        resume: 只补「指标行数 < 日线行数」的股票（可断点续跑；会保留旧口径值）
        build_pool: 是否重算并刷新 `stock_pool_monthly`
        symbols: 指定股票范围（冒烟测试用）；None 表示用池子并集
        on_progress: 进度回调 `(done, total, info)`

    Returns:
        统计字典（pool / symbols / rows / failed / elapsed_seconds）
    """
    import time

    started = time.time()
    start = _parse_date(start)

    probe = SessionLocal()
    try:
        if end is None:
            latest = probe.query(func.max(models.StockDaily.trade_date)).scalar()
            if latest is None:
                raise ValueError('stock_daily 无数据')
            end = _parse_date(latest)
        end = _parse_date(end)

        stats: Dict[str, object] = {
            'start': start, 'end': end, 'rows': 0, 'failed': 0,
            'symbols': 0, 'skipped_symbols': 0,
        }

        if build_pool:
            pool_rows = build_monthly_pool(probe, start, end)
            if not pool_rows:
                raise ValueError(f'{start} ~ {end} 没有任何月度池成员，检查数据范围')
            pool_stats = save_monthly_pool(probe, pool_rows)
            stats['pool'] = pool_stats
            logger.info(
                '[BACKFILL] 月度池已刷新：%d 个月 / %d 条成员',
                pool_stats['months'], pool_stats['rows'],
            )

        if symbols is None:
            symbols = list_pool_symbols(probe, start, end)
        symbols = sorted(set(symbols))
        if not symbols:
            raise ValueError('股票列表为空（stock_pool_monthly 可能还没有数据）')
    finally:
        probe.close()

    warmup_start = _shift_months(_month_start(start), -warmup_months)
    batches = [
        symbols[i:i + symbol_batch]
        for i in range(0, len(symbols), symbol_batch)
    ]
    total = len(symbols)
    stats['symbols'] = total
    stats['warmup_start'] = warmup_start

    logger.info(
        '[BACKFILL] 指标回填开始：%d 只股票 / %d 个批次 / %d 线程 / 区间 %s ~ %s（预热自 %s）',
        total, len(batches), workers, start, end, warmup_start,
    )

    done_symbols = 0
    done_batches = 0
    errors: List[str] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        future_map = {
            executor.submit(_process_symbol_batch, batch, warmup_start, end, resume): batch
            for batch in batches
        }
        for future in as_completed(future_map):
            batch = future_map[future]
            done_batches += 1
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001 - 单批失败不影响其它批
                errors.append(f'{batch[0]}~{batch[-1]}: {exc}')
                logger.error('[BACKFILL] 批次 %s~%s 失败: %s', batch[0], batch[-1], exc)
                stats['failed'] = int(stats['failed']) + len(batch)
            else:
                done_symbols += len(result['symbol_done'])
                stats['rows'] = int(stats['rows']) + int(result['rows'])
                stats['failed'] = int(stats['failed']) + int(result['failed'])
                stats['skipped_symbols'] = int(stats['skipped_symbols']) + int(result['skipped'])
            if on_progress:
                on_progress(
                    done_symbols, total,
                    {'batch': done_batches, 'batches': len(batches), 'rows': stats['rows']},
                )

    stats['elapsed_seconds'] = round(time.time() - started, 1)
    if errors:
        stats['errors'] = errors[:10]
    logger.info(
        '[BACKFILL] 完成：%d 只 / %d 行 / 失败 %d / 跳过 %d / 耗时 %.1fs',
        total, stats['rows'], stats['failed'], stats['skipped_symbols'], stats['elapsed_seconds'],
    )
    return stats


# ==================== 4. 口径校验 ====================

_VERIFY_SQL = text("""
SELECT
    t.symbol,
    t.rn,
    t.calc_ma5,  i.ma5           AS db_ma5,
    t.calc_ma10, i.ma10          AS db_ma10,
    t.calc_ma20, i.ma20          AS db_ma20,
    t.calc_ma30, i.ma30          AS db_ma30,
    t.calc_ma60, i.ma60          AS db_ma60,
    t.calc_to5,  i.turnover_ma5  AS db_to5,
    t.calc_to10, i.turnover_ma10 AS db_to10,
    t.calc_chg5, i.chg_5d        AS db_chg5
FROM (
    SELECT
        symbol,
        trade_date,
        ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date) AS rn,
        AVG(close)    OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 4  PRECEDING AND CURRENT ROW) AS calc_ma5,
        AVG(close)    OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 9  PRECEDING AND CURRENT ROW) AS calc_ma10,
        AVG(close)    OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS calc_ma20,
        AVG(close)    OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW) AS calc_ma30,
        AVG(close)    OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS calc_ma60,
        AVG(turnover) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 4  PRECEDING AND CURRENT ROW) AS calc_to5,
        AVG(turnover) OVER (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 9  PRECEDING AND CURRENT ROW) AS calc_to10,
        (close - LAG(close, 4) OVER (PARTITION BY symbol ORDER BY trade_date))
            / LAG(close, 4) OVER (PARTITION BY symbol ORDER BY trade_date) * 100 AS calc_chg5
    FROM stock_daily
    WHERE symbol IN :symbols
      AND trade_date <= :trade_date
) t
LEFT JOIN stock_daily_indicator i
       ON i.symbol = t.symbol AND i.trade_date = t.trade_date
WHERE t.trade_date = :trade_date
ORDER BY t.symbol
""")

#: (校验字段, 计算列在结果行中的下标, 库列下标, 需要的窗口长度)
#: SELECT 列顺序：0=symbol, 1=rn，此后每字段 2 列（calc, db）
_VERIFY_FIELDS: Tuple[Tuple[str, int, int, int], ...] = tuple(
    (name, 2 + 2 * idx, 3 + 2 * idx, window)
    for idx, (name, window) in enumerate((
        ('ma5', 5), ('ma10', 10), ('ma20', 20), ('ma30', 30), ('ma60', 60),
        ('turnover_ma5', 5), ('turnover_ma10', 10), ('chg_5d', 5),
    ))
)


def verify_parity(
    trade_date: date,
    symbols: Optional[Sequence[str]] = None,
    tolerance: float = DEFAULT_TOLERANCE,
    db: Optional[Session] = None,
) -> dict:
    """用独立 SQL 窗口函数复核库内指标与 `stock_daily` 滚动均值是否一致。

    这是**独立口径**的校验：SQL 的 `ROWS BETWEEN n-1 PRECEDING` 与回测引擎的
    `ma(cl, i, n)` 语义相同，但不复用本模块的 Python 计算路径。

    Args:
        trade_date: 校验日
        symbols: 校验范围；None 表示取该日所属月份的池成员，池表为空时退化为
                 当日 stock_daily_indicator 已有的全部代码
        tolerance: 允许的最大绝对差
        db: 复用外部 Session（不传则自建）

    Returns:
        dict：date / symbols / tolerance / fields{字段: {compared, mismatch, max_abs_diff, samples}} / passed
    """
    trade_date = _parse_date(trade_date)
    own_session = db is None
    session = db or SessionLocal()
    try:
        if symbols is None:
            symbols = list_pool_members(session, trade_date)
        if not symbols:
            symbols = [
                r[0] for r in session.query(models.StockDailyIndicator.symbol)
                .filter(models.StockDailyIndicator.trade_date == trade_date)
                .all()
            ]
        symbols = sorted(set(symbols))
        if not symbols:
            return {
                'date': trade_date, 'symbols': 0, 'tolerance': tolerance,
                'fields': {}, 'passed': False,
                'error': '没有可校验的股票（池表与指标表在该日都为空）',
            }

        rows = session.execute(
            _VERIFY_SQL.bindparams(bindparam('symbols', expanding=True)),
            {'symbols': symbols, 'trade_date': trade_date},
        ).fetchall()

        fields: Dict[str, dict] = {
            name: {'compared': 0, 'mismatch': 0, 'missing': 0, 'max_abs_diff': 0.0, 'samples': []}
            for name, _calc_idx, _db_idx, _window in _VERIFY_FIELDS
        }
        compared_total = 0
        for row in rows:
            rn = int(row[1])
            for name, calc_idx, db_idx, window in _VERIFY_FIELDS:
                if rn < window:
                    continue
                calc_value = row[calc_idx]
                if calc_value is None:
                    continue
                bucket = fields[name]
                db_value = row[db_idx]
                if db_value is None:
                    bucket['missing'] += 1
                    continue
                diff = abs(float(db_value) - float(calc_value))
                bucket['compared'] += 1
                compared_total += 1
                if diff > bucket['max_abs_diff']:
                    bucket['max_abs_diff'] = round(diff, 6)
                if diff > tolerance:
                    bucket['mismatch'] += 1
                    if len(bucket['samples']) < 5:
                        bucket['samples'].append({
                            'symbol': row[0],
                            'db': float(db_value),
                            'calc': round(float(calc_value), 6),
                            'diff': round(float(db_value) - float(calc_value), 6),
                        })

        passed = compared_total > 0 and all(
            b['mismatch'] == 0 and b['missing'] == 0 for b in fields.values()
        )
        return {
            'date': trade_date,
            'symbols': len(symbols),
            'rows': len(rows),
            'tolerance': tolerance,
            'fields': fields,
            'passed': passed,
        }
    finally:
        if own_session:
            session.close()
