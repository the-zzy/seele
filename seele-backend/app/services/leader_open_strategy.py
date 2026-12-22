"""昨日涨停龙头的开盘撮合研究规则。仅使用日线，结果均为模拟。"""

from app.services.limit_price import calc_price_limits, is_limit_down


def rank_limit_up_candidates(yesterday_limit_up: list[dict], max_candidates: int) -> list[dict]:
    """只使用信号日已有字段排序，开盘数据不能改变候选名单。"""
    return sorted(
        yesterday_limit_up,
        key=lambda row: (-row["streak"], row["streak_days"],
                         -row["amount"], -row["turnover"], row["symbol"]),
    )[:max_candidates]


def build_open_candidates(
    ranked: list[dict],
    today_by_symbol: dict,
    has_day_data: bool,
    exit_dates: list,
    exit_by_key: dict,
) -> list[dict]:
    """先用昨日数据定名单，再检查今日开盘，最后计算未来开盘卖出结果。"""
    candidates = []
    for rank, item in enumerate(ranked, 1):
        symbol = item["symbol"]
        row = today_by_symbol.get(symbol)
        today_limit_up, _ = calc_price_limits(item["close"], symbol, item["name"])
        buy_limit_price = round(today_limit_up - 0.01, 2)
        open_price = float(row.open) if row and row.open is not None else None
        if not has_day_data:
            status = "pending"
        elif open_price is None or open_price <= 0:
            status = "no_open"
        elif open_price > buy_limit_price + 1e-6:
            status = "limit_open"
        else:
            status = "eligible"

        exit_date = None
        exit_price = None
        gross_return_pct = None
        if status == "eligible" and row.close is not None and float(row.close) > 0:
            last_close = float(row.close)
            for day in exit_dates:
                exit_row = exit_by_key.get((day, symbol))
                if exit_row is None or exit_row.open is None:
                    continue
                possible_exit = float(exit_row.open)
                if possible_exit > 0 and not is_limit_down(
                    possible_exit, last_close, symbol, item["name"]
                ):
                    exit_date = day.isoformat()
                    exit_price = round(possible_exit, 4)
                    gross_return_pct = round((possible_exit / open_price - 1) * 100, 2)
                    break
                if exit_row.close is not None and float(exit_row.close) > 0:
                    last_close = float(exit_row.close)

        candidates.append({
            "rank": rank,
            "symbol": symbol,
            "name": item["name"],
            "streak": item["streak"],
            "streak_days": item["streak_days"],
            "signal_amount": item["amount"],
            "signal_turnover": item["turnover"],
            "limit_up_price": today_limit_up,
            "buy_limit_price": buy_limit_price,
            "open_price": round(open_price, 4) if open_price is not None else None,
            "status": status,
            "exit_date": exit_date,
            "exit_price": exit_price,
            "gross_return_pct": gross_return_pct,
        })
    return candidates
