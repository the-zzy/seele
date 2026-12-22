"""收盘后短线策略：按确认的四层规则从日线库生成候选池。"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from math import isclose
from threading import Lock
from time import monotonic

from sqlalchemy import func
from sqlalchemy.orm import Session

from app import models

LAYER_KEYS = ("layer0", "layer1", "layer2", "layer3")
_TEXT_FIELDS = {"symbol", "name", "trade_date"}
_CACHE_TTL_SECONDS = 600
_CACHE_MAX_DATES = 6

_pool_cache: dict[date, tuple[float, tuple[int, int], dict]] = {}
_pool_cache_lock = Lock()


def _number(value):
    return float(value) if value is not None else None


def _ge(left: float, right: float) -> bool:
    return left > right or isclose(left, right, rel_tol=0, abs_tol=1e-10)


def _empty_pool(trade_date=None, prev_date=None) -> dict:
    return {
        "trade_date": trade_date.isoformat() if trade_date else None,
        "prev_trade_date": prev_date.isoformat() if prev_date else None,
        "counts": {key: 0 for key in LAYER_KEYS},
        "bull_counts": {"all": 0, "2": 0, "3": 0, "4": 0, "5": 0},
        "layers": {index: [] for index in range(len(LAYER_KEYS))},
    }


def _bull_streak(opens, closes) -> int:
    """从信号日向前数连续阳线（收盘 ≥ 开盘）的天数，最多数到 9 天。"""
    streak = 0
    for open_price, close_price in zip(reversed(opens), reversed(closes)):
        if open_price is None or close_price is None or close_price < open_price:
            break
        streak += 1
    return streak


def _build_row(today, name, averages, prev, bull_streak=0) -> dict:
    prev_pct_chg = _number(prev.pct_chg) if prev is not None else None
    volume_ratio = None
    if (prev is not None and today.volume is not None and prev.volume is not None
            and prev.volume > 0):
        volume_ratio = round(float(today.volume) / float(prev.volume), 4)

    return {
        "symbol": today.symbol,
        "name": name,
        "trade_date": today.trade_date.isoformat(),
        "open": _number(today.open),
        "high": _number(today.high),
        "low": _number(today.low),
        "close": _number(today.close),
        "price_change": _number(today.price_change),
        "pct_chg": _number(today.pct_chg),
        "amplitude": _number(today.amplitude),
        "volume": _number(today.volume),
        "amount": _number(today.amount),
        "turnover": _number(today.turnover),
        "ma3": round(averages[0], 4) if averages else None,
        "ma5": round(averages[1], 4) if averages else None,
        "ma6": round(averages[2], 4) if averages else None,
        "ma9": round(averages[3], 4) if averages else None,
        "prev_pct_chg": prev_pct_chg,
        "volume_ratio": volume_ratio,
        "bull_streak": bull_streak,
    }


def _build_pool(db: Session, trade_date: date) -> dict:
    daily = models.StockDaily
    basic = models.StockBasic

    prev_date = (db.query(func.max(daily.trade_date))
                 .filter(daily.trade_date < trade_date).scalar())
    base = (db.query(daily, basic.name)
            .join(basic, daily.symbol == basic.symbol)
            .filter(daily.trade_date == trade_date,
                    basic.market == "主板",
                    basic.symbol.op("REGEXP")(r"^(00|60)[0-9]{4}$"),
                    basic.name.isnot(None), basic.name != "",
                    func.upper(basic.name).notlike("%ST%"),
                    basic.name.notlike("%ＳＴ%"),
                    daily.close > 0, daily.turnover > 2,
                    daily.amount > 100000000)
            .all())
    pool = _empty_pool(trade_date, prev_date)
    if not base:
        return pool

    symbols = [row.symbol for row, _ in base]
    # 与研究脚本一致：在最近 170 个日历日里取每股最近 9 个有效日线。
    ranked = (db.query(daily.symbol.label("symbol"), daily.trade_date.label("trade_date"),
                       daily.close.label("close"), daily.open.label("open"),
                       func.row_number().over(partition_by=daily.symbol,
                                              order_by=daily.trade_date.desc()).label("rn"))
              .filter(daily.symbol.in_(symbols),
                      daily.trade_date >= trade_date - timedelta(days=170),
                      daily.trade_date <= trade_date).subquery())
    history = (db.query(ranked.c.symbol, ranked.c.close, ranked.c.open)
               .filter(ranked.c.rn <= 9)
               .order_by(ranked.c.symbol, ranked.c.rn.desc()).all())
    closes = defaultdict(list)
    opens = defaultdict(list)
    for symbol, close, open_price in history:
        closes[symbol].append(_number(close))
        opens[symbol].append(_number(open_price))

    prev_by_symbol = {}
    if prev_date is not None:
        prev_by_symbol = {row.symbol: row for row in
                          db.query(daily).filter(daily.trade_date == prev_date,
                                                 daily.symbol.in_(symbols)).all()}

    layers = pool["layers"]
    for today, name in base:
        values = closes[today.symbol]
        averages = None
        if len(values) == 9 and all(value is not None and value > 0 for value in values):
            averages = (
                sum(values[-3:]) / 3,
                sum(values[-5:]) / 5,
                sum(values[-6:]) / 6,
                sum(values) / 9,
            )

        prev = prev_by_symbol.get(today.symbol)
        streak = _bull_streak(opens[today.symbol], values)
        row = _build_row(today, name, averages, prev, streak)
        layers[0].append(row)
        if averages is None:
            continue

        ma3, ma5, ma6, ma9 = averages
        if not (_ge(values[-1], ma5) and _ge(ma3, ma6) and _ge(ma6, ma9)):
            continue
        layers[1].append(row)

        if today.pct_chg is None or today.pct_chg < 0:
            continue
        layers[2].append(row)

        if (prev is None or prev.pct_chg is None or prev.pct_chg < 0
                or today.open is None or today.open <= 0
                or prev.open is None or prev.open <= 0
                or prev.close is None or prev.close < prev.open
                or today.close < today.open
                or today.volume is None or today.volume <= 0
                or prev.volume is None or prev.volume <= 0
                or today.volume < prev.volume * Decimal("0.8")):
            continue
        layers[3].append(row)

    pool["counts"] = {key: len(layers[index]) for index, key in enumerate(LAYER_KEYS)}
    final_rows = layers[3]
    pool["bull_counts"] = {
        "all": len(final_rows),
        "2": sum(1 for row in final_rows if row["bull_streak"] == 2),
        "3": sum(1 for row in final_rows if row["bull_streak"] == 3),
        "4": sum(1 for row in final_rows if row["bull_streak"] == 4),
        "5": sum(1 for row in final_rows if row["bull_streak"] >= 5),
    }
    return pool


def _data_signature(db: Session, trade_date: date) -> tuple[int, int]:
    """用当日行数和最大 id 判断缓存是否已经过期（同步过程中会持续增长）。"""
    count, max_id = (db.query(func.count(models.StockDaily.id),
                              func.max(models.StockDaily.id))
                     .filter(models.StockDaily.trade_date == trade_date)
                     .one())
    return int(count or 0), int(max_id or 0)


def _get_pool(db: Session, trade_date: date) -> dict:
    now = monotonic()
    signature = _data_signature(db, trade_date)
    with _pool_cache_lock:
        cached = _pool_cache.get(trade_date)
        if (cached is not None and now - cached[0] < _CACHE_TTL_SECONDS
                and cached[1] == signature):
            return cached[2]

    pool = _build_pool(db, trade_date)
    with _pool_cache_lock:
        _pool_cache[trade_date] = (monotonic(), signature, pool)
        if len(_pool_cache) > _CACHE_MAX_DATES:
            oldest = min(_pool_cache, key=lambda key: _pool_cache[key][0])
            _pool_cache.pop(oldest, None)
    return pool


def _filter_rows(rows: list[dict], keyword: str) -> list[dict]:
    if not keyword:
        return rows
    needle = keyword.strip().lower()
    if not needle:
        return rows
    return [row for row in rows
            if needle in row["symbol"].lower() or needle in str(row["name"]).lower()]


def _percentiles(values: list[float]) -> list[float]:
    """返回 0—1 的百分位（并列取平均名次）；单样本返回 0.5。"""
    count = len(values)
    if count == 0:
        return []
    if count == 1:
        return [0.5]
    order = sorted(range(count), key=lambda index: values[index])
    result = [0.0] * count
    start = 0
    while start < count:
        end = start
        while end + 1 < count and values[order[end + 1]] == values[order[start]]:
            end += 1
        percentile = ((start + end) / 2) / (count - 1)
        for position in range(start, end + 1):
            result[order[position]] = percentile
        start = end + 1
    return result


def _rank_rows(rows: list[dict]) -> list[dict]:
    """组内综合排名：连阳 30%、量比 25%、成交额 20%、涨幅 15%、换手 10%。"""
    if not rows:
        return []
    streak_pct = _percentiles([float(row.get("bull_streak") or 0) for row in rows])
    volume_pct = _percentiles([min(float(row.get("volume_ratio") or 0), 5.0) for row in rows])
    amount_pct = _percentiles([float(row.get("amount") or 0) for row in rows])
    change_pct = _percentiles([float(row.get("pct_chg") or 0) for row in rows])
    turnover_pct = _percentiles([float(row.get("turnover") or 0) for row in rows])

    ranked = []
    for index, row in enumerate(rows):
        score = 100 * (
            0.30 * streak_pct[index]
            + 0.25 * volume_pct[index]
            + 0.20 * amount_pct[index]
            + 0.15 * change_pct[index]
            + 0.10 * turnover_pct[index]
        )
        ranked.append({**row, "score": round(score, 1)})
    ranked.sort(key=lambda row: (-row["score"], -(row["amount"] or 0), row["symbol"]))
    for position, row in enumerate(ranked, start=1):
        row["rank"] = position
    return ranked


def _sort_rows(rows: list[dict], field: str, order: str) -> list[dict]:
    numeric_fields = {
        "open", "high", "low", "close", "price_change", "pct_chg", "amplitude",
        "volume", "amount", "turnover", "ma3", "ma5", "ma6", "ma9",
        "prev_pct_chg", "volume_ratio", "bull_streak", "rank", "score",
    }
    if field not in _TEXT_FIELDS and field not in numeric_fields:
        field = "amount"

    reverse = order != "asc"
    present = [row for row in rows if row.get(field) is not None]
    missing = [row for row in rows if row.get(field) is None]
    if field in _TEXT_FIELDS:
        present.sort(key=lambda row: (str(row[field]), row["symbol"]), reverse=reverse)
    else:
        present.sort(key=lambda row: (float(row[field]), row["symbol"]), reverse=reverse)
    return present + missing


def get_strategy_pool(
    db: Session,
    trade_date: date | None = None,
    layer: int = 3,
    streak: int = 0,
    symbol: str | None = None,
    page_num: int = 1,
    page_size: int = 10,
    sort_field: str = "amount",
    sort_order: str = "desc",
) -> dict:
    if layer not in range(len(LAYER_KEYS)):
        layer = len(LAYER_KEYS) - 1
    streak = min(5, max(0, int(streak or 0)))
    page_num = max(1, int(page_num or 1))
    page_size = min(100, max(1, int(page_size or 10)))
    sort_order = "asc" if str(sort_order).lower() == "asc" else "desc"

    if trade_date is None:
        trade_date = db.query(func.max(models.StockDaily.trade_date)).scalar()
    if trade_date is None:
        pool = _empty_pool()
        pool.update({"layer": layer, "streak": streak, "total": 0, "list": [], "top_picks": []})
        return pool

    pool = _get_pool(db, trade_date)
    ranked_rows = _rank_rows(pool["layers"][layer])
    if layer == len(LAYER_KEYS) - 1 and streak:
        if streak >= 5:
            ranked_rows = [row for row in ranked_rows if row["bull_streak"] >= 5]
        else:
            ranked_rows = [row for row in ranked_rows if row["bull_streak"] == streak]

    # 评分在整层内计算，保证跨分组可比；组内再按综合排名重新编号。
    ranked_rows.sort(key=lambda row: row["rank"])
    group_rows = []
    for position, row in enumerate(ranked_rows, start=1):
        group_rows.append({**row, "rank": position, "global_rank": row["rank"]})
    top_picks = group_rows[:3]
    rows = _filter_rows(group_rows, symbol or "")
    rows = _sort_rows(rows, sort_field, sort_order)
    total = len(rows)
    max_page = max(1, (total + page_size - 1) // page_size)
    page_num = min(page_num, max_page)
    start = (page_num - 1) * page_size

    return {
        "trade_date": pool["trade_date"],
        "prev_trade_date": pool["prev_trade_date"],
        "layer": layer,
        "streak": streak,
        "counts": pool["counts"],
        "bull_counts": pool["bull_counts"],
        "total": total,
        "page_num": page_num,
        "page_size": page_size,
        "top_picks": top_picks,
        "list": rows[start:start + page_size],
    }
