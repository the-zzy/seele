"""
选股策略路由 — 仅保留主升浪选股（关联日线及指标表）
"""

from datetime import date, datetime
from threading import Lock
from time import monotonic
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_, text
from sqlalchemy.orm import Session

from app import crud, schemas
from app import models
from app.database import get_db
from app.filters import apply_volatility_layer_1_filter
from app.response import list_success, page_success, success
from app.services.mainwave_detector import detect_mainwave_phases, batch_detect_mainwaves
from app.services.volatility_swings import assess_small_swings

router = APIRouter(prefix="/stock/daily", tags=["股票选股策略"])
_layer3_cache = {}
_layer3_lock = Lock()
_LAYER3_CACHE_SECONDS = 300


@router.post("/volatility/layer-3")
def post_volatility_layer_3(query: schemas.VolatilityLayer3Query, db: Session = Depends(get_db)):
    """在完整第一层股票池上计算区间峰谷，排除连续小振幅。"""
    if query.start_date > query.end_date or (query.end_date - query.start_date).days > 366:
        raise HTTPException(status_code=422, detail="观察区间须按日期升序且不超过 366 天")
    key = (query.start_date, query.end_date, query.max_leg_pct, query.consecutive_legs)
    with _layer3_lock:
        cached = _layer3_cache.get(key)
        if cached and cached[0] > monotonic():
            return success(cached[1])

        basics = apply_volatility_layer_1_filter(
            db.query(models.StockBasic.symbol)
        ).order_by(models.StockBasic.symbol).all()
        symbols = [row[0] for row in basics]

        # 只汇总第一层可能包含的 00/60 代码，避免对其他市场股票做 GROUP_CONCAT。
        # COALESCE 保留无效收盘价的位置，避免改变 7 日拟合窗口。
        db.execute(text("SET SESSION group_concat_max_len = 16384"))
        packed_closes = func.group_concat(text(
            "COALESCE(CAST(stock_daily.close AS CHAR), 'x') "
            "ORDER BY stock_daily.trade_date SEPARATOR ','"
        ))
        rows = (db.query(models.StockDaily.symbol, packed_closes)
                .filter(models.StockDaily.trade_date >= query.start_date,
                        models.StockDaily.trade_date <= query.end_date,
                        or_(models.StockDaily.symbol.like("00%"),
                            models.StockDaily.symbol.like("60%")))
                .group_by(models.StockDaily.symbol).all())
        closes_by_symbol = {symbol: packed for symbol, packed in rows}

        counts = {"passed": 0, "excluded": 0, "declining": 0, "insufficient": 0}
        passed_symbols = []
        for symbol in symbols:
            packed = closes_by_symbol.get(symbol)
            if packed and len(packed) >= 16384:
                raise HTTPException(status_code=500, detail="区间日线汇总超出长度限制")
            bars = [(index, None if value == "x" else float(value))
                    for index, value in enumerate(packed.split(","))] if packed else []
            status = assess_small_swings(bars, query.max_leg_pct,
                                         query.consecutive_legs)["status"]
            counts[status] += 1
            if status == "passed":
                passed_symbols.append(symbol)
        payload = {"passed_symbols": passed_symbols, "counts": counts,
                   "universe_total": len(symbols), "start_date": str(query.start_date),
                   "end_date": str(query.end_date), "max_leg_pct": query.max_leg_pct,
                   "consecutive_legs": query.consecutive_legs}
        _layer3_cache[key] = (monotonic() + _LAYER3_CACHE_SECONDS, payload)
        if len(_layer3_cache) > 8:
            oldest = min(_layer3_cache, key=lambda item: _layer3_cache[item][0])
            del _layer3_cache[oldest]
        return success(payload)


