"""
数据库CRUD操作模块
"""

import logging
from typing import List, Optional
from datetime import date, datetime, timedelta
from collections import defaultdict
from sqlalchemy import case, func, and_, or_, insert
from sqlalchemy.orm import Session, load_only

from app import models, schemas
from app.filters import (
    SHORT_TERM_MIN_FLOAT_MARKET_CAP,
    apply_short_term_base_pool_filter,
)
from app.services import mainwave_scorer

logger = logging.getLogger(__name__)


# ==================== 持仓查询辅助 ====================

def _get_holding_symbols(db: Session) -> set:
    """获取当前持仓的所有股票代码集合"""
    rows = db.query(models.PortfolioPosition.symbol).all()
    return {r[0] for r in rows}


def _to_float(value) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _smooth_boundary_series(
    records: List[dict],
    start_index: int,
    window_size: int,
    field: str,
    mode: str,
) -> List[Optional[float]]:
    """生成包住 K 线高低点的平滑动态边界。"""
    raw: List[Optional[float]] = []
    for i in range(len(records)):
        if i < start_index:
            raw.append(None)
            continue
        start = max(start_index, i - window_size + 1)
        end = i
        values = [_to_float(records[j].get(field)) for j in range(start, end + 1)]
        values = [v for v in values if v is not None]
        if not values:
            raw.append(None)
        elif mode == "upper":
            raw.append(max(values))
        else:
            raw.append(min(values))

    smoothed: List[Optional[float]] = []
    for i, raw_value in enumerate(raw):
        if i < start_index or raw_value is None:
            smoothed.append(None)
            continue
        start = max(start_index, i - window_size + 1)
        end = i
        values = [raw[j] for j in range(start, end + 1) if raw[j] is not None]
        if not values:
            smoothed.append(None)
            continue
        avg = sum(values) / len(values)
        high = _to_float(records[i].get("high"))
        low = _to_float(records[i].get("low"))
        if mode == "upper":
            smoothed.append(round(max(avg, high if high is not None else avg), 4))
        else:
            smoothed.append(round(min(avg, low if low is not None else avg), 4))
    return smoothed


def _smooth_channel_series(
    records: List[dict],
    start_index: int,
    window_size: int,
) -> tuple[List[Optional[float]], List[Optional[float]]]:
    """一次性生成动态通道上下轨，避免过滤时重复扫描 K 线。"""
    raw_upper: List[Optional[float]] = []
    raw_lower: List[Optional[float]] = []
    for i in range(len(records)):
        if i < start_index:
            raw_upper.append(None)
            raw_lower.append(None)
            continue
        start = max(start_index, i - window_size + 1)
        end = i
        highs = [_to_float(records[j].get("high")) for j in range(start, end + 1)]
        lows = [_to_float(records[j].get("low")) for j in range(start, end + 1)]
        highs = [value for value in highs if value is not None]
        lows = [value for value in lows if value is not None]
        raw_upper.append(max(highs) if highs else None)
        raw_lower.append(min(lows) if lows else None)

    upper_series: List[Optional[float]] = []
    lower_series: List[Optional[float]] = []
    for i in range(len(records)):
        if i < start_index:
            upper_series.append(None)
            lower_series.append(None)
            continue
        start = max(start_index, i - window_size + 1)
        end = i
        upper_values = [raw_upper[j] for j in range(start, end + 1) if raw_upper[j] is not None]
        lower_values = [raw_lower[j] for j in range(start, end + 1) if raw_lower[j] is not None]
        high = _to_float(records[i].get("high"))
        low = _to_float(records[i].get("low"))
        if upper_values:
            avg_upper = sum(upper_values) / len(upper_values)
            upper_series.append(round(max(avg_upper, high if high is not None else avg_upper), 4))
        else:
            upper_series.append(None)
        if lower_values:
            avg_lower = sum(lower_values) / len(lower_values)
            lower_series.append(round(min(avg_lower, low if low is not None else avg_lower), 4))
        else:
            lower_series.append(None)

    return upper_series, lower_series


def _is_near_lower_boundary_first_bull(
    records: List[dict],
    lookback: int = 30,
    window_size: int = 9,
    max_low_distance_pct: float = 1.5,
    max_close_distance_pct: float = 5.0,
    max_close_channel_position: float = 0.30,
) -> tuple[bool, Optional[dict]]:
    """判断最近一根 K 线是否为靠近动态下轨后的第一根阳线。"""
    if len(records) < 30:
        return False, None

    start_index = max(0, len(records) - lookback)
    upper_series, lower_series = _smooth_channel_series(records, start_index, window_size)
    current_idx = len(records) - 1
    current = records[current_idx]
    upper = upper_series[current_idx]
    lower = lower_series[current_idx]
    if upper is None or lower is None or lower <= 0 or upper <= lower:
        return False, None

    open_price = _to_float(current.get("open"))
    close = _to_float(current.get("close"))
    low = _to_float(current.get("low"))
    if open_price is None or close is None or low is None:
        return False, None

    is_bull = close > open_price
    channel_width = upper - lower
    low_distance_pct = (low - lower) / lower * 100
    close_distance_pct = (close - lower) / lower * 100
    close_channel_position = (close - lower) / channel_width
    near_lower = (
        low_distance_pct <= max_low_distance_pct
        and close_distance_pct <= max_close_distance_pct
        and close_channel_position <= max_close_channel_position
    )
    if not is_bull or not near_lower:
        return False, None

    for idx in range(max(start_index, current_idx - 3), current_idx):
        day = records[idx]
        day_open = _to_float(day.get("open"))
        day_close = _to_float(day.get("close"))
        day_low = _to_float(day.get("low"))
        day_upper = upper_series[idx]
        day_lower = lower_series[idx]
        if (
            day_open is None
            or day_close is None
            or day_low is None
            or day_upper is None
            or day_lower is None
            or day_upper <= day_lower
            or day_lower <= 0
        ):
            continue
        day_bull = day_close > day_open
        day_low_distance_pct = (day_low - day_lower) / day_lower * 100
        day_close_distance_pct = (day_close - day_lower) / day_lower * 100
        day_close_channel_position = (day_close - day_lower) / (day_upper - day_lower)
        day_near_lower = (
            day_low_distance_pct <= max_low_distance_pct
            and day_close_distance_pct <= max_close_distance_pct
            and day_close_channel_position <= max_close_channel_position
        )
        if day_bull and day_near_lower:
            return False, None

    return True, {
        "upper_boundary": round(upper, 2),
        "lower_boundary": round(lower, 2),
        "distance_pct": round(low_distance_pct, 2),
        "close_distance_pct": round(close_distance_pct, 2),
        "channel_position": round(close_channel_position, 4),
        "bull_body_pct": round((close - open_price) / open_price * 100, 2) if open_price > 0 else None,
    }


def _has_lower_boundary_volume_confirm(
    records: List[dict],
    min_volume_ratio: float = 1.0,
    volume_window: int = 5,
) -> tuple[bool, Optional[dict]]:
    """过滤缩量弱反抽：信号日成交量不低于前 5 日均量。"""
    if len(records) < volume_window + 1:
        return False, None

    current_volume = _to_float(records[-1].get("volume"))
    if current_volume is None or current_volume <= 0:
        return False, None

    previous_volumes = [
        _to_float(record.get("volume"))
        for record in records[-volume_window - 1:-1]
    ]
    previous_volumes = [value for value in previous_volumes if value is not None]
    if len(previous_volumes) < volume_window:
        return False, None

    avg_volume = sum(previous_volumes) / len(previous_volumes)
    if avg_volume <= 0:
        return False, None

    ratio = current_volume / avg_volume
    return ratio >= min_volume_ratio, {
        "volume_vs_prev5": round(ratio, 4),
        "min_volume_ratio": min_volume_ratio,
    }


def _fetch_recent_daily_records(
    db: Session,
    symbols: List[str],
    trade_date: str,
    limit: int = 30,
) -> dict:
    if not symbols:
        return {}
    date_list = mainwave_scorer._get_date_list(db, trade_date, limit=limit)
    rows = (
        db.query(
            models.StockDaily.symbol,
            models.StockDaily.trade_date,
            models.StockDaily.open,
            models.StockDaily.high,
            models.StockDaily.low,
            models.StockDaily.close,
            models.StockDaily.volume,
        )
        .filter(
            models.StockDaily.symbol.in_(symbols),
            models.StockDaily.trade_date.in_(date_list),
        )
        .order_by(models.StockDaily.symbol, models.StockDaily.trade_date.asc())
        .all()
    )
    records_by_symbol = defaultdict(list)
    for symbol, trade_date_value, open_price, high, low, close, volume in rows:
        records_by_symbol[symbol].append({
            "trade_date": str(trade_date_value),
            "open": open_price,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        })
    return records_by_symbol


# ==================== 股票基础数据 ====================


