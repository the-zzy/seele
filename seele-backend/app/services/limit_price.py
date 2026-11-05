"""
涨停 / 跌停判断通用模块

提供按股票代码 + 名称判断当日是否涨停 / 跌停的通用函数，
供回测引擎、市场情绪统计等模块复用。

规则：
- 创业板 300/301、科创板 688/689：±20%
- 北交所 4/8 开头：±30%
- 主板 ST/*ST：±5%
- 主板其他：±10%

涨停价 / 跌停价按「前收盘价 × (1 ± 幅度)」四舍五入到分。
判断时允许 1e-6 浮点容差。
"""

import re
from typing import Optional, Tuple

__all__ = [
    "get_price_limit_rules",
    "calc_price_limits",
    "is_limit_up",
    "is_limit_down",
]


def get_price_limit_rules(symbol: str, name: str = '') -> Tuple[float, float]:
    """根据股票代码和名称返回涨跌停幅度（上限度、下限度）。"""
    if symbol.startswith(('300', '301', '688', '689')):
        return 0.20, -0.20
    if symbol.startswith(('4', '8')):
        return 0.30, -0.30
    if name and re.search(r'^\*?ST', name):
        return 0.05, -0.05
    return 0.10, -0.10


def calc_price_limits(
    prev_close: float,
    symbol: str,
    name: str = '',
) -> Tuple[Optional[float], Optional[float]]:
    """根据前收盘价计算涨停价和跌停价，返回 (limit_up, limit_down)。"""
    if prev_close is None or prev_close <= 0:
        return None, None
    up_pct, down_pct = get_price_limit_rules(symbol, name)
    limit_up = round(prev_close * (1 + up_pct), 2)
    limit_down = round(prev_close * (1 + down_pct), 2)
    return limit_up, limit_down


def is_limit_up(
    close: float,
    prev_close: float,
    symbol: str,
    name: str = '',
) -> bool:
    """判断收盘价是否涨停。"""
    limit_up, _ = calc_price_limits(prev_close, symbol, name)
    if limit_up is None:
        return False
    return close >= limit_up - 1e-6


def is_limit_down(
    close: float,
    prev_close: float,
    symbol: str,
    name: str = '',
) -> bool:
    """判断收盘价是否跌停。"""
    _, limit_down = calc_price_limits(prev_close, symbol, name)
    if limit_down is None:
        return False
    return close <= limit_down + 1e-6
