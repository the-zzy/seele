"""
定时任务定义
"""

import logging
import time
from datetime import datetime

from app import crud, models, schemas
from app.database import SessionLocal
from app.routes.market_sentiment import _persist_market_sentiment
from app.routes.sync import (
    _register_task,
    _run_sync_daily_core,
    _run_sync_indicator_bg,
    _sync_board_daily_em,
    _sync_etf_daily_em,
    _sync_financial_bulk,
    _sync_stock_basic_from_akshare,
    _sync_stock_basic_from_baostock,
    _test_akshare,
    _test_baostock,
)
from app.scheduler import _with_job_log, get_last_trade_date, is_trading_day

logger = logging.getLogger(__name__)


def _skip_non_trading_sector_job(db, log_id: int) -> bool:
    if is_trading_day(datetime.now()):
        return False
    crud.sync_job_log_crud.finish(db, log_id, 'skipped', extra_info='non-trading day')
    db.commit()
    return True


@_with_job_log('sector_levels')
def scheduled_sync_sector_levels(db, log_id: int) -> None:
    """交易日同步三级行业目录、成分股和板块涨跌幅。"""
    if _skip_non_trading_sector_job(db, log_id):
        return
    from app.services.sector_levels import fetch_sector_levels, save_sector_levels

    boards, members = fetch_sector_levels()
    result = save_sector_levels(db, boards, members)
    crud.sync_job_log_crud.finish(
        db, log_id, 'success', success_count=result['boards'],
        total_count=result['boards'], trade_date=get_last_trade_date(),
        extra_info=f'memberships={result["memberships"]}, stocks={result["stocks"]}',
    )
    db.commit()


@_with_job_log('sector_history')
def scheduled_sync_sector_history(db, log_id: int) -> None:
    """交易日增量同步三级行业历史日线。"""
    if _skip_non_trading_sector_job(db, log_id):
        return
    from app.services.sector_history import sync_sector_history

    result = sync_sector_history()
    if result['failed']:
        raise RuntimeError(f'{result["failed"]} 个板块历史日线更新失败: {result["failed_codes"][:10]}')
    crud.sync_job_log_crud.finish(
        db, log_id, 'success', success_count=result['success'],
        skipped_count=result['skipped_empty'], total_count=result['boards'],
        trade_date=get_last_trade_date(), extra_info=f'rows={result["rows"]}',
    )
    db.commit()


@_with_job_log('market_boards')
def scheduled_sync_market_boards(db, log_id: int) -> None:
    """交易日同步概念成分，以及概念和 ETF 历史日线。"""
    if _skip_non_trading_sector_job(db, log_id):
        return
    from app.services.sector_levels import sync_concept_catalog
    from app.services.sector_history import sync_sector_history

    catalog = sync_concept_catalog(db)
    result = sync_sector_history(market=True)
    if result['failed']:
        raise RuntimeError(f'{result["failed"]} 个概念/ETF日线更新失败: {result["failed_codes"][:10]}')
    crud.sync_job_log_crud.finish(
        db, log_id, 'success', success_count=result['success'],
        skipped_count=result['skipped_empty'], total_count=result['boards'],
        trade_date=get_last_trade_date(),
        extra_info=(f'concepts={catalog["boards"]}, memberships={catalog["memberships"]}, '
                    f'rows={result["rows"]}'),
    )
    db.commit()


@_with_job_log('stock_basic')
def scheduled_sync_stock_basic(db, log_id: int) -> None:
    """定时同步股票基础信息"""
    try:
        result = _sync_stock_basic_from_akshare(db)
        source = 'akshare'
        extra = f'source={source}'
    except Exception as exc:
        logger.warning('[SCHEDULER] AkShare 失败，回退 Baostock: %s', exc)
        result = _sync_stock_basic_from_baostock(db)
        source = 'baostock'
        extra = f'source={source}, fallback_reason={str(exc)[:200]}'

    crud.sync_job_log_crud.finish(
        db,
        log_id,
        status='success',
        success_count=result.get('success', 0),
        failed_count=0,
        total_count=result.get('total', 0),
        extra_info=extra,
    )
    db.commit()


def _run_scheduled_sync_daily(db, log_id: int, only_missing: bool = False) -> None:
    """定时同步最近交易日日线数据的实际逻辑"""
    today = datetime.now()
    if not is_trading_day(today):
        logger.info('[SCHEDULER] 今日 %s 非交易日，跳过日线同步', today.strftime('%Y-%m-%d'))
        crud.sync_job_log_crud.finish(
            db, log_id, 'skipped', extra_info='non-trading day'
        )
        db.commit()
        return

    trade_date = get_last_trade_date()

    if not only_missing:
        existing = db.query(models.SyncJobLog).filter(
            models.SyncJobLog.job_type == 'daily',
            models.SyncJobLog.status == 'success',
            models.SyncJobLog.trade_date == trade_date,
        ).first()

        if existing:
            logger.info('[SCHEDULER] 交易日 %s 的日线数据已同步，跳过', trade_date)
            crud.sync_job_log_crud.finish(
                db, log_id, 'skipped', extra_info=f'trade_date={trade_date} already synced'
            )
            db.commit()
            return

    log = crud.sync_job_log_crud.get_by_id(db, log_id)
    if log:
        log.trade_date = trade_date
        db.commit()

    _run_sync_daily_core(db, log_id, trade_date, only_missing=only_missing, rebuild_portfolio=True)


@_with_job_log('daily')
def scheduled_sync_daily(db, log_id: int) -> None:
    """定时同步最近交易日日线数据（全量）"""
    _run_scheduled_sync_daily(db, log_id, only_missing=False)


