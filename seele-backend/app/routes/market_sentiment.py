"""
市场情绪路由

提供每日市场情绪统计、板块情绪统计、涨停/跌停股日线数据查询。
数据优先从实体表读取，缺失时回退到实时计算。
"""

from datetime import date
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import models
from app.database import get_db
from app.filters import apply_main_board_filter
from app.response import list_success, success
from app.services.limit_price import (
    calc_price_limits,
    is_limit_down,
    is_limit_up,
)
from app.services.leader_open_strategy import build_open_candidates, rank_limit_up_candidates

router = APIRouter(prefix="/market/sentiment", tags=["市场情绪"])


def _get_prev_trade_date(db: Session, trade_date: date) -> Optional[date]:
    """返回 trade_date 之前最近的一个交易日，无则 None。"""
    row = (
        db.query(models.TradeCalendar.trade_date)
        .filter(
            models.TradeCalendar.trade_date < trade_date,
            models.TradeCalendar.is_trading_day == 1,
        )
        .order_by(models.TradeCalendar.trade_date.desc())
        .first()
    )
    return row[0] if row else None


def _query_daily_with_basic(
    db: Session,
    trade_date: date,
) -> List[tuple]:
    """查询某交易日全部股票日线（关联 basic 表取名称），返回 (daily, basic) 列表。"""
    return (
        db.query(models.StockDaily, models.StockBasic)
        .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
        .filter(models.StockDaily.trade_date == trade_date)
        .all()
    )


def _query_close_map(db: Session, trade_date: date) -> Dict[str, float]:
    """查询某交易日所有股票收盘价，返回 {symbol: close}。"""
    rows = (
        db.query(models.StockDaily.symbol, models.StockDaily.close)
        .filter(models.StockDaily.trade_date == trade_date)
        .all()
    )
    return {r.symbol: float(r.close) for r in rows if r.close is not None}


def _compute_limit_streak_map(
    db: Session,
    trade_date: date,
    symbols: List[str],
    name_by_symbol: Dict[str, str],
    max_lookback: int = 30,
) -> Dict[str, dict]:
    """计算一批股票在 trade_date 的连板窗口（含当日）。

    窗口规则（N天M板）：
    - 从 trade_date 往前回溯，统计窗口内涨停天数 M 与跨越交易日数 N
    - 中间断 1~2 天不算断板（短板计入窗口）
    - 连续 3 天无涨停即重新计算：窗口重置，更早的涨停作废
    - 停牌/无数据的天跳过，不计入窗口
    返回 {symbol: {"streak": M, "streak_days": N}}
    """
    if not symbols:
        return {}

    # 回溯日期序列（最新在前）
    dates_desc: List[date] = []
    cur = trade_date
    for _ in range(max_lookback):
        dates_desc.append(cur)
        prev = _get_prev_trade_date(db, cur)
        if prev is None:
            break
        cur = prev

    # 各日期的前收日 + 全部需要的日期
    date_prev: Dict[date, Optional[date]] = {}
    need_dates = set(dates_desc)
    for td in dates_desc:
        p = _get_prev_trade_date(db, td)
        date_prev[td] = p
        if p:
            need_dates.add(p)

    rows = (
        db.query(models.StockDaily.trade_date, models.StockDaily.symbol, models.StockDaily.close)
        .filter(
            models.StockDaily.trade_date.in_(need_dates),
            models.StockDaily.symbol.in_(symbols),
        )
        .all()
    )
    close_by_date: Dict[date, Dict[str, float]] = {}
    for td, symbol, close in rows:
        if close is None:
            continue
        close_by_date.setdefault(td, {})[symbol] = float(close)

    result: Dict[str, dict] = {}
    for symbol in symbols:
        name = name_by_symbol.get(symbol, symbol)
        n_days = 0
        m_up = 0
        no_up_streak = 0
        for td in dates_desc:
            close = close_by_date.get(td, {}).get(symbol)
            prev_td = date_prev.get(td)
            prev_close = close_by_date.get(prev_td, {}).get(symbol) if prev_td else None
            if close is None or prev_close is None or prev_close <= 0:
                # 停牌/无数据：跳过，不计入窗口
                continue
            if is_limit_up(close, prev_close, symbol, name):
                m_up += 1
                no_up_streak = 0
            else:
                no_up_streak += 1
            n_days += 1
            if no_up_streak >= 3:
                # 连续3天没涨停：窗口截至这3天之前，更早的涨停作废
                # 这3天均非涨停，只回退天数，板数不变
                n_days -= 3
                break
        result[symbol] = {"streak": max(m_up, 1), "streak_days": max(n_days, 1)}
    return result


