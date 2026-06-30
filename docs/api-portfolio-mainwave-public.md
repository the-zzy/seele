# Seele 外部接口文档：持仓管理 & 主升浪

> 本文档面向外部调用方，汇总 **持仓管理** 与 **主升浪** 两个模块的接口地址、默认参数、请求/响应示例。
> 其他通用数据接口见 [api-data-public.md](./api-data-public.md)。

---

## 基础信息

| 项 | 内容 |
|---|---|
| 基础地址 | `https://zhuozhenyu.cn/api` |
| 认证方式 | JWT Bearer Token |
| 请求头 | `Authorization: Bearer <token>` |
| Token 有效期 | 7 天 |
| 获取 Token | `POST /api/auth/login`（见 [api-data-public.md](./api-data-public.md)） |

---

## 一、持仓管理

接口文件：[seele-backend/app/routes/portfolio.py](../seele-backend/app/routes/portfolio.py)

### 1.1 获取持仓配置

| 项 | 说明 |
|---|---|
| URL | `GET /api/portfolio/config` |
| 说明 | 返回初始资金、佣金费率、印花税税率、过户费费率 |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "initial_capital": 35000.0,
    "commission_rate": 0.000235,
    "stamp_tax_rate": 0.0005,
    "transfer_rate": 0.00001
  }
}
```

> 默认费率说明：
> - 佣金费率 `0.000235`（不免五，最低 5 元）
> - 印花税税率 `0.0005`（仅卖出收取）
> - 过户费费率 `0.00001`

---

### 1.2 更新持仓配置

| 项 | 说明 |
|---|---|
| URL | `PUT /api/portfolio/config` |
| 说明 | 更新初始资金和默认费率 |

#### 请求参数 (Body)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| initial_capital | float | **是** | - | 初始资金 |
| commission_rate | float | 否 | `0.000235` | 佣金费率 |
| stamp_tax_rate | float | 否 | `0.0005` | 印花税税率 |
| transfer_rate | float | 否 | `0.00001` | 过户费费率 |

#### 请求示例

```bash
curl -X PUT https://zhuozhenyu.cn/api/portfolio/config \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{
    "initial_capital": 40000.0,
    "commission_rate": 0.000235,
    "stamp_tax_rate": 0.0005,
    "transfer_rate": 0.00001
  }'
```

---

### 1.3 获取当前持仓

| 项 | 说明 |
|---|---|
| URL | `GET /api/portfolio/positions` |
| 说明 | 返回当前持仓及浮动盈亏，`current_price` / `market_value` / `unrealized_pnl` 按最新日线实时计算 |

#### 请求参数 (Query)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| group | string | 否 | - | 持仓分组过滤，如 `default` |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": [
    {
      "id": 1,
      "symbol": "000001",
      "name": "平安银行",
      "quantity": 1000,
      "avg_cost": 9.8,
      "current_price": 10.1,
      "market_value": 10100.0,
      "unrealized_pnl": 300.0,
      "unrealized_pnl_pct": 3.06,
      "stop_loss_price": 9.0,
      "take_profit_price": 11.0,
      "alert_triggered": 0,
      "group": "default",
      "remark": null,
      "first_buy_date": "2026-05-01",
      "current_holding_start_date": "2026-05-01",
      "updated_at": "2026-06-11 15:30:00",
      "history_pnl": 300.0,
      "history_pnl_pct": 3.06,
      "current_pnl": 300.0,
      "current_pnl_pct": 3.06
    }
  ]
}
```

---

### 1.4 更新持仓（止损止盈 / 分组 / 备注）

| 项 | 说明 |
|---|---|
| URL | `PUT /api/portfolio/positions/{symbol}` |
| 说明 | 修改某只持仓的止损价、止盈价、分组或备注；修改止损/止盈后会重置 `alert_triggered` |