@_with_job_log('daily_incremental')
def scheduled_sync_daily_incremental(db, log_id: int) -> None:
    """定时增量同步最近交易日缺失的日线数据"""
    _run_scheduled_sync_daily(db, log_id, only_missing=True)


@_with_job_log('financial')
def scheduled_sync_financial(db, log_id: int) -> None:
    """定时同步财务指标"""
    result = _sync_financial_bulk(only_missing=True)

    crud.sync_job_log_crud.finish(
        db,
        log_id,
        status='success',
        success_count=result.get('upserted', 0),
        failed_count=result.get('failed', 0),
        total_count=result.get('total_stocks', 0),
        extra_info='source=akshare_ths',
    )
    db.commit()


@_with_job_log('indicator')
def scheduled_compute_indicators(db, log_id: int) -> None:
    """定时计算日线指标（同步执行，与后台任务行为一致）"""
    import uuid

    today = datetime.now()
    if not is_trading_day(today):
        logger.info('[SCHEDULER] 今日 %s 非交易日，跳过指标计算', today.strftime('%Y-%m-%d'))
        crud.sync_job_log_crud.finish(
            db, log_id, 'skipped', extra_info='non-trading day'
        )
        db.commit()
        return

    trade_date = get_last_trade_date()
    formatted_date = f'{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}'
    trade_date_obj = datetime.strptime(trade_date, '%Y%m%d').date()

    exists = db.query(models.StockDaily).filter(
        models.StockDaily.trade_date == trade_date_obj
    ).first()
    if not exists:
        logger.warning('[SCHEDULER] 交易日期 %s 无日线数据，跳过指标计算', trade_date)
        crud.sync_job_log_crud.finish(
            db, log_id, 'skipped', extra_info=f'no daily data for {trade_date}'
        )
        db.commit()
        return

    existing_indicator = db.query(models.SyncJobLog).filter(
        models.SyncJobLog.job_type == 'indicator',
        models.SyncJobLog.status == 'success',
        models.SyncJobLog.trade_date == trade_date,
    ).first()
    if existing_indicator:
        logger.info('[SCHEDULER] 交易日 %s 的指标已计算，跳过', trade_date)
        crud.sync_job_log_crud.finish(
            db, log_id, 'skipped', extra_info=f'indicator already computed for {trade_date}'
        )
        db.commit()
        return

    log = crud.sync_job_log_crud.get_by_id(db, log_id)
    if log:
        log.trade_date = trade_date
        db.commit()

    task_id = str(uuid.uuid4())
    _register_task(task_id, trade_date, job_type='indicator', log_id=log_id)
    _run_sync_indicator_bg(task_id, formatted_date, log_id, True)
    logger.info('[SCHEDULER] 指标计算完成, task_id=%s, log_id=%s', task_id, log_id)


def _run_scheduled_sync_board_daily(db, log_id: int, only_missing: bool = False) -> None:
    """定时同步板块/ETF日线数据的实际逻辑"""
    trade_date = get_last_trade_date()
    today = datetime.now()
    if not is_trading_day(today):
        logger.info('[SCHEDULER] 今日 %s 非交易日，跳过板块日线同步', today.strftime('%Y-%m-%d'))
        crud.sync_job_log_crud.finish(
            db, log_id, 'skipped', extra_info='non-trading day'
        )
        db.commit()
        return

    if not only_missing:
        existing = db.query(models.SyncJobLog).filter(
            models.SyncJobLog.job_type == 'board_daily',
            models.SyncJobLog.status == 'success',
            models.SyncJobLog.trade_date == trade_date,
        ).first()

        if existing:
            logger.info('[SCHEDULER] 交易日 %s 的板块日线已同步，跳过', trade_date)
            crud.sync_job_log_crud.finish(
                db, log_id, 'skipped', extra_info=f'trade_date={trade_date} already synced'
            )
            db.commit()
            return
    else:
        trade_date_obj = datetime.strptime(trade_date, '%Y%m%d').date()
        existing_records = db.query(models.BoardDaily).filter(
            models.BoardDaily.trade_date == trade_date_obj
        ).count()
        if existing_records > 0:
            logger.info('[SCHEDULER] 交易日 %s 的板块日线已有数据，增量跳过', trade_date)
            crud.sync_job_log_crud.finish(
                db, log_id, 'skipped', extra_info=f'trade_date={trade_date} already has data'
            )
            db.commit()
            return

    log = crud.sync_job_log_crud.get_by_id(db, log_id)
    if log:
        log.trade_date = trade_date
        db.commit()

    board_result = _sync_board_daily_em(start_date=trade_date, end_date=trade_date)
    etf_result = _sync_etf_daily_em(start_date=trade_date, end_date=trade_date)
    total_records = board_result.get('records', 0) + etf_result.get('records', 0)

    crud.sync_job_log_crud.finish(
        db,
        log_id,
        status='success',
        success_count=total_records,
        total_count=board_result.get('total_boards', 0) + etf_result.get('total_etfs', 0),
        trade_date=trade_date,
        extra_info=(
            f'board_records={board_result.get("records",0)}, '
            f'etf_records={etf_result.get("records",0)}, '
            f'only_missing={only_missing}'
        ),
    )
    db.commit()


@_with_job_log('board_daily')
def scheduled_sync_board_daily(db, log_id: int) -> None:
    """定时同步板块/ETF日线数据（全量）"""
    _run_scheduled_sync_board_daily(db, log_id, only_missing=False)


@_with_job_log('board_daily_incremental')
def scheduled_sync_board_daily_incremental(db, log_id: int) -> None:
    """定时增量同步最近交易日缺失的板块/ETF日线数据"""
    _run_scheduled_sync_board_daily(db, log_id, only_missing=True)