def _compute_limit_stocks(
    db: Session,
    trade_date: date,
    exclude_st: bool = False,
    exclude_cyb: bool = False,
    exclude_kcb: bool = False,
    exclude_bse: bool = False,
    keyword: Optional[str] = None,
) -> dict:
    """计算单日涨停/跌停股列表（含日线数据）。

    以 trade_date 之前最近一个交易日的收盘价为前收盘价，
    通过通用函数 app.services.limit_price 判断是否涨停/跌停。
    """
    prev_date = _get_prev_trade_date(db, trade_date)
    prev_close_map = _query_close_map(db, prev_date) if prev_date else {}

    limit_up_list: List[dict] = []
    limit_down_list: List[dict] = []

    kw = (keyword or '').strip().lower()
    for daily, basic in _query_daily_with_basic(db, trade_date):
        symbol = daily.symbol
        name = basic.name or symbol
        if exclude_st and 'ST' in name.upper():
            continue
        if exclude_cyb and symbol.startswith(('300', '301')):
            continue
        if exclude_kcb and symbol.startswith(('688', '689')):
            continue
        if exclude_bse and symbol.startswith(('4', '8')):
            continue
        if kw and kw not in symbol.lower() and kw not in name.lower():
            continue

        close = float(daily.close)
        prev_close = prev_close_map.get(symbol)
        if prev_close is None or prev_close <= 0:
            continue

        limit_up_price, limit_down_price = calc_price_limits(prev_close, symbol, name)
        item = {
            "symbol": symbol,
            "name": name,
            "close": round(close, 4),
            "pct_chg": round(float(daily.pct_chg), 4) if daily.pct_chg is not None else 0.0,
            "prev_close": round(prev_close, 4),
            "open": round(float(daily.open), 4) if daily.open is not None else 0.0,
            "high": round(float(daily.high), 4) if daily.high is not None else 0.0,
            "low": round(float(daily.low), 4) if daily.low is not None else 0.0,
            "amount": round(float(daily.amount), 2) if daily.amount is not None else 0.0,
            "turnover": round(float(daily.turnover), 4) if daily.turnover is not None else 0.0,
            "amplitude": round(float(daily.amplitude), 4) if daily.amplitude is not None else 0.0,
            "volume": round(float(daily.volume), 2) if daily.volume is not None else 0.0,
            "limit_up_price": limit_up_price,
            "limit_down_price": limit_down_price,
        }
        if is_limit_up(close, prev_close, symbol, name):
            limit_up_list.append(item)
        elif is_limit_down(close, prev_close, symbol, name):
            limit_down_list.append(item)

    limit_up_list.sort(key=lambda x: (x["pct_chg"], x["amount"]), reverse=True)
    limit_down_list.sort(key=lambda x: (x["pct_chg"], -x["amount"]))

    # 计算涨停股连板窗口（N天M板：含短板，连续3天无涨停截断）
    streak_map = _compute_limit_streak_map(
        db,
        trade_date,
        [item["symbol"] for item in limit_up_list],
        {item["symbol"]: item["name"] for item in limit_up_list},
    )
    for item in limit_up_list:
        info = streak_map.get(item["symbol"], {})
        item["streak"] = info.get("streak", 1)
        item["streak_days"] = info.get("streak_days", 1)

    return {
        "trade_date": str(trade_date),
        "prev_trade_date": str(prev_date) if prev_date else None,
        "limit_up_count": len(limit_up_list),
        "limit_down_count": len(limit_down_list),
        "limit_up_list": limit_up_list,
        "limit_down_list": limit_down_list,
    }