#### 请求参数 (Body)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| stop_loss_price | float | 否 | - | 止损价 |
| take_profit_price | float | 否 | - | 止盈价 |
| group | string | 否 | `default` | 持仓分组 |
| remark | string | 否 | - | 备注 |

#### 请求示例

```bash
curl -X PUT https://zhuozhenyu.cn/api/portfolio/positions/000001 \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{
    "stop_loss_price": 9.0,
    "take_profit_price": 11.5,
    "group": "core"
  }'
```

---

### 1.5 获取持仓预警

| 项 | 说明 |
|---|---|
| URL | `GET /api/portfolio/alerts` |
| 说明 | 返回触发止损或止盈预警的持仓 |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": [
    {
      "symbol": "000001",
      "name": "平安银行",
      "current_price": 8.9,
      "alert_type": "stop_loss",
      "target_price": 9.0,
      "pnl_pct": -9.18
    }
  ]
}
```

---

### 1.6 获取资产总览

| 项 | 说明 |
|---|---|
| URL | `GET /api/portfolio/summary` |
| 说明 | 返回总投入、总市值、总盈亏、已实现/浮动盈亏等 |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "total_invested": 26900.0,
    "total_market_value": 32820.0,
    "total_pnl": 35592.84,
    "total_pnl_pct": 88.98,
    "realized_pnl": 12000.0,
    "unrealized_pnl": 23592.84,
    "position_count": 2,
    "initial_capital": 40000.0,
    "total_return_pct": 88.98
  }
}
```

---

### 1.7 获取每日盈亏时间序列

| 项 | 说明 |
|---|---|
| URL | `GET /api/portfolio/daily-pnl` |
| 说明 | 返回每日总市值、当日盈亏、累计盈亏，用于资产趋势图和每日盈亏柱状图 |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": [
    {
      "date": "2026-06-10",
      "market_value": 42000.0,
      "daily_pnl": -1200.0,
      "cumulative_pnl": 7000.0
    }
  ]
}
```

---

### 1.8 获取持仓市值分布

| 项 | 说明 |
|---|---|
| URL | `GET /api/portfolio/distribution` |
| 说明 | 返回各持仓占总资产的占比，用于环形图 |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": [
    {
      "symbol": "000001",
      "name": "平安银行",
      "market_value": 10100.0,
      "ratio": 25.25
    }
  ]
}
```

---

### 1.9 查询交易记录

| 项 | 说明 |
|---|---|
| URL | `GET /api/portfolio/trades` |
| 说明 | 分页查询买入/卖出/做 T 交易记录 |

#### 请求参数 (Query)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| page_num | int | 否 | `1` | 页码 |
| page_size | int | 否 | `10` | 每页条数 |
| symbol | string | 否 | - | 股票代码过滤 |
| trade_type | string | 否 | - | `BUY` / `SELL` |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "list": [
      {
        "id": 1,
        "symbol": "000001",
        "name": "平安银行",
        "trade_type": "BUY",
        "trade_date": "2026-06-11",
        "price": 10.1,
        "quantity": 1000,
        "amount": 10100.0,
        "commission": 5.0,
        "stamp_tax": 0.0,
        "transfer_fee": 0.1,
        "total_fee": 5.1,
        "dividend": 0.0,
        "remark": null,
        "created_at": "2026-06-11 10:00:00",
        "updated_at": "2026-06-11 10:00:00"
      }
    ],
    "total": 89,
    "page_num": 1,
    "page_size": 10
  }
}
```

---

### 1.10 录入交易记录（买入 / 卖出）

| 项 | 说明 |
|---|---|
| URL | `POST /api/portfolio/trades` |
| 说明 | 录入单笔买入或卖出交易；`amount` 不传则自动计算 `price * quantity`；`commission`/`stamp_tax`/`transfer_fee` 不传则按配置费率自动计算 |

#### 请求参数 (Body)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| symbol | string | **是** | - | 股票代码 |
| name | string | **是** | - | 股票名称 |
| trade_type | string | **是** | - | `BUY` 或 `SELL` |
| trade_date | string | **是** | - | 交易日期 `YYYY-MM-DD` |
| price | float | **是** | - | 成交价格 |
| quantity | int | **是** | - | 成交股数（100 的整数倍） |
| amount | float | 否 | `price * quantity` | 成交金额 |
| commission | float | 否 | 按费率计算 | 券商佣金/手续费 |
| stamp_tax | float | 否 | 按费率计算 | 印花税（`SELL` 才收取） |
| transfer_fee | float | 否 | 按费率计算 | 过户费 |
| dividend | float | 否 | `0` | 分红金额 |
| remark | string | 否 | - | 备注 |

#### 默认费用计算规则

```
commission = max(amount * commission_rate, 5.0)        # 买入/卖出都收，最低 5 元
stamp_tax  = amount * stamp_tax_rate  （仅 SELL）
transfer_fee = amount * transfer_rate
```

#### 请求示例

```bash
curl -X POST https://zhuozhenyu.cn/api/portfolio/trades \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{
    "symbol": "000001",
    "name": "平安银行",
    "trade_type": "BUY",
    "trade_date": "2026-06-11",
    "price": 10.1,
    "quantity": 1000
  }'