@router.post("/volatility/universe")
def post_volatility_universe(
    query: schemas.VolatilityUniverseQuery,
    db: Session = Depends(get_db),
):
    """波动策略 6.1：完整第一层股票范围，附指定交易日日线。"""
    if query.trade_date:
        try:
            trade_date = date.fromisoformat(query.trade_date)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="trade_date 必须为 YYYY-MM-DD") from exc
    else:
        trade_date = db.query(func.max(models.StockDaily.trade_date)).scalar()
    if trade_date is None:
        return page_success([], 0, query.page_num, query.page_size, trade_date=None)

    daily_join = and_(
        models.StockDaily.symbol == models.StockBasic.symbol,
        models.StockDaily.trade_date == trade_date,
    )
    base = apply_volatility_layer_1_filter(db.query(models.StockBasic))
    if query.symbols is not None:
        base = base.filter(models.StockBasic.symbol.in_(query.symbols))
    if query.symbol:
        term = f"%{query.symbol.strip()}%"
        base = base.filter(or_(models.StockBasic.symbol.like(term),
                               models.StockBasic.name.like(term)))
    total = base.count()
    rows_query = base.outerjoin(models.StockDaily, daily_join).with_entities(
        models.StockBasic, models.StockDaily
    )
    sort_columns = {
        "symbol": models.StockBasic.symbol,
        "name": models.StockBasic.name,
        "tradeDate": models.StockDaily.trade_date,
        "open": models.StockDaily.open,
        "high": models.StockDaily.high,
        "low": models.StockDaily.low,
        "close": models.StockDaily.close,
        "priceChange": models.StockDaily.price_change,
        "pctChg": models.StockDaily.pct_chg,
        "amplitude": models.StockDaily.amplitude,
        "volume": models.StockDaily.volume,
        "amount": models.StockDaily.amount,
        "turnover": models.StockDaily.turnover,
    }
    sort_column = sort_columns.get(query.sort_field or "symbol", models.StockBasic.symbol)
    sort_order = sort_column.desc() if query.sort_order == "desc" else sort_column.asc()
    rows = (rows_query.order_by(sort_order, models.StockBasic.symbol.asc())
            .offset((query.page_num - 1) * query.page_size)
            .limit(query.page_size).all())
    items = [{
        "id": basic.id,
        "symbol": basic.symbol,
        "name": basic.name,
        "trade_date": str(daily.trade_date) if daily else None,
        **{field: getattr(daily, field) if daily else None for field in (
            "open", "high", "low", "close", "price_change", "pct_chg",
            "amplitude", "volume", "amount", "turnover")},
    } for basic, daily in rows]
    return page_success(items, total, query.page_num, query.page_size,
                        trade_date=str(trade_date))


@router.get("/short-term-base-pool/summary")
def get_short_term_base_pool_summary(
    trade_date: Optional[str] = Query(None, description="交易日期 YYYY-MM-DD，默认最新交易日"),
    db: Session = Depends(get_db),
):
    """短线策略第 0 层股票池统计。"""
    return success(crud.stock_basic_crud.get_short_term_base_pool_summary(db, trade_date))


@router.post("/short-term-base-pool")
def post_short_term_base_pool(
    query: schemas.MainwavePickerQuery,
    db: Session = Depends(get_db),
):
    """短线策略第 0 层股票池列表。"""
    list_data, total, actual_trade_date = crud.stock_basic_crud.get_short_term_base_pool_list(db, query)
    return page_success(
        items=list_data,
        total=total,
        page_num=query.page_num,
        page_size=query.page_size,
        trade_date=actual_trade_date,
    )


@router.post("/short-term-pct-chg-distribution")
def post_short_term_pct_chg_distribution(
    query: schemas.MainwavePickerQuery,
    db: Session = Depends(get_db),
):
    """短线基础池涨幅分布，每 1% 一个区间。"""
    return success(crud.stock_basic_crud.get_short_term_pct_chg_distribution(db, query))


# 2.16 主升浪选股
@router.post("/mainwave-picker")
def post_mainwave_picker(
    query: schemas.MainwavePickerQuery,
    db: Session = Depends(get_db),
):
    """主升浪选股 - 先经过短线基础池，再叠加主升浪条件"""
    query.market = "主板"
    query.exclude_st = True
    query.exclude_cyb = True
    query.exclude_kcb = True
    list_data, total, actual_trade_date = crud.stock_basic_crud.get_mainwave_list(db, query)
    return page_success(
        items=list_data,
        total=total,
        page_num=query.page_num,
        page_size=query.page_size,
        trade_date=actual_trade_date,
    )


# 2.17 主升浪阶段检测（单只股票）
@router.get("/mainwave-detect/{symbol}")
def get_mainwave_detect(
    symbol: str,
    min_gain_pct: float = Query(180.0, description="最小涨幅阈值(%)"),
    window_days: int = Query(30, description="窗口交易日数"),
    start_date: Optional[str] = Query(None, description="查询起始日期 YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="查询结束日期 YYYY-MM-DD"),
    db: Session = Depends(get_db),
):
    """检测单只股票历史上的主升浪阶段（30 个交易日涨幅 >= 180%）"""
    start_dt = None
    end_dt = None
    if start_date:
        start_dt = datetime.strptime(start_date, '%Y-%m-%d').date()
    if end_date:
        end_dt = datetime.strptime(end_date, '%Y-%m-%d').date()

    result = detect_mainwave_phases(
        db, symbol, min_gain_pct, window_days, start_dt, end_dt
    )
    return success(result)


# 2.18 主升浪阶段检测（批量）
@router.post("/mainwave-detect/batch")
def post_mainwave_detect_batch(
    query: schemas.MainwaveBatchDetectQuery,
    db: Session = Depends(get_db),
):
    """批量检测多只股票的主升浪阶段，仅返回识别到主升浪的股票"""
    start_dt = None
    end_dt = None
    if query.start_date:
        start_dt = datetime.strptime(query.start_date, '%Y-%m-%d').date()
    if query.end_date:
        end_dt = datetime.strptime(query.end_date, '%Y-%m-%d').date()

    results = batch_detect_mainwaves(
        db, query.symbols, query.min_gain_pct, query.window_days, start_dt, end_dt
    )
    return list_success(results)