def _compute_market_sentiment(
    db: Session,
    trade_date: date,
    threshold: float = 2.0,
    min_turnover: Optional[float] = None,
    min_amount: Optional[float] = None,
    exclude_cyb: bool = False,
    exclude_kcb: bool = False,
    exclude_bse: bool = False,
) -> dict:
    """计算单日市场情绪统计"""
    q = (
        db.query(
            func.count(models.StockDaily.id).label("total"),
            func.sum(func.if_(models.StockDaily.pct_chg > 0, 1, 0)).label("up"),
            func.sum(func.if_(models.StockDaily.pct_chg < 0, 1, 0)).label("down"),
            func.sum(func.if_(models.StockDaily.pct_chg == 0, 1, 0)).label("flat"),
            func.avg(models.StockDaily.pct_chg).label("avg_pct_chg"),
            func.sum(func.if_(models.StockDaily.pct_chg >= threshold, 1, 0)).label("strong"),
        )
        .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
        .filter(models.StockDaily.trade_date == trade_date)
    )
    q = apply_main_board_filter(q)
    if min_turnover is not None:
        q = q.filter(models.StockDaily.turnover >= min_turnover)
    if min_amount is not None:
        q = q.filter(models.StockDaily.amount >= min_amount)
    if exclude_cyb:
        q = q.filter(
            models.StockBasic.symbol.notlike("300%"),
            models.StockBasic.symbol.notlike("301%"),
        )
    if exclude_kcb:
        q = q.filter(
            models.StockBasic.symbol.notlike("688%"),
            models.StockBasic.symbol.notlike("689%"),
        )
    if exclude_bse:
        q = q.filter(
            models.StockBasic.symbol.notlike("4%"),
            models.StockBasic.symbol.notlike("8%"),
        )
    row = q.first()
    total = row.total or 0
    strong = row.strong or 0
    return {
        "trade_date": str(trade_date),
        "total_stocks": total,
        "up_count": row.up or 0,
        "down_count": row.down or 0,
        "flat_count": row.flat or 0,
        "avg_pct_chg": round(row.avg_pct_chg, 4) if row.avg_pct_chg else 0.0,
        "strong_count": strong,
        "strong_threshold": threshold,
        "strong_percent": round(strong / total * 100, 2) if total else 0.0,
    }


def _persist_market_sentiment(db: Session, trade_date: date, threshold: float = 2.0):
    """计算并持久化单日市场情绪"""
    data = _compute_market_sentiment(db, trade_date, threshold)
    existing = (
        db.query(models.MarketSentimentDaily)
        .filter(models.MarketSentimentDaily.trade_date == trade_date)
        .first()
    )
    if existing:
        existing.total_stocks = data["total_stocks"]
        existing.up_count = data["up_count"]
        existing.down_count = data["down_count"]
        existing.flat_count = data["flat_count"]
        existing.avg_pct_chg = data["avg_pct_chg"]
        existing.strong_count = data["strong_count"]
        existing.strong_threshold = data["strong_threshold"]
        existing.strong_percent = data["strong_percent"]
    else:
        db.add(models.MarketSentimentDaily(
            trade_date=trade_date,
            total_stocks=data["total_stocks"],
            up_count=data["up_count"],
            down_count=data["down_count"],
            flat_count=data["flat_count"],
            avg_pct_chg=data["avg_pct_chg"],
            strong_count=data["strong_count"],
            strong_threshold=data["strong_threshold"],
            strong_percent=data["strong_percent"],
        ))
    db.commit()


@router.post("/compute")
def post_compute_sentiment(
    trade_date: str = Query(..., description="交易日期，格式 YYYY-MM-DD"),
    threshold: float = Query(2.0, description="强势阈值，默认 2.0"),
    db: Session = Depends(get_db),
):
    """计算并保存指定日期的市场情绪数据（用于手动补算）"""
    from datetime import date as _date
    date_obj = _date.fromisoformat(trade_date)
    _persist_market_sentiment(db, date_obj, threshold)
    return success({
        "trade_date": trade_date,
        "status": "computed",
        "threshold": threshold,
    })


@router.get("/limit-stocks")
def get_limit_stocks(
    trade_date: str = Query(..., description="交易日期，格式 YYYY-MM-DD"),
    exclude_st: bool = Query(False, description="是否过滤 ST"),
    exclude_cyb: bool = Query(False, description="是否过滤创业板"),
    exclude_kcb: bool = Query(False, description="是否过滤科创板"),
    exclude_bse: bool = Query(False, description="是否过滤北交所"),
    keyword: Optional[str] = Query(None, description="代码或名称模糊搜索"),
    db: Session = Depends(get_db),
):
    """查询指定交易日的涨停股 / 跌停股列表（含日线数据表格）"""
    from datetime import date as _date
    try:
        date_obj = _date.fromisoformat(trade_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="trade_date 格式应为 YYYY-MM-DD")
    return success(_compute_limit_stocks(
        db,
        date_obj,
        exclude_st=exclude_st,
        exclude_cyb=exclude_cyb,
        exclude_kcb=exclude_kcb,
        exclude_bse=exclude_bse,
        keyword=keyword,
    ))