```

---

### 1.11 录入做 T 交易

| 项 | 说明 |
|---|---|
| URL | `POST /api/portfolio/day-trades` |
| 说明 | 同一天同股票同股数的一买一卖，费用强制为 0 |

#### 请求参数 (Body)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| symbol | string | **是** | - | 股票代码 |
| name | string | **是** | - | 股票名称 |
| trade_date | string | **是** | - | 交易日期 `YYYY-MM-DD` |
| buy_price | float | **是** | - | 买入价格 |
| sell_price | float | **是** | - | 卖出价格 |
| quantity | int | **是** | - | 成交股数（100 的整数倍） |

#### 请求示例

```bash
curl -X POST https://zhuozhenyu.cn/api/portfolio/day-trades \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{
    "symbol": "000001",
    "name": "平安银行",
    "trade_date": "2026-06-11",
    "buy_price": 10.0,
    "sell_price": 10.2,
    "quantity": 1000
  }'
```

---

### 1.12 更新交易记录

| 项 | 说明 |
|---|---|
| URL | `PUT /api/portfolio/trades/{id}` |
| 说明 | 修改交易记录，修改后会重新同步该股票持仓快照与清仓状态 |

#### 请求参数 (Body)

除 `id` 外，字段同 [1.10 录入交易记录](#110-录入交易记录买入--卖出)，均为可选：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| trade_date | string | 否 | - | 交易日期 |
| price | float | 否 | - | 成交价格 |
| quantity | int | 否 | - | 成交股数 |
| amount | float | 否 | `price * quantity` | 成交金额 |
| commission | float | 否 | 按费率计算 | 手续费 |
| stamp_tax | float | 否 | 按费率计算 | 印花税 |
| transfer_fee | float | 否 | 按费率计算 | 过户费 |
| dividend | float | 否 | - | 分红金额 |
| remark | string | 否 | - | 备注 |

> 未传的费用字段会按当前配置费率重新计算；已传的费用字段会保留原值。

---

### 1.13 删除交易记录

| 项 | 说明 |
|---|---|
| URL | `DELETE /api/portfolio/trades/{id}` |
| 说明 | 删除指定交易记录，并同步该股票持仓快照 |

#### 请求示例

```bash
curl -X DELETE https://zhuozhenyu.cn/api/portfolio/trades/1 \
  -H "Authorization: Bearer <token>"
```

---

### 1.14 同步持仓与资产数据

| 项 | 说明 |
|---|---|
| URL | `POST /api/portfolio/sync` |
| 说明 | 手动触发：同步全部持仓快照 → 重建清仓记录 → 重建每日资产数据 |

#### 请求示例

```bash
curl -X POST https://zhuozhenyu.cn/api/portfolio/sync \
  -H "Authorization: Bearer <token>"