class StockBasicCRUD:
    """股票基础数据CRUD"""

    def get_by_id(self, db: Session, id: int) -> Optional[models.StockBasic]:
        """根据ID查询"""
        return db.query(models.StockBasic).filter(models.StockBasic.id == id).first()

    def get_by_symbol(self, db: Session, symbol: str) -> Optional[models.StockBasic]:
        """根据股票代码查询"""
        return db.query(models.StockBasic).filter(models.StockBasic.symbol == symbol).first()

    def get_by_industry(self, db: Session, industry: str) -> List[models.StockBasic]:
        """根据行业查询"""
        return db.query(models.StockBasic).filter(models.StockBasic.industry == industry).all()

    def get_list(
        self,
        db: Session,
        query: schemas.StockBasicQuery,
    ) -> tuple[List[models.StockBasic], int]:
        """分页查询（关联财务指标）"""
        # 构建查询条件
        filters = []
        if query.symbol and query.name:
            # symbol 与 name 同时传时，使用 OR 匹配（模糊搜索场景）
            filters.append(or_(
                models.StockBasic.symbol.like(f"%{query.symbol}%"),
                models.StockBasic.name.like(f"%{query.name}%")
            ))
        else:
            if query.symbol:
                filters.append(models.StockBasic.symbol.like(f"%{query.symbol}%"))
            if query.name:
                filters.append(models.StockBasic.name.like(f"%{query.name}%"))
        if query.industry:
            filters.append(models.StockBasic.industry == query.industry)
        if query.market:
            filters.append(models.StockBasic.market == query.market)
        if query.area:
            filters.append(models.StockBasic.area == query.area)
        if query.exclude_st:
            filters.append(models.StockBasic.name.notlike('%ST%'))
        if query.exclude_cyb:
            filters.append(models.StockBasic.symbol.notlike('300%'))
            filters.append(models.StockBasic.symbol.notlike('301%'))
        if query.exclude_kcb:
            filters.append(models.StockBasic.symbol.notlike('688%'))
        if query.exclude_bse:
            filters.append(models.StockBasic.symbol.notlike('4%'))
            filters.append(models.StockBasic.symbol.notlike('8%'))

        # 构建排序
        order_column = models.StockBasic.symbol
        if query.sort_field:
            field_map = {
                "symbol": models.StockBasic.symbol,
                "name": models.StockBasic.name,
                "industry": models.StockBasic.industry,
                "market": models.StockBasic.market,
                "area": models.StockBasic.area,
                "listDate": models.StockBasic.list_date,
                "roe": models.StockFinancialIndicator.roe,
                "gross_profit_ratio": models.StockFinancialIndicator.gross_profit_ratio,
                "grossProfitRatio": models.StockFinancialIndicator.gross_profit_ratio,
                "net_profit_ratio": models.StockFinancialIndicator.net_profit_ratio,
                "netProfitRatio": models.StockFinancialIndicator.net_profit_ratio,
                "net_profit_yoy": models.StockFinancialIndicator.net_profit_yoy,
                "netProfitYoy": models.StockFinancialIndicator.net_profit_yoy,
                "revenue_yoy": models.StockFinancialIndicator.revenue_yoy,
                "revenueYoy": models.StockFinancialIndicator.revenue_yoy,
                "eps": models.StockFinancialIndicator.eps,
                "debt_ratio": models.StockFinancialIndicator.debt_ratio,
            }
            order_column = field_map.get(query.sort_field, models.StockBasic.symbol)

        order = order_column.asc() if query.sort_order == "asc" else order_column.desc()

        # stock_basic 去重子查询（按 symbol 取最大 id，保留最新记录）
        subq = db.query(
            models.StockBasic.symbol,
            func.max(models.StockBasic.id).label('max_id')
        ).group_by(models.StockBasic.symbol)
        if filters:
            subq = subq.filter(and_(*filters))
        subq = subq.subquery()

        # 从去重后的 stock_basic 出发 JOIN 财务指标表
        stmt = db.query(models.StockBasic, models.StockFinancialIndicator).join(
            subq, models.StockBasic.id == subq.c.max_id
        ).outerjoin(
            models.StockFinancialIndicator,
            models.StockBasic.symbol == models.StockFinancialIndicator.symbol,
        )

        # 查询总数
        total = db.query(func.count(subq.c.max_id)).scalar()

        # 查询列表
        stmt = stmt.order_by(order).offset((query.page_num - 1) * query.page_size).limit(query.page_size)
        results = stmt.all()

        # 组装结果
        list_data = []
        for basic, financial in results:
            basic.roe = financial.roe if financial else None
            basic.gross_profit_ratio = financial.gross_profit_ratio if financial else None
            basic.net_profit_ratio = financial.net_profit_ratio if financial else None
            basic.net_profit_yoy = financial.net_profit_yoy if financial else None
            basic.revenue_yoy = financial.revenue_yoy if financial else None
            basic.eps = financial.eps if financial else None
            basic.debt_ratio = financial.debt_ratio if financial else None
            list_data.append(basic)

        return list_data, total

    def get_mainwave_list(
        self,
        db: Session,
        query: schemas.MainwavePickerQuery,
    ) -> tuple[List[dict], int, str]:
        """主升浪选股查询（关联日线及指标表）

        返回: (数据列表, 总数, 实际使用的交易日期)
        """
        # 确定交易日期：优先使用传入的日期，否则取 indicator 表最新有数据的交易日
        trade_date = query.trade_date
        if not trade_date:
            from sqlalchemy import distinct
            latest_indicator_date = (
                db.query(distinct(models.StockDailyIndicator.trade_date))
                .order_by(models.StockDailyIndicator.trade_date.desc())
                .first()
            )
            if latest_indicator_date:
                trade_date = str(latest_indicator_date[0])
            else:
                latest_date = trade_calendar_crud.get_latest(db)
                if latest_date:
                    trade_date = str(latest_date)
                else:
                    trade_date = date.today().strftime("%Y-%m-%d")
        else:
            # 用户明确选择了日期：有数据就查，没数据直接返回空，不自动切换
            formatted_check = trade_date.replace("-", "")
            has_indicator = (
                db.query(models.StockDailyIndicator)
                .filter(models.StockDailyIndicator.trade_date == formatted_check)
                .first()
            )
            if not has_indicator:
                return [], 0, trade_date
        formatted_date = trade_date.replace("-", "")
        holding_symbols = _get_holding_symbols(db)

        # 取每只股票的最新财务指标，避免与 stock_daily 产生笛卡尔积
        financial_subq = (
            db.query(
                models.StockFinancialIndicator.symbol,
                func.max(models.StockFinancialIndicator.report_date).label('max_report_date'),
            )
            .group_by(models.StockFinancialIndicator.symbol)
            .subquery()
        )
        financial_q = (
            db.query(
                models.StockFinancialIndicator.symbol,
                models.StockFinancialIndicator.net_profit,
                models.StockFinancialIndicator.net_profit_yoy,
                models.StockFinancialIndicator.total_revenue,
                models.StockFinancialIndicator.roe,
            )
            .join(
                financial_subq,
                and_(
                    models.StockFinancialIndicator.symbol == financial_subq.c.symbol,
                    models.StockFinancialIndicator.report_date == financial_subq.c.max_report_date,
                ),
            )
            .subquery()
        )

        def _build_base_query():
            """构建基础查询（含所有 JOIN 和 trade_date 过滤）"""
            return (
                db.query(
                    models.StockDaily,
                    models.StockBasic.name.label("stock_name"),
                    models.StockBasic.industry,
                    models.StockBasic.market,
                    models.StockBasic.area,
                    models.StockBasic.float_market_cap,
                    models.StockDailyIndicator.ma5,
                    models.StockDailyIndicator.ma10,
                    models.StockDailyIndicator.ma20,
                    models.StockDailyIndicator.ma30,
                    models.StockDailyIndicator.ma60,
                    models.StockDailyIndicator.vol_ma5,
                    models.StockDailyIndicator.vol_ma10,
                    models.StockDailyIndicator.amount_ma5,
                    models.StockDailyIndicator.amount_ma10,
                    models.StockDailyIndicator.turnover_ma5,
                    models.StockDailyIndicator.turnover_ma10,
                    models.StockDailyIndicator.chg_5d,
                    models.StockDailyIndicator.chg_10d,
                    models.StockDailyIndicator.adx,
                    financial_q.c.net_profit,
                    financial_q.c.net_profit_yoy,
                    financial_q.c.total_revenue,
                    financial_q.c.roe,
                )
                .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
                .outerjoin(
                    models.StockDailyIndicator,
                    and_(
                        models.StockDaily.symbol == models.StockDailyIndicator.symbol,
                        models.StockDaily.trade_date == models.StockDailyIndicator.trade_date,
                    ),
                )
                .outerjoin(
                    financial_q,
                    models.StockDaily.symbol == financial_q.c.symbol,
                )
                .filter(models.StockDaily.trade_date == formatted_date)
                .options(load_only(
                    models.StockDaily.id,
                    models.StockDaily.trade_date,
                    models.StockDaily.symbol,
                    models.StockDaily.open,
                    models.StockDaily.high,
                    models.StockDaily.low,
                    models.StockDaily.close,
                    models.StockDaily.volume,
                    models.StockDaily.amount,
                    models.StockDaily.amplitude,
                    models.StockDaily.pct_chg,
                    models.StockDaily.price_change,
                    models.StockDaily.turnover,
                ))
            )

        def _apply_text_filters(q):
            """应用文本筛选条件"""
            if query.symbol and query.name:
                return q.filter(
                    or_(
                        models.StockBasic.symbol.like(f"%{query.symbol}%"),
                        models.StockBasic.name.like(f"%{query.name}%"),
                    )
                )
            if query.symbol:
                q = q.filter(models.StockBasic.symbol.like(f"%{query.symbol}%"))
            if query.name:
                q = q.filter(models.StockBasic.name.like(f"%{query.name}%"))
            return q

        def _apply_picker_filters(q):
            """应用选股特有的硬性门槛（不包含 trade_date）"""
            q = apply_short_term_base_pool_filter(q, formatted_date)
            if query.close_max is not None:
                q = q.filter(models.StockDaily.close <= query.close_max)
            if query.avg_turnover_min is not None:
                q = q.filter(models.StockDailyIndicator.turnover_ma10 >= query.avg_turnover_min)
            # 前端已把亿元转换为元，直接使用
            if query.avg_amount_min is not None:
                q = q.filter(models.StockDailyIndicator.amount_ma10 >= query.avg_amount_min)
            if query.ma_bull:
                q = q.filter(
                    models.StockDaily.close > models.StockDailyIndicator.ma5,
                    models.StockDailyIndicator.ma5 > models.StockDailyIndicator.ma10,
                )
            # 财务数据过滤：允许缺失（NULL），有数据则要求盈利
            q = q.filter(
                or_(
                    financial_q.c.net_profit.is_(None),
                    financial_q.c.net_profit > 0,
                ),
                or_(
                    financial_q.c.total_revenue.is_(None),
                    financial_q.c.total_revenue > 0,
                ),
            )
            # MA5偏离不再在SQL层硬性过滤，由Python评分层处理
            # 保留ma5非空检查以确保指标数据存在
            q = q.filter(
                models.StockDailyIndicator.ma5.isnot(None),
                models.StockDailyIndicator.ma5 > 0,
            )
            return q

        def _build_item(row):
            """将查询结果行组装为字典"""
            (
                daily,
                stock_name,
                industry,
                market,
                area,
                float_market_cap,
                ma5,
                ma10,
                ma20,
                ma30,
                ma60,
                vol_ma5,
                vol_ma10,
                amount_ma5,
                amount_ma10,
                turnover_ma5,
                turnover_ma10,
                chg_5d,
                chg_10d,
                adx,
                net_profit,
                net_profit_yoy,
                total_revenue,
                roe,
            ) = row
            # 用实时数据估算流通市值
            # 流通市值(亿元) ≈ (成交量×100÷换手率%) × 股价 ÷ 1亿
            effective_float_market_cap = None
            if daily.volume and daily.turnover and daily.close:
                try:
                    vol = float(daily.volume)
                    turn = float(daily.turnover)
                    price = float(daily.close)
                    if vol > 0 and turn > 0:
                        total_shares = vol * 100.0 / turn
                        effective_float_market_cap = round(total_shares * price / 100000000, 2)
                except (ZeroDivisionError, TypeError, ValueError):
                    pass
            return {
                "id": daily.id,
                "trade_date": str(daily.trade_date),
                "symbol": daily.symbol,
                "stock_name": stock_name or "",
                "name": stock_name or "",
                "industry": industry or "",
                "market": market or "",
                "area": area or "",
                "float_market_cap": effective_float_market_cap,
                "open": daily.open,
                "high": daily.high,
                "low": daily.low,
                "close": daily.close,
                "volume": daily.volume,
                "amount": daily.amount,
                "amplitude": daily.amplitude,
                "pct_chg": daily.pct_chg,
                "price_change": daily.price_change,
                "turnover": daily.turnover,
                "ma5": ma5,
                "ma10": ma10,
                "ma20": ma20,
                "ma30": ma30,
                "ma60": ma60,
                "vol_ma5": vol_ma5,
                "vol_ma10": vol_ma10,
                "amount_ma5": amount_ma5,
                "amount_ma10": amount_ma10,
                "turnover_ma5": turnover_ma5,
                "turnover_ma10": turnover_ma10,
                "chg_5d": chg_5d,
                "chg_10d": chg_10d,
                "adx": adx,
                "net_profit": net_profit,
                "net_profit_yoy": net_profit_yoy,
                "roe": roe,
                "is_holding": daily.symbol in holding_symbols,
            }

        def _apply_sql_sort(q, sort_field: str, sort_order: str):
            """在 SQL 层应用排序"""
            field_map = {
                "symbol": models.StockDaily.symbol,
                "stock_name": models.StockBasic.name,
                "name": models.StockBasic.name,
                "open": models.StockDaily.open,
                "high": models.StockDaily.high,
                "low": models.StockDaily.low,
                "close": models.StockDaily.close,
                "volume": models.StockDaily.volume,
                "amount": models.StockDaily.amount,
                "amplitude": models.StockDaily.amplitude,
                "pct_chg": models.StockDaily.pct_chg,
                "pctChg": models.StockDaily.pct_chg,
                "price_change": models.StockDaily.price_change,
                "priceChange": models.StockDaily.price_change,
                "turnover": models.StockDaily.turnover,
                "ma5": models.StockDailyIndicator.ma5,
                "ma10": models.StockDailyIndicator.ma10,
                "ma20": models.StockDailyIndicator.ma20,
                "ma30": models.StockDailyIndicator.ma30,
                "ma60": models.StockDailyIndicator.ma60,
                "vol_ma5": models.StockDailyIndicator.vol_ma5,
                "volMa5": models.StockDailyIndicator.vol_ma5,
                "vol_ma10": models.StockDailyIndicator.vol_ma10,
                "volMa10": models.StockDailyIndicator.vol_ma10,
                "turnover_ma5": models.StockDailyIndicator.turnover_ma5,
                "turnoverMa5": models.StockDailyIndicator.turnover_ma5,
                "turnover_ma10": models.StockDailyIndicator.turnover_ma10,
                "turnoverMa10": models.StockDailyIndicator.turnover_ma10,
                "float_market_cap": models.StockBasic.float_market_cap,
            }
            order_column = field_map.get(sort_field, models.StockDaily.symbol)
            if sort_order == "desc":
                return q.order_by(order_column.desc())
            return q.order_by(order_column.asc())

        # 按评分排序时必须先算完所有分数；其他字段可在 SQL 层直接分页，只评分当前页
        sort_field = query.sort_field or "symbol"
        score_sort_fields = {"score", "trend_score", "strength_score", "momentum_score"}

        if sort_field not in score_sort_fields:
            # 1. 构建选股查询并 SQL 层排序/分页
            picker_q = _apply_picker_filters(_apply_text_filters(_build_base_query()))
            picker_q = _apply_sql_sort(picker_q, sort_field, query.sort_order or "asc")
            total = picker_q.count()

            page_results = (
                picker_q
                .offset((query.page_num - 1) * query.page_size)
                .limit(query.page_size)
                .all()
            )

            # 2. 补充当前持仓股（仅第一页，避免与分页结果冲突）
            page_symbols = {row[0].symbol for row in page_results}
            missing_symbols = holding_symbols - page_symbols
            holding_results = []
            if missing_symbols and query.page_num == 1:
                remaining = query.page_size - len(page_results)
                if remaining > 0:
                    holding_q = _apply_text_filters(_build_base_query())
                    holding_q = holding_q.filter(models.StockDaily.symbol.in_(list(missing_symbols)))
                    holding_results = holding_q.limit(remaining).all()

            all_results = page_results + holding_results
            all_data = [_build_item(row) for row in all_results]

            # 流通市值过滤（仅对持仓补充项生效，选股条件已在 SQL 层处理）
            if query.float_market_cap_min is not None:
                all_data = [
                    item for item in all_data
                    if item.get("float_market_cap") is not None
                    and item["float_market_cap"] >= query.float_market_cap_min
                ]

            # 3. 只计算当前页评分
            records_by_symbol = mainwave_scorer.batch_calculate_mainwave_layers(db, all_data, trade_date)
            mainwave_scorer.batch_calculate_scores(db, all_data, trade_date, records_by_symbol)

            return all_data, total, trade_date

        # 按评分排序：回退到全量计算（仍保留结果正确性）
        picker_q = _apply_picker_filters(_apply_text_filters(_build_base_query()))
        picker_results = picker_q.all()
        picker_symbols = {row[0].symbol for row in picker_results}

        missing_symbols = holding_symbols - picker_symbols
        holding_results = []
        if missing_symbols:
            holding_q = _apply_text_filters(_build_base_query())
            holding_q = holding_q.filter(models.StockDaily.symbol.in_(list(missing_symbols)))
            holding_results = holding_q.all()

        all_results = picker_results + holding_results
        all_data = [_build_item(row) for row in all_results]

        if query.float_market_cap_min is not None:
            all_data = [
                item for item in all_data
                if item.get("float_market_cap") is not None
                and item["float_market_cap"] >= query.float_market_cap_min
            ]

        records_by_symbol = mainwave_scorer.batch_calculate_mainwave_layers(db, all_data, trade_date)
        mainwave_scorer.batch_calculate_scores(db, all_data, trade_date, records_by_symbol)

        sort_key_map = {
            "score": lambda x: x.get("score", {}).get("total", 0),
            "trend_score": lambda x: x.get("score", {}).get("trend_score", 0),
            "strength_score": lambda x: x.get("score", {}).get("strength_score", 0),
            "momentum_score": lambda x: x.get("score", {}).get("momentum_score", 0),
        }
        sort_key = sort_key_map[sort_field]
        reverse = query.sort_order == "desc"
        all_data.sort(key=sort_key, reverse=reverse)

        total = len(all_data)
        start = (query.page_num - 1) * query.page_size
        end = start + query.page_size
        data_list = all_data[start:end]

        return data_list, total, trade_date

    def get_short_term_base_pool_summary(
        self,
        db: Session,
        trade_date: Optional[str] = None,
    ) -> dict:
        """统计短线策略第 0 层股票池。"""
        if trade_date:
            actual_trade_date = trade_date
        else:
            latest_date = (
                db.query(func.max(models.StockDaily.trade_date))
                .scalar()
            )
            actual_trade_date = str(latest_date) if latest_date else date.today().strftime("%Y-%m-%d")
        formatted_date = actual_trade_date.replace("-", "")

        base_q = (
            db.query(models.StockDaily.symbol)
            .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
            .filter(models.StockDaily.trade_date == formatted_date)
        )

        filtered_q = apply_short_term_base_pool_filter(base_q, formatted_date)
        return {
            "trade_date": actual_trade_date,
            "market": "主板",
            "exclude_st": True,
            "exclude_delisted": True,
            "exclude_suspended": True,
            "min_float_market_cap": SHORT_TERM_MIN_FLOAT_MARKET_CAP,
            "total": filtered_q.count(),
        }

    def get_short_term_base_pool_list(
        self,
        db: Session,
        query: schemas.MainwavePickerQuery,
    ) -> tuple[List[dict], int, str]:
        """短线策略第 0 层股票池列表。"""
        trade_date = query.trade_date
        if not trade_date:
            latest_date = db.query(func.max(models.StockDaily.trade_date)).scalar()
            trade_date = str(latest_date) if latest_date else date.today().strftime("%Y-%m-%d")
        formatted_date = trade_date.replace("-", "")

        estimated_float_market_cap = (
            models.StockDaily.amount * 100.0 / models.StockDaily.turnover / 100000000
        )
        pct_chg_bucket_key = case(
            (models.StockDaily.pct_chg <= -9.9, -100),
            (models.StockDaily.pct_chg <= -9, -99),
            (models.StockDaily.pct_chg >= 9.9, 100),
            (models.StockDaily.pct_chg >= 9, 99),
            else_=func.floor(models.StockDaily.pct_chg),
        )

        q = (
            db.query(
                models.StockDaily,
                models.StockBasic.name.label("stock_name"),
                models.StockBasic.industry,
                models.StockBasic.market,
                models.StockBasic.area,
                models.StockDailyIndicator.ma5,
                models.StockDailyIndicator.ma10,
                models.StockDailyIndicator.ma20,
                models.StockDailyIndicator.ma30,
                models.StockDailyIndicator.ma60,
                models.StockDailyIndicator.vol_ma5,
                models.StockDailyIndicator.vol_ma10,
                models.StockDailyIndicator.amount_ma5,
                models.StockDailyIndicator.amount_ma10,
                models.StockDailyIndicator.turnover_ma5,
                models.StockDailyIndicator.turnover_ma10,
                models.StockDailyIndicator.chg_5d,
                models.StockDailyIndicator.chg_10d,
                estimated_float_market_cap.label("estimated_float_market_cap"),
            )
            .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
            .outerjoin(
                models.StockDailyIndicator,
                and_(
                    models.StockDaily.symbol == models.StockDailyIndicator.symbol,
                    models.StockDaily.trade_date == models.StockDailyIndicator.trade_date,
                ),
            )
            .filter(models.StockDaily.trade_date == formatted_date)
        )

        min_float_market_cap = (
            query.float_market_cap_min
            if query.float_market_cap_min is not None
            else SHORT_TERM_MIN_FLOAT_MARKET_CAP
        )
        q = apply_short_term_base_pool_filter(q, formatted_date, min_float_market_cap)

        if query.symbol and query.name:
            q = q.filter(
                or_(
                    models.StockBasic.symbol.like(f"%{query.symbol}%"),
                    models.StockBasic.name.like(f"%{query.name}%"),
                )
            )
        else:
            if query.symbol:
                q = q.filter(models.StockBasic.symbol.like(f"%{query.symbol}%"))
            if query.name:
                q = q.filter(models.StockBasic.name.like(f"%{query.name}%"))
        if query.pct_chg_bucket_key is not None:
            q = q.filter(pct_chg_bucket_key == query.pct_chg_bucket_key)
        elif query.pct_chg_min is not None:
            q = q.filter(models.StockDaily.pct_chg >= query.pct_chg_min)
        if query.pct_chg_bucket_key is None and query.pct_chg_max is not None:
            q = q.filter(models.StockDaily.pct_chg < query.pct_chg_max)
        if query.ma_bull:
            q = q.filter(
                models.StockDaily.close > models.StockDailyIndicator.ma5,
                models.StockDailyIndicator.ma5 > models.StockDailyIndicator.ma10,
            )
        if query.lower_boundary_first_bull:
            q = q.filter(models.StockDaily.close > models.StockDaily.open)

        sort_field = query.sort_field or "symbol"
        field_map = {
            "symbol": models.StockDaily.symbol,
            "stock_name": models.StockBasic.name,
            "name": models.StockBasic.name,
            "close": models.StockDaily.close,
            "amount": models.StockDaily.amount,
            "pct_chg": models.StockDaily.pct_chg,
            "pctChg": models.StockDaily.pct_chg,
            "turnover": models.StockDaily.turnover,
            "ma5": models.StockDailyIndicator.ma5,
            "ma10": models.StockDailyIndicator.ma10,
            "ma20": models.StockDailyIndicator.ma20,
            "float_market_cap": estimated_float_market_cap,
        }
        sort_column = field_map.get(sort_field, models.StockDaily.symbol)
        q = q.order_by(sort_column.desc() if query.sort_order == "desc" else sort_column.asc())

        def _row_to_item(row):
            (
                daily,
                stock_name,
                industry,
                market,
                area,
                ma5,
                ma10,
                ma20,
                ma30,
                ma60,
                vol_ma5,
                vol_ma10,
                amount_ma5,
                amount_ma10,
                turnover_ma5,
                turnover_ma10,
                chg_5d,
                chg_10d,
                estimated_cap,
            ) = row
            return {
                "id": daily.id,
                "trade_date": str(daily.trade_date),
                "symbol": daily.symbol,
                "stock_name": stock_name or "",
                "name": stock_name or "",
                "industry": industry or "",
                "market": market or "",
                "area": area or "",
                "float_market_cap": round(float(estimated_cap), 2) if estimated_cap is not None else None,
                "open": daily.open,
                "high": daily.high,
                "low": daily.low,
                "close": daily.close,
                "volume": daily.volume,
                "amount": daily.amount,
                "amplitude": daily.amplitude,
                "pct_chg": daily.pct_chg,
                "price_change": daily.price_change,
                "turnover": daily.turnover,
                "ma5": ma5,
                "ma10": ma10,
                "ma20": ma20,
                "ma30": ma30,
                "ma60": ma60,
                "vol_ma5": vol_ma5,
                "vol_ma10": vol_ma10,
                "amount_ma5": amount_ma5,
                "amount_ma10": amount_ma10,
                "turnover_ma5": turnover_ma5,
                "turnover_ma10": turnover_ma10,
                "chg_5d": chg_5d,
                "chg_10d": chg_10d,
            }

        if query.lower_boundary_first_bull:
            candidate_symbols = [
                row[0]
                for row in q.order_by(None)
                .with_entities(models.StockDaily.symbol)
                .all()
            ]
            records_by_symbol = _fetch_recent_daily_records(
                db,
                candidate_symbols,
                formatted_date,
            )
            boundary_by_symbol = {}
            volume_by_symbol = {}
            for symbol in candidate_symbols:
                records = records_by_symbol.get(symbol, [])
                matched, boundary = _is_near_lower_boundary_first_bull(
                    records
                )
                if matched and query.lower_boundary_volume_confirm:
                    volume_matched, volume_signal = _has_lower_boundary_volume_confirm(records)
                    if not volume_matched:
                        continue
                    volume_by_symbol[symbol] = volume_signal
                if matched:
                    boundary_by_symbol[symbol] = boundary

            matched_symbols = list(boundary_by_symbol)
            total = len(matched_symbols)
            if not matched_symbols:
                return [], 0, trade_date
            start = (query.page_num - 1) * query.page_size
            end = start + query.page_size
            rows = (
                q.filter(models.StockDaily.symbol.in_(matched_symbols))
                .offset(start)
                .limit(end - start)
                .all()
            )
            items = []
            for row in rows:
                item = _row_to_item(row)
                item["lower_boundary_signal"] = boundary_by_symbol.get(item["symbol"])
                if item["symbol"] in volume_by_symbol:
                    item["lower_boundary_volume_signal"] = volume_by_symbol[item["symbol"]]
                items.append(item)
            return items, total, trade_date

        total = q.count()
        rows = (
            q.offset((query.page_num - 1) * query.page_size)
            .limit(query.page_size)
            .all()
        )
        items = [_row_to_item(row) for row in rows]

        return items, total, trade_date

    def get_short_term_pct_chg_distribution(
        self,
        db: Session,
        query: schemas.MainwavePickerQuery,
    ) -> dict:
        """统计短线基础池的涨幅分布，每 1% 一个区间。"""
        trade_date = query.trade_date
        if not trade_date:
            latest_date = db.query(func.max(models.StockDaily.trade_date)).scalar()
            trade_date = str(latest_date) if latest_date else date.today().strftime("%Y-%m-%d")
        formatted_date = trade_date.replace("-", "")

        bucket_key = case(
            (models.StockDaily.pct_chg <= -9.9, -100),
            (models.StockDaily.pct_chg <= -9, -99),
            (models.StockDaily.pct_chg >= 9.9, 100),
            (models.StockDaily.pct_chg >= 9, 99),
            else_=func.floor(models.StockDaily.pct_chg),
        )

        q = (
            db.query(
                bucket_key.label("bucket_key"),
                func.count(models.StockDaily.id).label("stock_count"),
            )
            .join(models.StockBasic, models.StockDaily.symbol == models.StockBasic.symbol)
            .filter(
                models.StockDaily.trade_date == formatted_date,
                models.StockDaily.pct_chg.isnot(None),
            )
        )

        min_float_market_cap = (
            query.float_market_cap_min
            if query.float_market_cap_min is not None
            else SHORT_TERM_MIN_FLOAT_MARKET_CAP
        )
        q = apply_short_term_base_pool_filter(q, formatted_date, min_float_market_cap)

        if query.symbol and query.name:
            q = q.filter(
                or_(
                    models.StockBasic.symbol.like(f"%{query.symbol}%"),
                    models.StockBasic.name.like(f"%{query.name}%"),
                )
            )
        else:
            if query.symbol:
                q = q.filter(models.StockBasic.symbol.like(f"%{query.symbol}%"))
            if query.name:
                q = q.filter(models.StockBasic.name.like(f"%{query.name}%"))

        rows = (
            q.group_by(bucket_key)
            .order_by(bucket_key)
            .all()
        )

        buckets = []
        total = 0
        for bucket_key_value, stock_count in rows:
            key = int(bucket_key_value)
            count = int(stock_count or 0)
            total += count
            if key == -100:
                buckets.append({
                    "bucket_key": key,
                    "bucket_start": None,
                    "bucket_end": -9.9,
                    "pct_chg_min": None,
                    "pct_chg_max": -9.9,
                    "label": "跌停",
                    "count": count,
                })
                continue
            if key == -99:
                buckets.append({
                    "bucket_key": key,
                    "bucket_start": -9.9,
                    "bucket_end": -9,
                    "pct_chg_min": -9.9,
                    "pct_chg_max": -9,
                    "label": "-9%到跌停",
                    "count": count,
                })
                continue
            if key == 99:
                buckets.append({
                    "bucket_key": key,
                    "bucket_start": 9,
                    "bucket_end": 9.9,
                    "pct_chg_min": 9,
                    "pct_chg_max": 9.9,
                    "label": "9%到涨停",
                    "count": count,
                })
                continue
            if key == 100:
                buckets.append({
                    "bucket_key": key,
                    "bucket_start": 9.9,
                    "bucket_end": None,
                    "pct_chg_min": 9.9,
                    "pct_chg_max": None,
                    "label": "涨停",
                    "count": count,
                })
                continue
            start = key
            buckets.append({
                "bucket_key": key,
                "bucket_start": start,
                "bucket_end": start + 1,
                "pct_chg_min": start,
                "pct_chg_max": start + 1,
                "label": f"{start}%~{start + 1}%",
                "count": count,
            })

        return {
            "trade_date": trade_date,
            "bucket_size": 1,
            "total": total,
            "list": buckets,
        }

    def get_batch(self, db: Session, symbols: List[str]) -> List[models.StockBasic]:
        """批量查询"""
        return db.query(models.StockBasic).filter(models.StockBasic.symbol.in_(symbols)).all()

    def create(self, db: Session, obj_in: schemas.StockBasicCreate) -> models.StockBasic:
        """创建（不自动 commit，由调用方统一提交）"""
        db_obj = models.StockBasic(**obj_in.model_dump())
        db.add(db_obj)
        return db_obj

    def update(self, db: Session, obj_in: schemas.StockBasicUpdate) -> Optional[models.StockBasic]:
        """更新（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_id(db, obj_in.id)
        if db_obj:
            update_data = obj_in.model_dump(exclude={"id"})
            for key, value in update_data.items():
                if value is not None:
                    setattr(db_obj, key, value)
        return db_obj

    def upsert(self, db: Session, obj_in: schemas.StockBasicCreate) -> models.StockBasic:
        """存在则更新，不存在则插入（不自动 commit，由调用方统一提交）"""
        existing = self.get_by_symbol(db, obj_in.symbol)
        if existing:
            update_data = obj_in.model_dump(exclude={"symbol"})
            for key, value in update_data.items():
                if value is not None:
                    setattr(existing, key, value)
            return existing
        else:
            return self.create(db, obj_in)

    def update_industry_detail(self, db: Session, symbol: str, industry_detail: str) -> bool:
        """更新单只股票的细分行业（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_symbol(db, symbol)
        if db_obj:
            db_obj.industry_detail = industry_detail
            return True
        return False

    def update_industry_detail_batch(self, db: Session, items: list[dict]) -> dict:
        """批量更新细分行业（不自动 commit，由调用方统一提交）

        items: [{'symbol': '000001', 'industry_detail': '金融业-货币金融服务'}, ...]
        """
        if not items:
            return {"success": 0, "failed": 0}

        symbols = [d["symbol"] for d in items]
        existing = {
            r.symbol: r
            for r in db.query(models.StockBasic)
            .filter(models.StockBasic.symbol.in_(symbols))
            .all()
        }

        success = 0
        failed = 0
        for data in items:
            symbol = data.get("symbol")
            industry_detail = data.get("industry_detail")
            db_obj = existing.get(symbol)
            if db_obj and industry_detail is not None:
                db_obj.industry_detail = industry_detail
                success += 1
            else:
                failed += 1

        return {"success": success, "failed": failed}

    def upsert_batch(self, db: Session, obj_list: list[schemas.StockBasicCreate]) -> dict:
        """批量 upsert（使用 INSERT ... ON DUPLICATE KEY UPDATE，不自动 commit）"""
        if not obj_list:
            return {"success": 0, "failed": 0}

        from sqlalchemy.dialects.mysql import insert

        records = [obj.model_dump() for obj in obj_list]
        total = len(records)
        success = 0
        failed = 0
        batch_size = 500

        for i in range(0, total, batch_size):
            chunk = records[i:i + batch_size]
            try:
                upsert_stmt = insert(models.StockBasic).values(chunk)
                update_dict = {
                    k: upsert_stmt.inserted[k]
                    for k in upsert_stmt.inserted.keys()
                    if k not in ("id", "symbol")
                }
                upsert_stmt = upsert_stmt.on_duplicate_key_update(**update_dict)
                db.execute(upsert_stmt)
                success += len(chunk)
            except Exception as exc:
                import logging, traceback
                logging.getLogger(__name__).error(
                    '[STOCK_BASIC_BATCH] 批量写入失败 (batch %d-%d): %s', i, i + len(chunk), exc
                )
                logging.getLogger(__name__).error(traceback.format_exc())
                db.rollback()
                failed += len(chunk)

        return {"success": success, "failed": failed}

    def delete(self, db: Session, id: int) -> bool:
        """删除（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_id(db, id)
        if db_obj:
            db.delete(db_obj)
            return True
        return False


stock_basic_crud = StockBasicCRUD()


# ==================== 股票日线数据 ====================


class StockDailyCRUD:
    """股票日线数据CRUD"""

    def get_by_id(self, db: Session, id: int) -> Optional[models.StockDaily]:
        """根据ID查询"""
        return db.query(models.StockDaily).filter(models.StockDaily.id == id).first()

    def get_by_symbol(self, db: Session, symbol: str) -> List[models.StockDaily]:
        """根据股票代码查询"""
        return db.query(models.StockDaily).filter(models.StockDaily.symbol == symbol).all()

    def get_by_date(self, db: Session, trade_date: str) -> List[models.StockDaily]:
        """根据交易日期查询"""
        return db.query(models.StockDaily).filter(models.StockDaily.trade_date == trade_date).all()


    def get_batch(self, db: Session, symbols: List[str]) -> List[models.StockDaily]:
        """批量查询"""
        return db.query(models.StockDaily).filter(models.StockDaily.symbol.in_(symbols)).all()

    def _get_pre_close(self, db: Session, symbol: str, trade_date) -> Optional[float]:
        """获取前一日收盘价"""
        prev = (
            db.query(models.StockDaily)
            .filter(
                and_(
                    models.StockDaily.symbol == symbol,
                    models.StockDaily.trade_date < trade_date,
                )
            )
            .order_by(models.StockDaily.trade_date.desc())
            .first()
        )
        return prev.close if prev else None

    def _fill_calculated_fields(self, db: Session, data: dict) -> dict:
        """自动计算涨跌额、涨跌幅、振幅（仅当字段为空且存在必要价格数据时）"""
        close = data.get("close")
        high = data.get("high")
        low = data.get("low")
        symbol = data.get("symbol")
        trade_date = data.get("trade_date")

        if close is None or high is None or low is None or symbol is None or trade_date is None:
            return data

        # 若三个字段都已提供，无需计算
        if (
            data.get("price_change") is not None
            and data.get("pct_chg") is not None
            and data.get("amplitude") is not None
        ):
            return data

        pre_close = self._get_pre_close(db, symbol, trade_date)
        if pre_close:
            if data.get("price_change") is None:
                data["price_change"] = round(close - pre_close, 4)
            if data.get("pct_chg") is None:
                data["pct_chg"] = round((close - pre_close) / pre_close * 100, 4)
            if data.get("amplitude") is None:
                data["amplitude"] = round((high - low) / pre_close * 100, 4)
        else:
            if data.get("price_change") is None:
                data["price_change"] = 0.0
            if data.get("pct_chg") is None:
                data["pct_chg"] = 0.0
            if data.get("amplitude") is None:
                data["amplitude"] = 0.0
        return data

    def create(self, db: Session, obj_in: schemas.StockDailyCreate) -> models.StockDaily:
        """创建（不自动 commit，由调用方统一提交）"""
        data = self._fill_calculated_fields(db, obj_in.model_dump())
        db_obj = models.StockDaily(**data)
        db.add(db_obj)
        return db_obj

    def create_batch(self, db: Session, obj_list: List[schemas.StockDailyCreate]) -> int:
        """批量创建（不自动 commit，由调用方统一提交）"""
        db_objs = []
        for obj in obj_list:
            data = self._fill_calculated_fields(db, obj.model_dump())
            db_objs.append(models.StockDaily(**data))
        db.add_all(db_objs)
        return len(db_objs)

    def upsert(self, db: Session, obj_in: schemas.StockDailyCreate) -> models.StockDaily:
        """存在则更新，不存在则插入（不自动 commit，由调用方统一提交）"""
        existing = (
            db.query(models.StockDaily)
            .filter(
                and_(
                    models.StockDaily.trade_date == obj_in.trade_date,
                    models.StockDaily.symbol == obj_in.symbol,
                )
            )
            .first()
        )
        if existing:
            update_data = obj_in.model_dump(exclude={"id", "trade_date", "symbol"})

            # 若更新时未提供计算字段，但提供了价格数据，则自动计算
            close = update_data.get("close") if update_data.get("close") is not None else existing.close
            high = update_data.get("high") if update_data.get("high") is not None else existing.high
            low = update_data.get("low") if update_data.get("low") is not None else existing.low

            if close is not None and high is not None and low is not None and (
                update_data.get("price_change") is None
                or update_data.get("pct_chg") is None
                or update_data.get("amplitude") is None
            ):
                pre_close = self._get_pre_close(db, existing.symbol, existing.trade_date)
                if pre_close:
                    if update_data.get("price_change") is None:
                        update_data["price_change"] = round(close - pre_close, 4)
                    if update_data.get("pct_chg") is None:
                        update_data["pct_chg"] = round((close - pre_close) / pre_close * 100, 4)
                    if update_data.get("amplitude") is None:
                        update_data["amplitude"] = round((high - low) / pre_close * 100, 4)
                else:
                    if update_data.get("price_change") is None:
                        update_data["price_change"] = 0.0
                    if update_data.get("pct_chg") is None:
                        update_data["pct_chg"] = 0.0
                    if update_data.get("amplitude") is None:
                        update_data["amplitude"] = 0.0

            for key, value in update_data.items():
                if value is not None:
                    setattr(existing, key, value)
            return existing
        else:
            data = self._fill_calculated_fields(db, obj_in.model_dump())
            db_obj = models.StockDaily(**data)
            db.add(db_obj)
            return db_obj

    def update(self, db: Session, obj_in: schemas.StockDailyUpdate) -> Optional[models.StockDaily]:
        """更新（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_id(db, obj_in.id)
        if db_obj:
            update_data = obj_in.model_dump(exclude={"id"})
            for key, value in update_data.items():
                if value is not None:
                    setattr(db_obj, key, value)
        return db_obj

    def delete(self, db: Session, id: int) -> bool:
        """删除（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_id(db, id)
        if db_obj:
            db.delete(db_obj)
            return True
        return False

    def get_trade_dates(self, db: Session) -> list:
        """获取所有交易日期列表（升序）"""
        rows = (
            db.query(models.StockDaily.trade_date)
            .distinct()
            .order_by(models.StockDaily.trade_date.asc())
            .all()
        )
        return [r[0] for r in rows]


stock_daily_crud = StockDailyCRUD()


# ==================== 股票日线指标 ====================


class StockDailyIndicatorCRUD:
    """股票日线指标CRUD"""

    def get_by_symbol_date(
        self, db: Session, symbol: str, trade_date: date
    ) -> Optional[models.StockDailyIndicator]:
        """根据股票代码和交易日期查询"""
        return (
            db.query(models.StockDailyIndicator)
            .filter(
                and_(
                    models.StockDailyIndicator.symbol == symbol,
                    models.StockDailyIndicator.trade_date == trade_date,
                )
            )
            .first()
        )

    def get_by_symbol(self, db: Session, symbol: str) -> List[models.StockDailyIndicator]:
        """根据股票代码查询"""
        return (
            db.query(models.StockDailyIndicator)
            .filter(models.StockDailyIndicator.symbol == symbol)
            .order_by(models.StockDailyIndicator.trade_date.desc())
            .all()
        )

    def get_by_date(self, db: Session, trade_date: date) -> List[models.StockDailyIndicator]:
        """根据交易日期查询"""
        return (
            db.query(models.StockDailyIndicator)
            .filter(models.StockDailyIndicator.trade_date == trade_date)
            .all()
        )

    def create_or_update(
        self, db: Session, symbol: str, trade_date: date, indicator_data: dict
    ) -> models.StockDailyIndicator:
        """存在则更新，不存在则插入（不自动 commit，由调用方统一提交）"""
        existing = self.get_by_symbol_date(db, symbol, trade_date)
        if existing:
            for key, value in indicator_data.items():
                if value is not None:
                    setattr(existing, key, value)
            return existing
        else:
            db_obj = models.StockDailyIndicator(
                symbol=symbol,
                trade_date=trade_date,
                **indicator_data
            )
            db.add(db_obj)
            return db_obj

    def create_or_update_batch(
        self, db: Session, items: List[dict], batch_size: int = 500
    ) -> dict:
        """批量创建或更新（使用 INSERT ... ON DUPLICATE KEY UPDATE，不自动 commit）"""
        if not items:
            return {"success": 0, "failed": 0}

        from sqlalchemy.dialects.mysql import insert

        records = []
        for item in items:
            record = dict(item)
            records.append(record)

        total = len(records)
        success = 0
        failed = 0

        # 只更新本批**实际提供**的列：insert_stmt.inserted 会暴露整张表的所有列，
        # 若照单全收，未提供的列会被写成 NULL，且会在 ON DUPLICATE KEY UPDATE 里
        # 引用一个根本没出现在字段列表中的列（MySQL 报 Unknown column 'new.xxx'）。
        provided_keys = set()
        for record in records:
            provided_keys.update(record.keys())

        for i in range(0, total, batch_size):
            chunk = records[i:i + batch_size]
            try:
                upsert_stmt = insert(models.StockDailyIndicator).values(chunk)
                update_dict = {
                    k: upsert_stmt.inserted[k]
                    for k in provided_keys
                    if k not in ("id", "symbol", "trade_date", "created_at", "updated_at")
                }
                upsert_stmt = upsert_stmt.on_duplicate_key_update(**update_dict)
                db.execute(upsert_stmt)
                success += len(chunk)
            except Exception as exc:
                import logging, traceback
                logging.getLogger(__name__).error(
                    '[INDICATOR_BATCH] 批量写入失败 (batch %d-%d): %s', i, i + len(chunk), exc
                )
                logging.getLogger(__name__).error(traceback.format_exc())
                try:
                    db_err = SessionLocal()
                    crud.system_error_log_crud.create(
                        db_err,
                        schemas.SystemErrorLogCreate(
                            level='error', source='indicator_batch', trace_id=None,
                            message=f'批量写入失败 (batch {i}-{i + len(chunk)}): {exc}'[:1000],
                            detail=traceback.format_exc()[:4000],
                        )
                    )
                    db_err.commit()
                    db_err.close()
                except Exception as exc:
                    logger.warning('[CRUD] 写入 system_error_log 失败: %s', exc)
                db.rollback()
                failed += len(chunk)

        return {"success": success, "failed": failed}


stock_daily_indicator_crud = StockDailyIndicatorCRUD()


# ==================== 持仓交易记录 ====================


class PortfolioTradeCRUD:
    """持仓交易记录 CRUD"""

    def get_by_id(self, db: Session, id: int) -> Optional[models.PortfolioTrade]:
        """根据 ID 查询"""
        return db.query(models.PortfolioTrade).filter(models.PortfolioTrade.id == id).first()

    def get_list(
        self,
        db: Session,
        query: schemas.PortfolioTradeQuery,
    ) -> tuple[List[models.PortfolioTrade], int]:
        """分页查询"""
        filters = []
        if query.symbol:
            filters.append(models.PortfolioTrade.symbol == query.symbol)
        if query.trade_type:
            filters.append(models.PortfolioTrade.trade_type == query.trade_type)

        total = db.query(func.count(models.PortfolioTrade.id))
        if filters:
            total = total.filter(and_(*filters))
        total = total.scalar()

        stmt = db.query(models.PortfolioTrade)
        if filters:
            stmt = stmt.filter(and_(*filters))
        stmt = (
            stmt.order_by(models.PortfolioTrade.trade_date.desc())
            .offset((query.page_num - 1) * query.page_size)
            .limit(query.page_size)
        )
        list_data = stmt.all()
        return list_data, total

    def get_all(self, db: Session) -> List[models.PortfolioTrade]:
        """查询全部交易记录"""
        return db.query(models.PortfolioTrade).order_by(models.PortfolioTrade.trade_date.asc()).all()

    def get_by_symbol(self, db: Session, symbol: str) -> List[models.PortfolioTrade]:
        """根据股票代码查询交易记录"""
        return (
            db.query(models.PortfolioTrade)
            .filter(models.PortfolioTrade.symbol == symbol)
            .order_by(models.PortfolioTrade.trade_date.asc(), models.PortfolioTrade.id.asc())
            .all()
        )

    def create(self, db: Session, obj_in: schemas.PortfolioTradeCreate) -> models.PortfolioTrade:
        """创建交易记录（不自动 commit，由调用方统一提交）"""
        data = obj_in.model_dump()
        if data.get('amount') is None and data.get('price') and data.get('quantity'):
            data['amount'] = round(data['price'] * data['quantity'], 4)
        db_obj = models.PortfolioTrade(**data)
        db.add(db_obj)
        return db_obj

    def update(self, db: Session, id: int, data: dict) -> Optional[models.PortfolioTrade]:
        """更新交易记录（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_id(db, id)
        if not db_obj:
            return None
        for k, v in data.items():
            if v is not None:
                setattr(db_obj, k, v)
        return db_obj

    def delete(self, db: Session, id: int) -> bool:
        """删除交易记录（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_id(db, id)
        if db_obj:
            db.delete(db_obj)
            return True
        return False


portfolio_trade_crud = PortfolioTradeCRUD()


# ==================== 清仓盈亏记录 ====================


class PortfolioClosedCRUD:
    """清仓盈亏记录 CRUD"""

    def get_list(
        self,
        db: Session,
        page_num: int = 1,
        page_size: int = 10,
    ) -> tuple[List[models.PortfolioClosed], int]:
        """分页查询"""
        total = db.query(func.count(models.PortfolioClosed.id)).scalar()
        stmt = (
            db.query(models.PortfolioClosed)
            .order_by(models.PortfolioClosed.close_date.desc())
            .offset((page_num - 1) * page_size)
            .limit(page_size)
        )
        list_data = stmt.all()
        return list_data, total

    def get_all(self, db: Session) -> List[models.PortfolioClosed]:
        """查询全部清仓记录"""
        return db.query(models.PortfolioClosed).order_by(models.PortfolioClosed.close_date.desc()).all()

    def create(self, db: Session, data: dict) -> models.PortfolioClosed:
        """创建清仓记录（不自动 commit，由调用方统一提交）"""
        db_obj = models.PortfolioClosed(**data)
        db.add(db_obj)
        return db_obj

    def delete_by_symbol(self, db: Session, symbol: str) -> bool:
        """根据股票代码删除清仓记录（不自动 commit，由调用方统一提交）"""
        db.query(models.PortfolioClosed).filter(models.PortfolioClosed.symbol == symbol).delete()
        return True

    def delete_all(self, db: Session) -> bool:
        """清空全部清仓记录（调用方需在同一事务中统一 commit）"""
        db.query(models.PortfolioClosed).delete()
        return True


portfolio_closed_crud = PortfolioClosedCRUD()


# ==================== 每日持仓明细 ====================


class PortfolioDailyPositionCRUD:
    """每日持仓明细 CRUD"""

    def get_list(self, db: Session) -> List[models.PortfolioDailyPosition]:
        """查询全部，按日期和代码排序"""
        return (
            db.query(models.PortfolioDailyPosition)
            .order_by(
                models.PortfolioDailyPosition.trade_date.asc(),
                models.PortfolioDailyPosition.symbol.asc(),
            )
            .all()
        )

    def get_by_date(self, db: Session, trade_date: date) -> List[models.PortfolioDailyPosition]:
        """根据日期查询当日所有持仓"""
        return (
            db.query(models.PortfolioDailyPosition)
            .filter(models.PortfolioDailyPosition.trade_date == trade_date)
            .all()
        )

    def get_latest_date(self, db: Session) -> Optional[date]:
        """获取最新记录的日期"""
        row = (
            db.query(models.PortfolioDailyPosition.trade_date)
            .order_by(models.PortfolioDailyPosition.trade_date.desc())
            .first()
        )
        return row[0] if row else None

    def create_batch(self, db: Session, items: List[dict]) -> int:
        """批量插入（调用方需先清空表，并在同一事务中统一 commit）"""
        for start in range(0, len(items), 1000):
            db.execute(insert(models.PortfolioDailyPosition), items[start:start + 1000])
        return len(items)

    def delete_all(self, db: Session) -> bool:
        """清空全部记录（调用方需在同一事务中统一 commit）"""
        db.query(models.PortfolioDailyPosition).delete()
        return True

    def delete_from_date(self, db: Session, from_date: date) -> bool:
        """删除指定日期及之后的每日持仓明细（调用方需统一 commit）"""
        db.query(models.PortfolioDailyPosition).filter(
            models.PortfolioDailyPosition.trade_date >= from_date
        ).delete(synchronize_session=False)
        return True


portfolio_daily_position_crud = PortfolioDailyPositionCRUD()


# ==================== 每日资产汇总 ====================


class PortfolioDailySummaryCRUD:
    """每日资产汇总 CRUD"""

    def get_list(self, db: Session) -> List[models.PortfolioDailySummary]:
        """查询全部，按日期升序"""
        return (
            db.query(models.PortfolioDailySummary)
            .order_by(models.PortfolioDailySummary.trade_date.asc())
            .all()
        )

    def get_by_date(self, db: Session, trade_date: date) -> Optional[models.PortfolioDailySummary]:
        """根据日期查询"""
        return (
            db.query(models.PortfolioDailySummary)
            .filter(models.PortfolioDailySummary.trade_date == trade_date)
            .first()
        )

    def get_latest(self, db: Session) -> Optional[models.PortfolioDailySummary]:
        """获取最新一天的汇总"""
        return (
            db.query(models.PortfolioDailySummary)
            .order_by(models.PortfolioDailySummary.trade_date.desc())
            .first()
        )

    def create_batch(self, db: Session, items: List[dict]) -> int:
        """批量插入（调用方需先清空表，并在同一事务中统一 commit）"""
        for start in range(0, len(items), 1000):
            db.execute(insert(models.PortfolioDailySummary), items[start:start + 1000])
        return len(items)

    def delete_all(self, db: Session) -> bool:
        """清空全部记录（调用方需在同一事务中统一 commit）"""
        db.query(models.PortfolioDailySummary).delete()
        return True

    def delete_from_date(self, db: Session, from_date: date) -> bool:
        """删除指定日期及之后的每日资产汇总（调用方需统一 commit）"""
        db.query(models.PortfolioDailySummary).filter(
            models.PortfolioDailySummary.trade_date >= from_date
        ).delete(synchronize_session=False)
        return True


portfolio_daily_summary_crud = PortfolioDailySummaryCRUD()


# ==================== 持仓快照 ====================


class PortfolioPositionCRUD:
    """持仓快照 CRUD"""

    def get_by_symbol(self, db: Session, symbol: str, group: str = None) -> Optional[models.PortfolioPosition]:
        """根据股票代码查询持仓快照（group 为 None 时不限分组）"""
        query = db.query(models.PortfolioPosition).filter(models.PortfolioPosition.symbol == symbol)
        if group:
            query = query.filter(models.PortfolioPosition.group == group)
        return query.first()

    def get_list(self, db: Session, group: Optional[str] = None) -> List[models.PortfolioPosition]:
        """查询持仓快照列表"""
        stmt = db.query(models.PortfolioPosition)
        if group:
            stmt = stmt.filter(models.PortfolioPosition.group == group)
        return stmt.order_by(models.PortfolioPosition.unrealized_pnl.desc()).all()

    def upsert(self, db: Session, data: dict) -> models.PortfolioPosition:
        """更新或插入持仓快照（不自动 commit，由调用方统一提交）"""
        symbol = data['symbol']
        group = data.get('group', 'default')
        db_obj = self.get_by_symbol(db, symbol, group)
        if db_obj:
            for key, value in data.items():
                setattr(db_obj, key, value)
        else:
            db_obj = models.PortfolioPosition(**data)
            db.add(db_obj)
        db.flush()
        return db_obj

    def upsert_batch(self, db: Session, items: List[dict]) -> None:
        """批量 upsert 持仓快照（不自动 commit，由调用方统一提交）"""
        if not items:
            return
        symbols = [d['symbol'] for d in items]
        existing = {
            r.symbol: r
            for r in db.query(models.PortfolioPosition)
            .filter(models.PortfolioPosition.symbol.in_(symbols))
            .all()
        }
        for data in items:
            symbol = data['symbol']
            db_obj = existing.get(symbol)
            if db_obj:
                for key, value in data.items():
                    setattr(db_obj, key, value)
            else:
                db.add(models.PortfolioPosition(**data))
        db.flush()

    def delete_by_symbol(self, db: Session, symbol: str, group: str = None) -> bool:
        """根据股票代码删除持仓快照（group 为 None 时不限分组，不自动 commit）"""
        query = db.query(models.PortfolioPosition).filter(models.PortfolioPosition.symbol == symbol)
        if group:
            query = query.filter(models.PortfolioPosition.group == group)
        query.delete()
        return True

    def delete_all(self, db: Session) -> int:
        """清空所有持仓快照（不自动 commit，由调用方统一提交）"""
        return db.query(models.PortfolioPosition).delete()

    def get_alerts(self, db: Session) -> List[models.PortfolioPosition]:
        """获取触发止损/止盈预警的持仓"""
        return (
            db.query(models.PortfolioPosition)
            .filter(
                models.PortfolioPosition.quantity > 0,
                models.PortfolioPosition.alert_triggered == 0,
                models.PortfolioPosition.current_price.isnot(None),
                or_(
                    and_(
                        models.PortfolioPosition.stop_loss_price.isnot(None),
                        models.PortfolioPosition.current_price <= models.PortfolioPosition.stop_loss_price
                    ),
                    and_(
                        models.PortfolioPosition.take_profit_price.isnot(None),
                        models.PortfolioPosition.current_price >= models.PortfolioPosition.take_profit_price
                    )
                )
            )
            .all()
        )

    def mark_alert_triggered(self, db: Session, id: int) -> bool:
        """标记预警已触发（不自动 commit，由调用方统一提交）"""
        db_obj = db.query(models.PortfolioPosition).filter(models.PortfolioPosition.id == id).first()
        if db_obj:
            db_obj.alert_triggered = 1
            return True
        return False


portfolio_position_crud = PortfolioPositionCRUD()


# ==================== 持仓配置 ====================


class PortfolioConfigCRUD:
    """持仓配置 CRUD"""

    def get_or_create(self, db: Session) -> models.PortfolioConfig:
        """获取配置，不存在则创建默认值（不自动 commit，由调用方统一提交）"""
        config = db.query(models.PortfolioConfig).first()
        if not config:
            config = models.PortfolioConfig(
                initial_capital=35000.0,
                commission_rate=0.000235,
                stamp_tax_rate=0.0005,
                transfer_rate=0.00001,
            )
            db.add(config)
        return config

    def update(
        self,
        db: Session,
        initial_capital: float,
        commission_rate: Optional[float] = None,
        stamp_tax_rate: Optional[float] = None,
        transfer_rate: Optional[float] = None,
    ) -> models.PortfolioConfig:
        """更新持仓配置（不自动 commit，由调用方统一提交）"""
        config = self.get_or_create(db)
        config.initial_capital = initial_capital
        if commission_rate is not None:
            config.commission_rate = commission_rate
        if stamp_tax_rate is not None:
            config.stamp_tax_rate = stamp_tax_rate
        if transfer_rate is not None:
            config.transfer_rate = transfer_rate
        return config


portfolio_config_crud = PortfolioConfigCRUD()


# ==================== 财务指标 ====================


class StockFinancialIndicatorCRUD:
    """财务指标 CRUD（仅保留最新一期，以 symbol 为唯一键）"""

    def get_by_symbol(self, db: Session, symbol: str) -> Optional[models.StockFinancialIndicator]:
        """根据股票代码查询"""
        return (
            db.query(models.StockFinancialIndicator)
            .filter(models.StockFinancialIndicator.symbol == symbol)
            .first()
        )

    def get_list(
        self,
        db: Session,
        query: schemas.StockFinancialIndicatorQuery,
    ) -> tuple[List[models.StockFinancialIndicator], int]:
        """分页查询，支持指标范围过滤"""
        from sqlalchemy import distinct

        # JOIN stock_basic 以支持 industry / market 过滤
        stmt = db.query(models.StockFinancialIndicator, models.StockBasic).outerjoin(
            models.StockBasic,
            models.StockFinancialIndicator.symbol == models.StockBasic.symbol
        )

        filters = []
        if query.symbol:
            filters.append(models.StockFinancialIndicator.symbol.like(f"%{query.symbol}%"))
        if query.name:
            filters.append(models.StockFinancialIndicator.name.like(f"%{query.name}%"))
        if query.industry:
            filters.append(models.StockBasic.industry == query.industry)
        if query.market:
            filters.append(models.StockBasic.market == query.market)

        # 指标范围过滤
        field_map = {
            "roe": models.StockFinancialIndicator.roe,
            "gross_profit_ratio": models.StockFinancialIndicator.gross_profit_ratio,
            "net_profit_ratio": models.StockFinancialIndicator.net_profit_ratio,
            "net_profit_yoy": models.StockFinancialIndicator.net_profit_yoy,
            "revenue_yoy": models.StockFinancialIndicator.revenue_yoy,
            "debt_ratio": models.StockFinancialIndicator.debt_ratio,
        }
        range_filters = {
            "roe": (query.roe_min, query.roe_max),
            "gross_profit_ratio": (query.gross_profit_ratio_min, query.gross_profit_ratio_max),
            "net_profit_ratio": (query.net_profit_ratio_min, query.net_profit_ratio_max),
            "net_profit_yoy": (query.net_profit_yoy_min, query.net_profit_yoy_max),
            "revenue_yoy": (query.revenue_yoy_min, query.revenue_yoy_max),
            "debt_ratio": (query.debt_ratio_min, query.debt_ratio_max),
        }
        for field, (min_val, max_val) in range_filters.items():
            col = field_map[field]
            if min_val is not None:
                filters.append(col >= min_val)
            if max_val is not None:
                filters.append(col <= max_val)

        if filters:
            stmt = stmt.filter(and_(*filters))

        # 排序
        sort_col = field_map.get(query.sort_field, models.StockFinancialIndicator.roe)
        if query.sort_order == "asc":
            stmt = stmt.order_by(sort_col.asc())
        else:
            stmt = stmt.order_by(sort_col.desc())

        total = stmt.with_entities(func.count(distinct(models.StockFinancialIndicator.symbol))).scalar()

        results = (
            stmt.offset((query.page_num - 1) * query.page_size)
            .limit(query.page_size)
            .all()
        )

        list_data = []
        for fin, basic in results:
            fin.industry = basic.industry if basic else None
            fin.market = basic.market if basic else None
            list_data.append(fin)

        return list_data, total

    def create(self, db: Session, obj_in: schemas.StockFinancialIndicatorCreate) -> models.StockFinancialIndicator:
        """创建（不自动 commit，由调用方统一提交）"""
        db_obj = models.StockFinancialIndicator(**obj_in.model_dump())
        db.add(db_obj)
        return db_obj

    def upsert(self, db: Session, obj_in: schemas.StockFinancialIndicatorCreate) -> models.StockFinancialIndicator:
        """存在则更新，不存在则插入（不自动 commit，由调用方统一提交）"""
        existing = self.get_by_symbol(db, obj_in.symbol)
        if existing:
            update_data = obj_in.model_dump(exclude={"symbol"})
            for key, value in update_data.items():
                if value is not None:
                    setattr(existing, key, value)
            return existing
        else:
            return self.create(db, obj_in)

    def upsert_batch(self, db: Session, obj_list: list[schemas.StockFinancialIndicatorCreate]) -> dict:
        """批量 upsert（使用 INSERT ... ON DUPLICATE KEY UPDATE，不自动 commit）"""
        if not obj_list:
            return {"success": 0, "failed": 0}

        from sqlalchemy.dialects.mysql import insert

        records = [obj.model_dump() for obj in obj_list]
        total = len(records)
        success = 0
        failed = 0
        batch_size = 500

        for i in range(0, total, batch_size):
            chunk = records[i:i + batch_size]
            try:
                upsert_stmt = insert(models.StockFinancialIndicator).values(chunk)
                update_dict = {
                    k: upsert_stmt.inserted[k]
                    for k in upsert_stmt.inserted.keys()
                    if k not in ("id", "symbol")
                }
                upsert_stmt = upsert_stmt.on_duplicate_key_update(**update_dict)
                db.execute(upsert_stmt)
                success += len(chunk)
            except Exception as exc:
                import logging, traceback
                logging.getLogger(__name__).error(
                    '[FINANCIAL_INDICATOR_BATCH] 批量写入失败 (batch %d-%d): %s', i, i + len(chunk), exc
                )
                logging.getLogger(__name__).error(traceback.format_exc())
                db.rollback()
                failed += len(chunk)

        return {"success": success, "failed": failed}


stock_financial_indicator_crud = StockFinancialIndicatorCRUD()


# ==================== 同步任务日志 ====================


class SyncJobLogCRUD:
    """同步任务日志 CRUD"""

    def create(self, db: Session, obj_in: schemas.SyncJobLogCreate) -> models.SyncJobLog:
        """创建同步任务日志（不自动 commit，由调用方统一提交）"""
        db_obj = models.SyncJobLog(
            job_type=obj_in.job_type,
            trigger_type=obj_in.trigger_type,
            status='running',
            trade_date=obj_in.trade_date,
        )
        db.add(db_obj)
        db.flush()
        return db_obj

    def get_by_id(self, db: Session, id: int) -> Optional[models.SyncJobLog]:
        return db.query(models.SyncJobLog).filter(models.SyncJobLog.id == id).first()

    def get_list(
        self,
        db: Session,
        query: schemas.SyncJobLogQuery,
    ) -> tuple[List[models.SyncJobLog], int]:
        from datetime import timedelta
        from sqlalchemy import and_

        filters = []
        if query.job_type:
            filters.append(models.SyncJobLog.job_type == query.job_type)
        if query.status:
            filters.append(models.SyncJobLog.status == query.status)
        if query.trigger_type:
            filters.append(models.SyncJobLog.trigger_type == query.trigger_type)
        if query.days:
            cutoff = datetime.now() - timedelta(days=query.days)
            filters.append(models.SyncJobLog.started_at >= cutoff)

        total = db.query(func.count(models.SyncJobLog.id))
        if filters:
            total = total.filter(and_(*filters))
        total = total.scalar()

        stmt = db.query(models.SyncJobLog)
        if filters:
            stmt = stmt.filter(and_(*filters))
        stmt = stmt.order_by(models.SyncJobLog.started_at.desc()).offset(
            (query.page_num - 1) * query.page_size
        ).limit(query.page_size)
        return stmt.all(), total

    def finish(
        self,
        db: Session,
        log_id: int,
        status: str,
        success_count: int = 0,
        failed_count: int = 0,
        skipped_count: int = 0,
        total_count: int = 0,
        trade_date: Optional[str] = None,
        error_message: Optional[str] = None,
        extra_info: Optional[str] = None,
    ) -> Optional[models.SyncJobLog]:
        """更新同步任务日志状态（不自动 commit，由调用方统一提交）"""
        db_obj = self.get_by_id(db, log_id)
        if not db_obj:
            return None
        db_obj.status = status
        db_obj.ended_at = datetime.now()
        if db_obj.started_at:
            db_obj.duration_seconds = int((db_obj.ended_at - db_obj.started_at).total_seconds())
        db_obj.success_count = success_count
        db_obj.failed_count = failed_count
        db_obj.skipped_count = skipped_count
        db_obj.total_count = total_count
        if trade_date is not None:
            db_obj.trade_date = trade_date
        if error_message is not None:
            db_obj.error_message = error_message
        if extra_info is not None:
            db_obj.extra_info = extra_info
        return db_obj


sync_job_log_crud = SyncJobLogCRUD()


# ==================== 系统日志 ====================


class SystemErrorLogCRUD:
    """系统错误日志 CRUD"""

    def create(self, db: Session, obj_in: schemas.SystemErrorLogCreate) -> models.SystemErrorLog:
        """创建系统错误日志（不自动 commit，由调用方统一提交）"""
        db_obj = models.SystemErrorLog(
            level=obj_in.level,
            source=obj_in.source,
            trace_id=obj_in.trace_id,
            message=obj_in.message,
            detail=obj_in.detail,
        )
        db.add(db_obj)
        return db_obj

    def get_list(
        self,
        db: Session,
        query: schemas.SystemErrorLogQuery,
    ) -> tuple[List[models.SystemErrorLog], int]:
        from datetime import timedelta

        filters = []
        if query.level:
            filters.append(models.SystemErrorLog.level == query.level)
        if query.source:
            filters.append(models.SystemErrorLog.source == query.source)
        if query.days:
            cutoff = datetime.now() - timedelta(days=query.days)
            filters.append(models.SystemErrorLog.created_at >= cutoff)

        total = db.query(func.count(models.SystemErrorLog.id))
        if filters:
            total = total.filter(and_(*filters))
        total = total.scalar()

        stmt = db.query(models.SystemErrorLog)
        if filters:
            stmt = stmt.filter(and_(*filters))
        stmt = stmt.order_by(models.SystemErrorLog.created_at.desc()).offset(
            (query.page_num - 1) * query.page_size
        ).limit(query.page_size)
        return stmt.all(), total


class SystemOperationLogCRUD:
    """系统操作日志 CRUD"""

    def create(self, db: Session, obj_in: schemas.SystemOperationLogCreate) -> models.SystemOperationLog:
        """创建系统操作日志（不自动 commit，由调用方统一提交）"""
        db_obj = models.SystemOperationLog(
            operation_type=obj_in.operation_type,
            operator=obj_in.operator,
            target_type=obj_in.target_type,
            target_id=obj_in.target_id,
            detail=obj_in.detail,
            result=obj_in.result,
        )
        db.add(db_obj)
        return db_obj

    def get_list(
        self,
        db: Session,
        query: schemas.SystemOperationLogQuery,
    ) -> tuple[List[models.SystemOperationLog], int]:
        from datetime import timedelta

        filters = []
        if query.operation_type:
            filters.append(models.SystemOperationLog.operation_type == query.operation_type)
        if query.days:
            cutoff = datetime.now() - timedelta(days=query.days)
            filters.append(models.SystemOperationLog.created_at >= cutoff)

        total = db.query(func.count(models.SystemOperationLog.id))
        if filters:
            total = total.filter(and_(*filters))
        total = total.scalar()

        stmt = db.query(models.SystemOperationLog)
        if filters:
            stmt = stmt.filter(and_(*filters))
        stmt = stmt.order_by(models.SystemOperationLog.created_at.desc()).offset(
            (query.page_num - 1) * query.page_size
        ).limit(query.page_size)
        return stmt.all(), total


system_error_log_crud = SystemErrorLogCRUD()
system_operation_log_crud = SystemOperationLogCRUD()


# ==================== 股票停牌信息 ====================


class StockSuspensionCRUD:
    """股票停牌信息CRUD"""

    def create(self, db: Session, obj_in: schemas.StockSuspensionCreate) -> models.StockSuspension:
        """创建停牌记录（不自动 commit，由调用方统一提交）"""
        db_obj = models.StockSuspension(
            symbol=obj_in.symbol,
            name=obj_in.name,
            suspend_date=obj_in.suspend_date,
            resume_date=obj_in.resume_date,
            reason=obj_in.reason,
        )
        db.add(db_obj)
        return db_obj

    def get_by_symbol_and_date(self, db: Session, symbol: str, suspend_date: date) -> Optional[models.StockSuspension]:
        """根据股票代码和停牌日期查询"""
        return db.query(models.StockSuspension).filter(
            models.StockSuspension.symbol == symbol,
            models.StockSuspension.suspend_date == suspend_date,
        ).first()

    def get_active_suspensions(self, db: Session, trade_date: date) -> List[models.StockSuspension]:
        """获取指定日期仍在停牌中的记录（suspend_date <= trade_date 且 resume_date 为空或 > trade_date）"""
        return db.query(models.StockSuspension).filter(
            models.StockSuspension.suspend_date <= trade_date,
            or_(
                models.StockSuspension.resume_date.is_(None),
                models.StockSuspension.resume_date > trade_date,
            ),
        ).all()

    def get_active_symbols(self, db: Session, trade_date: date) -> List[str]:
        """获取指定日期仍在停牌中的股票代码列表"""
        rows = db.query(models.StockSuspension.symbol).filter(
            models.StockSuspension.suspend_date <= trade_date,
            or_(
                models.StockSuspension.resume_date.is_(None),
                models.StockSuspension.resume_date > trade_date,
            ),
        ).distinct().all()
        return [r[0] for r in rows]

    def upsert(self, db: Session, obj_in: schemas.StockSuspensionCreate) -> models.StockSuspension:
        """存在则更新，不存在则创建（不自动 commit，由调用方统一提交）"""
        existing = self.get_by_symbol_and_date(db, obj_in.symbol, obj_in.suspend_date)
        if existing:
            existing.name = obj_in.name or existing.name
            existing.resume_date = obj_in.resume_date or existing.resume_date
            existing.reason = obj_in.reason or existing.reason
            return existing
        return self.create(db, obj_in)

    def upsert_batch(self, db: Session, items: List[schemas.StockSuspensionCreate]) -> dict:
        """批量 upsert 停牌记录（不自动 commit，由调用方统一提交）"""
        if not items:
            return {'success': 0, 'failed': 0}
        from sqlalchemy.dialects.mysql import insert
        stmt = insert(models.StockSuspension).values([
            {
                'symbol': item.symbol,
                'name': item.name,
                'suspend_date': item.suspend_date,
                'resume_date': item.resume_date,
                'reason': item.reason,
            }
            for item in items
        ])
        upsert_stmt = stmt.on_duplicate_key_update(
            name=stmt.inserted.name,
            resume_date=stmt.inserted.resume_date,
            reason=stmt.inserted.reason,
        )
        try:
            db.execute(upsert_stmt)
            return {'success': len(items), 'failed': 0}
        except Exception as exc:
            logger.error('[CRUD] 批量 upsert 停牌记录失败: %s', exc)
            db_err = SessionLocal()
            try:
                db_err.add(models.SystemErrorLog(
                    level='error', source='suspension_upsert_batch', trace_id=None,
                    message=f'批量 upsert 停牌记录失败: {exc}'[:1000],
                    detail=traceback.format_exc()[:4000],
                ))
                db_err.commit()
            except Exception as err_exc:
                logger.warning('[CRUD] 写入 system_error_log 失败: %s', err_exc)
            finally:
                db_err.close()
            return {'success': 0, 'failed': len(items)}

    def delete_all(self, db: Session) -> int:
        """清空所有停牌记录（不自动 commit，由调用方统一提交）"""
        count = db.query(models.StockSuspension).delete()
        return count


stock_suspension_crud = StockSuspensionCRUD()


# ==================== 板块/ETF信息 ====================


class BoardInfoCRUD:
    """板块/ETF信息 CRUD"""

    def get_by_code(self, db: Session, code: str) -> Optional[models.BoardInfo]:
        """根据代码查询"""
        return db.query(models.BoardInfo).filter(models.BoardInfo.code == code).first()

    def get_list(
        self,
        db: Session,
        query: schemas.BoardInfoQuery,
    ) -> tuple[List[dict], int]:
        """分页查询，支持 category 过滤、名称模糊搜索和日期筛选

        返回每个板块在指定交易日（或最新）的涨跌幅。
        """
        stmt = db.query(models.BoardInfo)
        filters = []
        if query.category:
            filters.append(models.BoardInfo.category == query.category)
        if query.keyword:
            filters.append(or_(models.BoardInfo.name.like(f'%{query.keyword}%'),
                               models.BoardInfo.code == query.keyword))
        if filters:
            stmt = stmt.filter(and_(*filters))

        total = stmt.with_entities(func.count(models.BoardInfo.code)).scalar() or 0
        board_list = (
            stmt.order_by(models.BoardInfo.category, models.BoardInfo.code)
            .offset((query.page_num - 1) * query.page_size)
            .limit(query.page_size)
            .all()
        )

        if not board_list:
            return [], total

        codes = [b.code for b in board_list]

        # 查询各板块成分股数
        cnt_rows = (
            db.query(models.BoardConstituent.board_code, func.count(models.BoardConstituent.id))
            .filter(models.BoardConstituent.board_code.in_(codes))
            .group_by(models.BoardConstituent.board_code)
            .all()
        )
        const_cnt = {r[0]: r[1] for r in cnt_rows}
        level_cnt_rows = (
            db.query(models.StockSectorLevel.board_code, func.count(models.StockSectorLevel.symbol))
            .filter(models.StockSectorLevel.board_code.in_(codes))
            .group_by(models.StockSectorLevel.board_code).all()
        )
        const_cnt.update({code: count for code, count in level_cnt_rows})

        # 构建日线查询：指定日期则查该日期，否则取最新 10 条
        daily_query = db.query(
            models.BoardDaily.id.label('id'),
            func.row_number().over(
                partition_by=models.BoardDaily.code,
                order_by=models.BoardDaily.trade_date.desc(),
            ).label('rank'),
        ).filter(models.BoardDaily.code.in_(codes))
        if query.trade_date:
            daily_query = daily_query.filter(
                models.BoardDaily.trade_date <= query.trade_date
            )
        ranked = daily_query.subquery()
        all_dailies = (db.query(models.BoardDaily)
                       .join(ranked, models.BoardDaily.id == ranked.c.id)
                       .filter(ranked.c.rank <= 10)
                       .order_by(models.BoardDaily.code, models.BoardDaily.trade_date.desc())
                       .all())

        daily_by_code = defaultdict(list)
        for d in all_dailies:
            if len(daily_by_code[d.code]) < 10:
                daily_by_code[d.code].append(d)

        # 如果指定了交易日，用该日期的数据作为 latest；否则用第 0 条（最新）
        result = []
        for b in board_list:
            dailies = daily_by_code.get(b.code, [])
            if query.trade_date and dailies:
                # 找到指定交易日那一条作为 latest
                latest = next(
                    (d for d in dailies if str(d.trade_date) == query.trade_date),
                    dailies[0],
                )
            else:
                latest = dailies[0] if dailies else None

            stats = {
                'latest_close': latest.close if latest else None,
                'latest_pct_chg': latest.pct_chg if latest else None,
                'latest_trade_date': str(latest.trade_date) if latest else None,
                'amount': latest.amount if latest else None,
                'chg_5d': None,
                'chg_10d': None,
            }

            # 5日/10日涨幅：从 latest 往前推
            if latest and query.trade_date:
                # 有指定日期时，找该日期当天及之前的记录
                idx = next(
                    (i for i, d in enumerate(dailies) if str(d.trade_date) == str(latest.trade_date)),
                    None,
                )
                if idx is not None:
                    if idx + 4 < len(dailies) and dailies[idx + 4].close:
                        stats['chg_5d'] = round(
                            (latest.close - dailies[idx + 4].close) / dailies[idx + 4].close * 100, 2
                        )
                    if idx + 9 < len(dailies) and dailies[idx + 9].close:
                        stats['chg_10d'] = round(
                            (latest.close - dailies[idx + 9].close) / dailies[idx + 9].close * 100, 2
                        )
            else:
                # 无指定日期：dailies[0] 就是最新，直接按索引取
                if len(dailies) >= 5 and dailies[4].close:
                    stats['chg_5d'] = round(
                        (dailies[0].close - dailies[4].close) / dailies[4].close * 100, 2
                    )
                if len(dailies) >= 10 and dailies[9].close:
                    stats['chg_10d'] = round(
                        (dailies[0].close - dailies[9].close) / dailies[9].close * 100, 2
                    )

            result.append({
                'code': b.code,
                'name': b.name,
                'category': b.category,
                'exchange': b.exchange,
                'source': b.source,
                'constituent_count': const_cnt.get(b.code, 0),
                **stats,
            })

        return result, total

    def get_by_category(self, db: Session, category: str) -> List[models.BoardInfo]:
        """根据类型查询全部"""
        return db.query(models.BoardInfo).filter(models.BoardInfo.category == category).all()

    def upsert_batch(self, db: Session, obj_list: List[schemas.BoardInfoCreate]) -> dict:
        """批量 upsert（以 code 为唯一键，不自动 commit，由调用方统一提交）"""
        created = 0
        updated = 0
        for obj in obj_list:
            existing = self.get_by_code(db, obj.code)
            if existing:
                update_data = obj.model_dump(exclude={'code'})
                for key, value in update_data.items():
                    if value is not None:
                        setattr(existing, key, value)
                updated += 1
            else:
                db_obj = models.BoardInfo(**obj.model_dump())
                db.add(db_obj)
                created += 1
        return {'created': created, 'updated': updated}


board_info_crud = BoardInfoCRUD()


# ==================== 板块/ETF成分股 ====================


class BoardConstituentCRUD:
    """板块/ETF成分股 CRUD"""

    def get_by_board(self, db: Session, board_code: str) -> List:
        """根据板块代码查询成分股，含最新行情（过滤退市股）"""
        from sqlalchemy import and_

        # 最新交易日
        latest_date = db.query(func.max(models.StockDaily.trade_date)).scalar()

        return (
            db.query(
                models.BoardConstituent.constituent_symbol,
                models.BoardConstituent.name,
                models.StockDaily.trade_date,
                models.StockDaily.open,
                models.StockDaily.high,
                models.StockDaily.low,
                models.StockDaily.close,
                models.StockDaily.pct_chg,
                models.StockDaily.volume,
                models.StockDaily.amount,
                models.BoardConstituent.update_date,
            )
            .outerjoin(
                models.StockDaily,
                and_(
                    models.BoardConstituent.constituent_symbol == models.StockDaily.symbol,
                    models.StockDaily.trade_date == latest_date,
                )
            )
            .filter(models.BoardConstituent.board_code == board_code)
            .filter(models.BoardConstituent.name.notlike('%退'))
            .all()
        )

    def get_boards_by_symbol(self, db: Session, symbol: str) -> List[models.BoardInfo]:
        """根据个股代码查询所属板块信息（JOIN board_info）"""
        return (
            db.query(models.BoardInfo)
            .join(
                models.BoardConstituent,
                models.BoardInfo.code == models.BoardConstituent.board_code,
            )
            .filter(models.BoardConstituent.constituent_symbol == symbol)
            .all()
        )

    def upsert(self, db: Session, obj_in: schemas.BoardConstituentCreate) -> tuple[models.BoardConstituent, bool]:
        """单条 upsert（存在则更新，不存在则插入），返回 (对象, 是否新建)"""
        existing = (
            db.query(models.BoardConstituent)
            .filter(
                and_(
                    models.BoardConstituent.board_code == obj_in.board_code,
                    models.BoardConstituent.constituent_symbol == obj_in.constituent_symbol,
                )
            )
            .first()
        )
        if existing:
            if obj_in.update_date is not None:
                existing.update_date = obj_in.update_date
            if obj_in.name is not None:
                existing.name = obj_in.name
            return existing, False
        else:
            db_obj = models.BoardConstituent(**obj_in.model_dump())
            db.add(db_obj)
            return db_obj, True

    def upsert_batch(self, db: Session, obj_list: List[schemas.BoardConstituentCreate]) -> dict:
        """批量 upsert（不自动 commit，由调用方统一提交）"""
        created = 0
        updated = 0
        for obj in obj_list:
            _, is_created = self.upsert(db, obj)
            if is_created:
                created += 1
            else:
                updated += 1
        return {'created': created, 'updated': updated}

    def delete_by_board(self, db: Session, board_code: str) -> int:
        """删除指定板块的所有成分股（全量更新前清空，不自动 commit，由调用方统一提交）"""
        count = (
            db.query(models.BoardConstituent)
            .filter(models.BoardConstituent.board_code == board_code)
            .delete()
        )
        return count


board_constituent_crud = BoardConstituentCRUD()


# ==================== 板块/ETF日线 ====================


class BoardDailyCRUD:
    """板块/ETF日线 CRUD"""

    def get_by_code(
        self,
        db: Session,
        code: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        page_num: int = 1,
        page_size: int = 100,
    ) -> tuple[List[models.BoardDaily], int]:
        """根据代码查询日线，支持日期范围"""
        stmt = db.query(models.BoardDaily).filter(models.BoardDaily.code == code)
        if start_date:
            stmt = stmt.filter(models.BoardDaily.trade_date >= start_date)
        if end_date:
            stmt = stmt.filter(models.BoardDaily.trade_date <= end_date)

        total = stmt.with_entities(func.count(models.BoardDaily.id)).scalar() or 0
        list_data = (
            stmt.order_by(models.BoardDaily.trade_date.desc())
            .offset((page_num - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return list_data, total

    def get_by_date(self, db: Session, trade_date: str) -> List[models.BoardDaily]:
        """根据交易日期查询全部板块日线"""
        return (
            db.query(models.BoardDaily)
            .filter(models.BoardDaily.trade_date == trade_date)
            .all()
        )

    def get_latest_by_code(self, db: Session, code: str) -> Optional[models.BoardDaily]:
        """获取某板块最新一天的日线"""
        return (
            db.query(models.BoardDaily)
            .filter(models.BoardDaily.code == code)
            .order_by(models.BoardDaily.trade_date.desc())
            .first()
        )

    def upsert_batch(self, db: Session, records: List[dict], batch_size: int = 500) -> dict:
        """批量 upsert（INSERT ... ON DUPLICATE KEY UPDATE，不自动 commit，由调用方统一提交）"""
        if not records:
            return {'success': 0, 'failed': 0}

        from sqlalchemy.dialects.mysql import insert

        total = len(records)
        success = 0
        failed = 0

        for i in range(0, total, batch_size):
            chunk = records[i:i + batch_size]
            try:
                upsert_stmt = insert(models.BoardDaily).values(chunk)
                update_dict = {
                    k: upsert_stmt.inserted[k]
                    for k in upsert_stmt.inserted.keys()
                    if k not in ('id', 'trade_date', 'code')
                }
                upsert_stmt = upsert_stmt.on_duplicate_key_update(**update_dict)
                db.execute(upsert_stmt)
                success += len(chunk)
            except Exception as exc:
                import logging, traceback
                logging.getLogger(__name__).error(
                    '[BOARD_DAILY_BATCH] 批量写入失败 (batch %d-%d): %s', i, i + len(chunk), exc
                )
                logging.getLogger(__name__).error(traceback.format_exc())
                try:
                    db_err = SessionLocal()
                    crud.system_error_log_crud.create(
                        db_err,
                        schemas.SystemErrorLogCreate(
                            level='error', source='board_daily_batch', trace_id=None,
                            message=f'批量写入失败 (batch {i}-{i + len(chunk)}): {exc}'[:1000],
                            detail=traceback.format_exc()[:4000],
                        )
                    )
                    db_err.commit()
                    db_err.close()
                except Exception as exc:
                    logger.warning('[CRUD] 写入 system_error_log 失败: %s', exc)
                db.rollback()
                failed += len(chunk)

        return {'success': success, 'failed': failed}


board_daily_crud = BoardDailyCRUD()


# ==================== 公司概况 ====================


class StockCompanyProfileCRUD:
    """公司概况 CRUD"""

    def get_by_symbol(self, db: Session, symbol: str) -> Optional[models.StockCompanyProfile]:
        """根据股票代码查询"""
        return db.query(models.StockCompanyProfile).filter(models.StockCompanyProfile.symbol == symbol).first()

    def create_or_update(self, db: Session, obj_in: schemas.StockCompanyProfileCreate) -> models.StockCompanyProfile:
        """存在则更新，不存在则插入（不自动 commit，由调用方统一提交）"""
        existing = self.get_by_symbol(db, obj_in.symbol)
        if existing:
            update_data = obj_in.model_dump(exclude={'symbol'})
            for key, value in update_data.items():
                if value is not None:
                    setattr(existing, key, value)
            return existing
        else:
            db_obj = models.StockCompanyProfile(**obj_in.model_dump())
            db.add(db_obj)
            return db_obj


stock_company_profile_crud = StockCompanyProfileCRUD()


# ==================== 交易日历 ====================


class TradeCalendarCRUD:
    """交易日历 CRUD"""

    def get_latest(self, db: Session) -> Optional[date]:
        """获取最近一个交易日（16:00 前取前一天，16:00 后取当天）"""
        now = datetime.now()
        # 16:00 之前认为当天数据尚未生成，取前一个交易日
        cutoff_date = date.today() if now.hour >= 16 else date.today() - timedelta(days=1)
        row = (
            db.query(models.TradeCalendar)
            .filter(
                models.TradeCalendar.is_trading_day == 1,
                models.TradeCalendar.trade_date <= cutoff_date,
            )
            .order_by(models.TradeCalendar.trade_date.desc())
            .first()
        )
        return row.trade_date if row else None

    def get_by_year(self, db: Session, year: int) -> List[models.TradeCalendar]:
        """获取某年的交易日历"""
        return (
            db.query(models.TradeCalendar)
            .filter(models.TradeCalendar.year == year)
            .order_by(models.TradeCalendar.trade_date.asc())
            .all()
        )

    def create_batch(self, db: Session, items: List[dict]) -> int:
        """批量插入（ON DUPLICATE KEY UPDATE）"""
        from sqlalchemy.dialects.mysql import insert
        if not items:
            return 0
        stmt = insert(models.TradeCalendar).values(items)
        stmt = stmt.on_duplicate_key_update(
            is_trading_day=stmt.inserted.is_trading_day,
            year=stmt.inserted.year,
            quarter=stmt.inserted.quarter,
            month=stmt.inserted.month,
            week=stmt.inserted.week,
            weekday=stmt.inserted.weekday,
            is_weekend=stmt.inserted.is_weekend,
        )
        db.execute(stmt)
        db.commit()
        return len(items)


trade_calendar_crud = TradeCalendarCRUD()


# ==================== 访客日志 ====================


class VisitorLogCRUD:
    """访客日志 CRUD"""

    def create(self, db: Session, data: dict) -> models.VisitorLog:
        """创建访客日志（不自动 commit，由调用方统一提交）"""
        db_obj = models.VisitorLog(**data)
        db.add(db_obj)
        return db_obj

    def get_list(
        self,
        db: Session,
        query: schemas.VisitorLogQuery,
    ) -> tuple[List[models.VisitorLog], int]:
        """分页查询访客日志"""
        from datetime import timedelta

        filters = []
        if query.ip_address:
            filters.append(models.VisitorLog.ip_address == query.ip_address)
        if query.days:
            cutoff = datetime.now() - timedelta(days=query.days)
            filters.append(models.VisitorLog.created_at >= cutoff)

        total = db.query(func.count(models.VisitorLog.id))
        if filters:
            total = total.filter(and_(*filters))
        total = total.scalar()

        stmt = db.query(models.VisitorLog)
        if filters:
            stmt = stmt.filter(and_(*filters))
        stmt = stmt.order_by(models.VisitorLog.created_at.desc()).offset(
            (query.page_num - 1) * query.page_size
        ).limit(query.page_size)
        return stmt.all(), total


visitor_log_crud = VisitorLogCRUD()


# ==================== 回测 ====================


class BacktestRunCRUD:
    """回测运行 CRUD"""

    def create(self, db: Session, obj_in: schemas.BacktestCreate) -> models.BacktestRun:
        """创建回测（不自动 commit，由调用方统一提交）"""
        from datetime import datetime as _datetime
        start_date = _datetime.strptime(obj_in.start_date, '%Y-%m-%d').date()
        end_date = None
        if obj_in.end_date:
            end_date = _datetime.strptime(obj_in.end_date, '%Y-%m-%d').date()
        db_obj = models.BacktestRun(
            start_date=start_date,
            end_date=end_date,
            current_date=start_date,
            initial_capital=obj_in.initial_capital or 40000,
            cash=obj_in.initial_capital or 40000,
            ai_model=obj_in.ai_model or 'deepseek-v4-pro',
        )
        db.add(db_obj)
        db.flush()
        return db_obj

    def get_by_id(self, db: Session, run_id: int) -> Optional[models.BacktestRun]:
        return db.query(models.BacktestRun).filter(models.BacktestRun.id == run_id).first()

    def get_list(
        self,
        db: Session,
        query: schemas.BacktestQuery,
    ) -> tuple[List[models.BacktestRun], int]:
        stmt = db.query(models.BacktestRun)
        if query.status:
            stmt = stmt.filter(models.BacktestRun.status == query.status)
        total = stmt.with_entities(func.count(models.BacktestRun.id)).scalar() or 0
        list_data = (
            stmt.order_by(models.BacktestRun.created_at.desc())
            .offset((query.page_num - 1) * query.page_size)
            .limit(query.page_size)
            .all()
        )
        return list_data, total

    def update_state(
        self,
        db: Session,
        run_id: int,
        current_date: date,
        cash: float,
        total_market_value: float,
        status: Optional[str] = None,
    ) -> Optional[models.BacktestRun]:
        db_obj = self.get_by_id(db, run_id)
        if not db_obj:
            return None
        db_obj.current_date = current_date
        db_obj.cash = cash
        db_obj.total_market_value = total_market_value
        total_asset = float(cash) + float(total_market_value)
        initial = float(db_obj.initial_capital)
        db_obj.total_return_pct = round((total_asset - initial) / initial * 100, 4) if initial > 0 else 0
        if status:
            db_obj.status = status
        return db_obj

    def delete(self, db: Session, run_id: int) -> bool:
        db.query(models.BacktestTrade).filter(models.BacktestTrade.run_id == run_id).delete()
        db.query(models.BacktestDailySnapshot).filter(models.BacktestDailySnapshot.run_id == run_id).delete()
        db.query(models.BacktestDecisionLog).filter(models.BacktestDecisionLog.run_id == run_id).delete()
        db.query(models.BacktestTask).filter(models.BacktestTask.run_id == run_id).delete()
        db.query(models.BacktestRun).filter(models.BacktestRun.id == run_id).delete()
        return True


class BacktestTradeCRUD:
    """回测交易记录 CRUD"""

    def create(self, db: Session, run_id: int, data: dict) -> models.BacktestTrade:
        """创建交易记录（不自动 commit，由调用方统一提交）"""
        db_obj = models.BacktestTrade(run_id=run_id, **data)
        db.add(db_obj)
        return db_obj

    def create_batch(self, db: Session, run_id: int, items: List[dict]) -> List[models.BacktestTrade]:
        if not items:
            return []
        db_objs = []
        for item in items:
            db_obj = models.BacktestTrade(run_id=run_id, **item)
            db.add(db_obj)
            db_objs.append(db_obj)
        return db_objs

    def get_by_run_id(
        self,
        db: Session,
        run_id: int,
        page_num: int = 1,
        page_size: int = 100,
    ) -> tuple[List[models.BacktestTrade], int]:
        stmt = db.query(models.BacktestTrade).filter(models.BacktestTrade.run_id == run_id)
        total = stmt.with_entities(func.count(models.BacktestTrade.id)).scalar() or 0
        list_data = (
            stmt.order_by(models.BacktestTrade.trade_date.desc(), models.BacktestTrade.id.desc())
            .offset((page_num - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return list_data, total


class BacktestDailySnapshotCRUD:
    """回测每日快照 CRUD"""

    def create(self, db: Session, run_id: int, data: dict) -> models.BacktestDailySnapshot:
        db_obj = models.BacktestDailySnapshot(run_id=run_id, **data)
        db.add(db_obj)
        return db_obj

    def get_by_run_id(
        self,
        db: Session,
        run_id: int,
        page_num: int = 1,
        page_size: int = 100,
    ) -> tuple[List[models.BacktestDailySnapshot], int]:
        stmt = db.query(models.BacktestDailySnapshot).filter(models.BacktestDailySnapshot.run_id == run_id)
        total = stmt.with_entities(func.count(models.BacktestDailySnapshot.id)).scalar() or 0
        list_data = (
            stmt.order_by(models.BacktestDailySnapshot.trade_date.asc())
            .offset((page_num - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return list_data, total


class BacktestDecisionLogCRUD:
    """回测 AI 决策日志 CRUD"""

    def create(self, db: Session, run_id: int, data: dict) -> models.BacktestDecisionLog:
        db_obj = models.BacktestDecisionLog(run_id=run_id, **data)
        db.add(db_obj)
        return db_obj

    def get_by_run_id(
        self,
        db: Session,
        run_id: int,
        page_num: int = 1,
        page_size: int = 100,
    ) -> tuple[List[models.BacktestDecisionLog], int]:
        stmt = db.query(models.BacktestDecisionLog).filter(models.BacktestDecisionLog.run_id == run_id)
        total = stmt.with_entities(func.count(models.BacktestDecisionLog.id)).scalar() or 0
        list_data = (
            stmt.order_by(models.BacktestDecisionLog.trade_date.asc())
            .offset((page_num - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return list_data, total


class BacktestPromptSegmentCRUD:
    """回测提示词分段 CRUD"""

    def list_active(self, db: Session) -> List[models.BacktestPromptSegment]:
        return (
            db.query(models.BacktestPromptSegment)
            .filter(models.BacktestPromptSegment.is_active == 1)
            .order_by(
                models.BacktestPromptSegment.sort_order.asc(),
                models.BacktestPromptSegment.id.asc(),
            )
            .all()
        )

    def get_by_key(self, db: Session, segment_key: str) -> Optional[models.BacktestPromptSegment]:
        return (
            db.query(models.BacktestPromptSegment)
            .filter(models.BacktestPromptSegment.segment_key == segment_key)
            .first()
        )

    def update_content(self, db: Session, segment_key: str, content: str) -> Optional[models.BacktestPromptSegment]:
        db_obj = self.get_by_key(db, segment_key)
        if not db_obj:
            return None
        if not db_obj.editable:
            raise ValueError(f'分段 {segment_key} 受保护，不允许修改')
        db_obj.content = content
        db.add(db_obj)
        return db_obj


class BacktestPromptVersionCRUD:
    """回测提示词版本快照 CRUD"""

    def list_all(self, db: Session) -> List[models.BacktestPromptVersion]:
        return (
            db.query(models.BacktestPromptVersion)
            .order_by(models.BacktestPromptVersion.version.desc())
            .all()
        )

    def get_by_version(self, db: Session, version: int) -> Optional[models.BacktestPromptVersion]:
        return (
            db.query(models.BacktestPromptVersion)
            .filter(models.BacktestPromptVersion.version == version)
            .first()
        )

    def max_version(self, db: Session) -> int:
        row = db.query(func.max(models.BacktestPromptVersion.version)).scalar()
        return int(row) if row else 0

    def create(self, db: Session, version: int, note: Optional[str], segments_json: str) -> models.BacktestPromptVersion:
        db_obj = models.BacktestPromptVersion(
            version=version,
            note=note,
            segments_json=segments_json,
        )
        db.add(db_obj)
        return db_obj


backtest_run_crud = BacktestRunCRUD()
backtest_trade_crud = BacktestTradeCRUD()
backtest_snapshot_crud = BacktestDailySnapshotCRUD()
backtest_decision_log_crud = BacktestDecisionLogCRUD()
backtest_prompt_segment_crud = BacktestPromptSegmentCRUD()
backtest_prompt_version_crud = BacktestPromptVersionCRUD()