@router.get("/leader-open")
def get_leader_open_plan(
    signal_date: date = Query(..., description="涨停统计的信号交易日 YYYY-MM-DD"),
    max_candidates: int = Query(3, ge=1, le=10),
    exclude_cyb: bool = Query(True),
    exclude_kcb: bool = Query(True),
    exclude_bse: bool = Query(True),
    db: Session = Depends(get_db),
):
    """昨日收盘选龙头，今日仅在非涨停开盘时按开盘价模拟买入。

    候选名单在检查今日开盘前确定，避免用今日行情替换未成交标的。
    本接口只生成研究信号，不提交真实订单。
    """
    signal_day = db.query(models.TradeCalendar.trade_date).filter(
        models.TradeCalendar.trade_date == signal_date,
        models.TradeCalendar.is_trading_day == 1,
    ).first()
    if signal_day is None:
        raise HTTPException(status_code=400, detail="请选择交易日")
    next_trade_day = (
        db.query(models.TradeCalendar.trade_date)
        .filter(models.TradeCalendar.trade_date > signal_date,
                models.TradeCalendar.is_trading_day == 1)
        .order_by(models.TradeCalendar.trade_date)
        .first()
    )
    trade_date = next_trade_day[0] if next_trade_day else None

    yesterday = _compute_limit_stocks(
        db, signal_date,
        exclude_st=True,
        exclude_cyb=exclude_cyb,
        exclude_kcb=exclude_kcb,
        exclude_bse=exclude_bse,
    )
    ranked = rank_limit_up_candidates(yesterday["limit_up_list"], max_candidates)
    symbols = [row["symbol"] for row in ranked]
    today_rows = (
        db.query(models.StockDaily)
        .filter(models.StockDaily.trade_date == trade_date,
                models.StockDaily.symbol.in_(symbols))
        .all()
    ) if symbols and trade_date else []
    today_by_symbol = {row.symbol: row for row in today_rows}
    has_day_data = bool(trade_date and db.query(models.StockDaily.id).filter(
        models.StockDaily.trade_date == trade_date).first() is not None)

    latest_data_date = db.query(func.max(models.StockDaily.trade_date)).scalar()
    exit_dates = [row[0] for row in (
        db.query(models.TradeCalendar.trade_date)
        .filter(models.TradeCalendar.trade_date > trade_date,
                models.TradeCalendar.trade_date <= latest_data_date,
                models.TradeCalendar.is_trading_day == 1)
        .order_by(models.TradeCalendar.trade_date)
        .all()
    )] if trade_date and latest_data_date and latest_data_date > trade_date else []
    exit_rows = (
        db.query(models.StockDaily)
        .filter(models.StockDaily.trade_date.in_(exit_dates),
                models.StockDaily.symbol.in_(symbols)).all()
    ) if exit_dates and symbols else []
    exit_by_key = {(row.trade_date, row.symbol): row for row in exit_rows}

    candidates = build_open_candidates(
        ranked, today_by_symbol, has_day_data, exit_dates, exit_by_key,
    )

    return success({
        "trade_date": trade_date.isoformat() if trade_date else None,
        "signal_date": signal_date.isoformat(),
        "max_candidates": max_candidates,
        "candidates": candidates,
    })


