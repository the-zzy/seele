"""交易策略候选池只读接口。"""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.response import success
from app.services.trading_strategy_pool import get_strategy_pool

router = APIRouter(prefix="/trading-strategy", tags=["交易策略"])


@router.get("/pool")
def strategy_pool(
    trade_date: date | None = None,
    layer: int = Query(3, ge=0, le=3, description="0=基础池，1=均线，2=当日非跌，3=最终形态"),
    streak: int = Query(0, ge=0, le=5, description="0=全部，2/3/4=恰好连阳天数，5=5 天及以上"),
    symbol: str | None = None,
    page_num: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    sort_field: str = "amount",
    sort_order: str = "desc",
    db: Session = Depends(get_db),
):
    return success(get_strategy_pool(
        db,
        trade_date=trade_date,
        layer=layer,
        streak=streak,
        symbol=symbol,
        page_num=page_num,
        page_size=page_size,
        sort_field=sort_field,
        sort_order=sort_order,
    ))