```

#### 响应示例（失败）

```json
{
  "code": 400,
  "message": "持仓数据缺失日线收盘价: 000001, 000002 等",
  "data": ["000001", "000002"]
}
```

---

### 1.15 重建每日资产数据

| 项 | 说明 |
|---|---|
| URL | `POST /api/portfolio/rebuild-daily` |
| 说明 | 根据当前交易记录重建 `portfolio_daily_summary`，用于修复历史日线补齐后的资产趋势断层 |

#### 请求示例

```bash
curl -X POST https://zhuozhenyu.cn/api/portfolio/rebuild-daily \
  -H "Authorization: Bearer <token>"
```

---

## 二、主升浪

接口文件：[seele-backend/app/routes/pickers.py](../seele-backend/app/routes/pickers.py)

### 2.1 主升浪选股结果

| 项 | 说明 |
|---|---|
| URL | `POST /api/stock/daily/mainwave-picker` |
| 说明 | 返回符合主升浪条件的股票；已强制过滤主板、非 ST、非创业板/科创板/北交所；不满足条件但当前持仓的股票会强制补充返回 |

#### 请求参数 (Body)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| page_num | int | 否 | `1` | 页码 |
| page_size | int | 否 | `10` | 每页条数 |
| sort_field | string | 否 | `symbol` | 排序字段，如 `symbol`、`close`、`score`、`trend_score` 等 |
| sort_order | string | 否 | `asc` | `asc` / `desc` |
| symbol | string | 否 | - | 代码模糊 |
| name | string | 否 | - | 名称模糊 |
| industry | string | 否 | - | 行业 |
| market | string | 否 | - | 市场（接口内部强制为 `主板`，传参无效） |
| area | string | 否 | - | 地区 |
| trade_date | string | 否 | 指标表最新日期 | 交易日 `YYYY-MM-DD` |
| float_market_cap_min | float | 否 | - | 流通市值最小值（亿元） |
| close_max | float | 否 | - | 收盘价最大值 |
| avg_turnover_min | float | 否 | - | 10 日平均换手率最小值（%） |
| avg_amount_min | float | 否 | - | 10 日平均成交额最小值（元） |
| ma_bull | bool | 否 | - | 均线多头排列（收盘价 > MA5 > MA10） |
| exclude_st / exclude_cyb / exclude_kcb / exclude_bse | bool | 否 | `true` | 接口内部已强制为 `true`，传参无效 |

#### 前端默认筛选条件（供参考）

| 前端字段 | 默认值 | 说明 |
|---|---|---|
| floatMarketCapMin | `200` | 流通市值 ≥ 200 亿 |
| closeMax | `300` | 收盘价 ≤ 300 元 |
| avgTurnoverMin | `2` | 10 日平均换手率 ≥ 2% |
| avgAmountMin | `2` | 10 日平均成交额 ≥ 2 亿（传给后端时会乘以 1 亿转成元） |
| maBull | `true` | 均线多头排列默认勾选 |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "list": [
      {
        "id": 1,
        "trade_date": "2026-06-11",
        "symbol": "000001",
        "stock_name": "平安银行",
        "name": "平安银行",
        "industry": "银行",
        "market": "主板",
        "area": "深圳",
        "float_market_cap": 1234.56,
        "open": 10.0,
        "high": 10.2,
        "low": 9.9,
        "close": 10.1,
        "volume": 1000000,
        "amount": 10100000,
        "amplitude": 3.0,
        "pct_chg": 1.5,
        "price_change": 0.15,
        "turnover": 2.1,
        "ma5": 9.9,
        "ma10": 9.8,
        "ma20": 9.7,
        "ma30": 9.6,
        "ma60": 9.5,
        "vol_ma5": 900000,
        "vol_ma10": 950000,
        "amount_ma5": 9000000,
        "amount_ma10": 9500000,
        "turnover_ma5": 2.0,
        "turnover_ma10": 2.05,
        "chg_5d": 5.0,
        "chg_10d": 8.0,
        "adx": 25.0,
        "net_profit": 1000000,
        "net_profit_yoy": 10.0,
        "roe": 12.0,
        "is_holding": false,
        "bull_days_5": 4,
        "bull_days_10": 7,
        "bull_days_20": 16,
        "layer": 20,
        "launch_date": "2026-05-20",
        "launch_pct_chg": 18.5,
        "score": {
          "total": 75.0,
          "trend_score": 25.0,
          "strength_score": 30.0,
          "momentum_score": 20.0,
          "hard_pass": true
        }
      }
    ],
    "total": 100,
    "page_num": 1,
    "page_size": 10,
    "trade_date": "2026-06-11"
  }
}
```