@router.get("/limit-daily")
def get_limit_daily(
    start_date: str = Query(..., description="开始日期，格式 YYYY-MM-DD"),
    end_date: str = Query(..., description="结束日期，格式 YYYY-MM-DD"),
    db: Session = Depends(get_db),
):
    """查询日期范围内每个交易日的涨停/跌停家数统计（日线表格）"""
    from datetime import date as _date
    try:
        start_obj = _date.fromisoformat(start_date)
        end_obj = _date.fromisoformat(end_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD")

    dates = [
        r[0]
        for r in db.query(models.TradeCalendar.trade_date)
        .filter(
            models.TradeCalendar.trade_date >= start_obj,
            models.TradeCalendar.trade_date <= end_obj,
            models.TradeCalendar.is_trading_day == 1,
        )
        .order_by(models.TradeCalendar.trade_date.asc())
        .all()
    ]
    if not dates:
        return success({"start_date": start_date, "end_date": end_date, "list": []})

    # 每个交易日的前一交易日（去重）
    prev_dates = set()
    td_prev_map: Dict[date, Optional[date]] = {}
    for td in dates:
        prev = _get_prev_trade_date(db, td)
        td_prev_map[td] = prev
        if prev:
            prev_dates.add(prev)

    # 一次查询：范围内所有交易日的日线数据
    daily_rows = (
        db.query(models.StockDaily, models.StockBasic)
        .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
        .filter(models.StockDaily.trade_date.in_(dates))
        .all()
    )
    # 一次查询：所有前收日期的收盘价
    prev_rows = (
        db.query(models.StockDaily.trade_date, models.StockDaily.symbol, models.StockDaily.close)
        .filter(models.StockDaily.trade_date.in_(prev_dates))
        .all()
    )
    prev_map = {}
    for td, symbol, close in prev_rows:
        if close is None:
            continue
        prev_map.setdefault(td, {})[symbol] = float(close)

    # 按交易日分组日线数据
    by_date: Dict[date, List[tuple]] = {}
    for daily, basic in daily_rows:
        by_date.setdefault(daily.trade_date, []).append((daily, basic))

    result = []
    for td in dates:
        limit_up_count = 0
        limit_down_count = 0
        prev_td = td_prev_map.get(td)
        pday_prev = prev_map.get(prev_td, {}) if prev_td else {}
        for daily, basic in by_date.get(td, []):
            symbol = daily.symbol
            name = basic.name or symbol
            close = float(daily.close)
            prev_close = pday_prev.get(symbol)
            if prev_close is None or prev_close <= 0:
                continue
            if is_limit_up(close, prev_close, symbol, name):
                limit_up_count += 1
            elif is_limit_down(close, prev_close, symbol, name):
                limit_down_count += 1
        result.append({
            "trade_date": str(td),
            "limit_up_count": limit_up_count,
            "limit_down_count": limit_down_count,
        })

    return success({
        "start_date": start_date,
        "end_date": end_date,
        "list": result,
    })


@router.get("/daily")
def get_daily_sentiment(
    start_date: str = Query(..., description="开始日期，格式 YYYY-MM-DD"),
    end_date: str = Query(..., description="结束日期，格式 YYYY-MM-DD"),
    threshold: float = Query(2.0, description="强势阈值，默认 2.0"),
    min_turnover: Optional[float] = Query(None, description="最小换手率(%)过滤"),
    min_amount: Optional[float] = Query(None, description="最小成交额(元)过滤"),
    exclude_cyb: bool = Query(False, description="是否过滤创业板"),
    exclude_kcb: bool = Query(False, description="是否过滤科创板"),
    exclude_bse: bool = Query(False, description="是否过滤北交所"),
    db: Session = Depends(get_db),
):
    """查询日期范围内的每日市场情绪统计"""
    from datetime import date as _date

    start_obj = _date.fromisoformat(start_date)
    end_obj = _date.fromisoformat(end_date)

    filters_active = (
        min_turnover is not None
        or min_amount is not None
        or exclude_cyb
        or exclude_kcb
        or exclude_bse
    )

    range_dates = [
        d[0]
        for d in db.query(models.TradeCalendar.trade_date)
        .filter(
            models.TradeCalendar.trade_date >= start_obj,
            models.TradeCalendar.trade_date <= end_obj,
            models.TradeCalendar.is_trading_day == 1,
        )
        .order_by(models.TradeCalendar.trade_date.asc())
        .all()
    ]

    if not range_dates:
        return success({"start_date": start_date, "end_date": end_date, "list": []})

    existing_rows = (
        db.query(models.MarketSentimentDaily)
        .filter(models.MarketSentimentDaily.trade_date.in_(range_dates))
        .all()
    )
    existing_map = {r.trade_date: r for r in existing_rows}

    result = []
    for td in range_dates:
        row = existing_map.get(td)
        if filters_active:
            # 带额外筛选条件时无法命中预计算缓存，实时重算（不持久化）
            result.append(_compute_market_sentiment(
                db, td, threshold,
                min_turnover=min_turnover,
                min_amount=min_amount,
                exclude_cyb=exclude_cyb,
                exclude_kcb=exclude_kcb,
                exclude_bse=exclude_bse,
            ))
        elif row and float(row.strong_threshold) == threshold:
            result.append({
                "trade_date": str(row.trade_date),
                "total_stocks": row.total_stocks,
                "up_count": row.up_count,
                "down_count": row.down_count,
                "flat_count": row.flat_count,
                "avg_pct_chg": float(row.avg_pct_chg) if row.avg_pct_chg else 0.0,
                "strong_count": row.strong_count,
                "strong_threshold": float(row.strong_threshold),
                "strong_percent": float(row.strong_percent) if row.strong_percent else 0.0,
            })
        elif row:
            # 阈值不匹配时实时重新计算，不持久化（避免覆盖默认缓存）
            result.append(_compute_market_sentiment(db, td, threshold))
        else:
            # 缺失数据时返回空值，不再实时计算（应在同步任务链中预计算）
            result.append({
                "trade_date": str(td),
                "total_stocks": 0,
                "up_count": 0,
                "down_count": 0,
                "flat_count": 0,
                "avg_pct_chg": 0.0,
                "strong_count": 0,
                "strong_threshold": threshold,
                "strong_percent": 0.0,
            })

    return success({
        "start_date": start_date,
        "end_date": end_date,
        "threshold": threshold,
        "list": result,
    })


