"""波动策略：筛选与 K 线使用同一组可见的阶段峰谷。"""

from math import isfinite


def _alternate(points, min_reversal=0.01, min_trading_bars=4):
    swings = []
    for point in points:
        if not swings:
            swings.append(point)
            continue
        last = swings[-1]
        if last["type"] == point["type"]:
            better = (point["price"] > last["price"] if point["type"] == "peak"
                      else point["price"] < last["price"])
            if better:
                swings[-1] = point
        elif (point["index"] - last["index"] >= min_trading_bars and
              abs(point["price"] - last["price"]) / last["price"] >= min_reversal):
            swings.append(point)
    return swings


def find_confirmed_swings(bars, min_reversal=0.01, min_trading_bars=4):
    """bars 按交易日升序；峰谷间隔由入参控制，落点后四根 K 线确认。"""
    if len(bars) < 9:
        return []
    prices = [float(bar[1]) if bar[1] is not None else float("nan") for bar in bars]
    fitted = [None] * len(bars)
    weights = (-2, 3, 6, 7, 6, 3, -2)
    for i in range(3, len(bars) - 3):
        window = prices[i - 3:i + 4]
        if all(isfinite(price) and price > 0 for price in window):
            fitted[i] = sum(price * weight for price, weight in zip(window, weights)) / 21

    candidates = []
    for i in range(4, len(bars) - 4):
        before, value, after = fitted[i - 1:i + 2]
        if before is None or value is None or after is None:
            continue
        if before < value > after:
            candidates.append({"index": i, "type": "peak", "price": value})
        elif before > value < after:
            candidates.append({"index": i, "type": "valley", "price": value})

    # 先保留局部拟合候选，最终按实际收盘价落点检查阶段长度。
    fitted_swings = _alternate(candidates, min_reversal, 1)
    calibrated = []
    for position, point in enumerate(fitted_swings):
        index = point["index"]
        previous = fitted_swings[position - 1]["index"] if position else None
        following = fitted_swings[position + 1]["index"] if position + 1 < len(fitted_swings) else None
        left = max(0, index - 3, (previous + index) // 2 + 1 if previous is not None else 0)
        right = min(len(bars) - 1, index + 3,
                    (index + following) // 2 if following is not None else len(bars) - 1)
        best = index
        for i in range(left, right + 1):
            if not (isfinite(prices[i]) and prices[i] > 0):
                continue
            better = prices[i] > prices[best] if point["type"] == "peak" else prices[i] < prices[best]
            if better:
                best = i
        confirmation_index = max(index, best) + 4
        if confirmation_index >= len(bars):
            continue
        calibrated.append({
            "index": best, "type": point["type"], "price": prices[best],
            "date": str(bars[best][0]), "confirmed_date": str(bars[confirmation_index][0]),
        })
    return _alternate(calibrated, min_reversal, min_trading_bars)


def has_declining_peaks_and_valleys(points):
    """最近四个可见极值点中，后一个峰和后一个谷都严格低于前一个。"""
    recent = points[-4:]
    if len(recent) < 4:
        return False
    peaks = [point["price"] for point in recent if point["type"] == "peak"]
    valleys = [point["price"] for point in recent if point["type"] == "valley"]
    return (len(peaks) == 2 and len(valleys) == 2 and
            peaks[1] < peaks[0] and valleys[1] < valleys[0])


def assess_small_swings(bars, max_leg_pct=10.0, consecutive_legs=3):
    """只用 K 线标注的阶段峰谷判断小振幅和峰谷下降。"""
    points = find_confirmed_swings(bars)
    legs = []
    for previous, current in zip(points, points[1:]):
        legs.append({
            "from_date": previous["date"], "to_date": current["date"],
            "from_type": previous["type"], "to_type": current["type"],
            "amplitude_pct": round(abs(current["price"] - previous["price"]) / previous["price"] * 100, 2),
        })
    recent = legs[-consecutive_legs:]
    status = ("insufficient" if len(recent) < consecutive_legs else
              "declining" if has_declining_peaks_and_valleys(points) else
              "excluded" if all(leg["amplitude_pct"] < max_leg_pct for leg in recent) else
              "passed")
    return {"status": status, "bar_count": len(bars), "pivot_count": len(points),
            "recent_legs": recent, "last_pivot": points[-1] if points else None}