#### 硬性门槛（不可关闭）

- `market == "主板"`
- 名称不含 `ST`
- 代码不以 `300` / `301` / `688` / `689` 开头
- 若存在财务数据，要求 `net_profit > 0` 且 `total_revenue > 0`
- `ma5` 非空且大于 0

---

### 2.2 主升浪阶段检测（单只股票）

| 项 | 说明 |
|---|---|
| URL | `GET /api/stock/daily/mainwave-detect/{symbol}` |
| 说明 | 检测单只股票历史上 30 个交易日涨幅 >= 180% 的主升浪阶段 |

#### 请求参数 (Query)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| symbol | path | **是** | - | 股票代码 |
| min_gain_pct | float | 否 | `180.0` | 最小涨幅阈值（%） |
| window_days | int | 否 | `30` | 窗口交易日数 |
| start_date | string | 否 | - | 查询起始日期 `YYYY-MM-DD` |
| end_date | string | 否 | - | 查询结束日期 `YYYY-MM-DD` |

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": {
    "symbol": "000001",
    "name": "平安银行",
    "total_days": 120,
    "phase_count": 1,
    "phases": [
      {
        "start_date": "2026-01-01",
        "end_date": "2026-02-14",
        "days": 30,
        "start_close": 10.0,
        "end_close": 28.5,
        "total_gain_pct": 185.0,
        "max_daily_gain_pct": 9.98,
        "max_daily_drop_pct": -2.5,
        "avg_turnover": 3.5,
        "max_high": 29.0,
        "min_low": 9.8
      }
    ]
  }
}
```

---

### 2.3 主升浪阶段检测（批量）

| 项 | 说明 |
|---|---|
| URL | `POST /api/stock/daily/mainwave-detect/batch` |
| 说明 | 批量检测多只股票，仅返回识别到至少一个主升浪阶段的股票 |

#### 请求参数 (Body)

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| symbols | string[] | **是** | - | 股票代码列表 |
| min_gain_pct | float | 否 | `180.0` | 最小涨幅阈值（%） |
| window_days | int | 否 | `30` | 窗口交易日数 |
| start_date | string | 否 | - | 查询起始日期 `YYYY-MM-DD` |
| end_date | string | 否 | - | 查询结束日期 `YYYY-MM-DD` |

#### 请求示例

```bash
curl -X POST https://zhuozhenyu.cn/api/stock/daily/mainwave-detect/batch \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{
    "symbols": ["000001", "000002"],
    "min_gain_pct": 180.0,
    "window_days": 30
  }'
```

#### 响应示例

```json
{
  "code": 200,
  "message": "success",
  "data": [
    {
      "symbol": "000001",
      "name": "平安银行",
      "total_days": 120,
      "phase_count": 1,
      "phases": [...]
    }
  ]
}
```

---

## 通用响应说明

所有接口统一返回：

```json
{
  "code": 200,
  "message": "success",
  "data": {}
}
```

- `code != 200` 表示业务异常或参数错误。
- 分页接口 `data` 包含 `list`、`total`、`page_num`、`page_size`。
- 列表接口 `data` 为数组。
