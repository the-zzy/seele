"""龙头开盘战法：防止偷看今日行情、封板买入和跌停卖出。"""

from datetime import date
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.database import Base
from app.routes.market_sentiment import get_leader_open_plan
from app.services.leader_open_strategy import build_open_candidates, rank_limit_up_candidates


def _candidate(symbol, streak, amount, streak_days=None):
    return {
        "symbol": symbol,
        "name": symbol,
        "streak": streak,
        "streak_days": streak_days or streak,
        "amount": amount,
        "turnover": 5,
        "close": 10.0,
        "limit_up_price": 10.0,
    }


def _bar(open_price, close_price):
    return SimpleNamespace(open=open_price, close=close_price)


def test_selection_is_fixed_from_yesterday_before_open():
    yesterday = [
        _candidate("600001", 2, 1_000_000),
        _candidate("600002", 3, 5_000_000, streak_days=4),
        _candidate("600003", 3, 2_000_000, streak_days=3),
    ]
    ranked = rank_limit_up_candidates(yesterday, 2)
    assert [row["symbol"] for row in ranked] == ["600003", "600002"]
    today = {
        "600001": _bar(10.0, 10.5),  # 今日走势更好也不能替换昨日入选名单
        "600002": _bar(11.0, 11.0),  # 封板开盘不成交
        "600003": _bar(10.5, 10.5),
    }
    rows = build_open_candidates(ranked, today, True, [], {})
    assert [row["symbol"] for row in rows] == ["600003", "600002"]
    assert [row["status"] for row in rows] == ["eligible", "limit_open"]
    assert rows[1]["open_price"] == rows[1]["limit_up_price"]
    assert rows[1]["exit_date"] is None


def test_next_open_limit_down_defers_exit_until_first_sellable_open():
    buy_date = date(2026, 11, 25)
    blocked_date = date(2026, 11, 26)
    exit_date = date(2026, 11, 27)
    candidate = _candidate("600001", 2, 1_000_000)
    rows = build_open_candidates(
        [candidate],
        {"600001": _bar(10.0, 10.5)},
        True,
        [blocked_date, exit_date],
        {
            (blocked_date, "600001"): _bar(9.45, 9.45),
            (exit_date, "600001"): _bar(9.00, 9.10),
        },
    )
    assert rows[0]["status"] == "eligible"
    assert rows[0]["exit_date"] == exit_date.isoformat()
    assert rows[0]["exit_price"] == 9.0
    assert rows[0]["gross_return_pct"] == -10.0
    assert buy_date < exit_date


def test_missing_market_data_keeps_plan_pending():
    rows = build_open_candidates([_candidate("600001", 1, 100)], {}, False, [], {})
    assert rows[0]["status"] == "pending"
    assert rows[0]["open_price"] is None
    assert rows[0]["gross_return_pct"] is None


def test_api_pool_is_previous_day_limit_up_list_only():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[
        models.StockBasic.__table__,
        models.StockDaily.__table__,
        models.TradeCalendar.__table__,
    ])
    dates = [date(2026, 11, day) for day in (24, 25, 26, 27)]
    with Session(engine) as db:
        db.add_all([
            models.TradeCalendar(trade_date=day, is_trading_day=1, year=2026,
                                 quarter=4, month=11, week=48, weekday=day.weekday(),
                                 is_weekend=0)
            for day in dates
        ])
        db.add_all([
            models.StockBasic(symbol="600001", name="昨日涨停", market="主板"),
            models.StockBasic(symbol="600002", name="昨日未涨停", market="主板"),
        ])
        for symbol, closes in (("600001", (10, 10, 11, 11.8)),
                               ("600002", (10, 10, 10.5, 11.5))):
            for day, close in zip(dates, closes):
                db.add(models.StockDaily(
                    symbol=symbol, trade_date=day,
                    open=11.5 if day == dates[-1] else close,
                    close=close, amount=200_000_000, turnover=5, pct_chg=0,
                ))
        db.commit()
        result = get_leader_open_plan(
            signal_date=dates[-2], max_candidates=3,
            exclude_cyb=True, exclude_kcb=True, exclude_bse=True, db=db,
        )["data"]
        db.query(models.StockDaily).filter(models.StockDaily.trade_date == dates[-1]).delete()
        db.commit()
        pending = get_leader_open_plan(
            signal_date=dates[-2], max_candidates=3,
            exclude_cyb=True, exclude_kcb=True, exclude_bse=True, db=db,
        )["data"]
    assert result["signal_date"] == dates[-2].isoformat()
    assert result["trade_date"] == dates[-1].isoformat()
    assert [row["symbol"] for row in result["candidates"]] == ["600001"]
    assert result["candidates"][0]["status"] == "eligible"
    assert result["candidates"][0]["limit_up_price"] == 12.1
    assert result["candidates"][0]["buy_limit_price"] == 12.09
    assert pending["trade_date"] == dates[-1].isoformat()
    assert pending["candidates"][0]["status"] == "pending"
