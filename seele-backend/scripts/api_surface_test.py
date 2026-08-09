"""前后端交互接口自动化测试（排除向外部获取数据的同步类接口）。

用法：
    cd seele-backend
    .venv/Scripts/python -u scripts/api_surface_test.py --phase read
    .venv/Scripts/python -u scripts/api_surface_test.py --phase write
    .venv/Scripts/python -u scripts/api_surface_test.py --phase heavy
    .venv/Scripts/python -u scripts/api_surface_test.py            # 全部分阶段执行

说明：
    - 先登录获取 token，再逐个调用前端 API 层使用的后端接口。
    - 外部数据获取接口（baostock/akshare/七牛同步等）不在测试范围。
    - 写操作使用自清理的临时数据；回测/AI 会调用外部 LLM，属正常功能测试。
    - 每个用例结果即时追加到 scripts/api_test_results.jsonl。
"""
import argparse
import io
import json
import os
import sys
import time
from datetime import datetime

import requests

sys.path.insert(0, ".")

from app.config import APP_VERSION, get_settings

BASE = "http://localhost:9000"
VERSION = APP_VERSION
PASSWORD = get_settings().admin_password
RESULTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_test_results.jsonl")


def record(name, method, path, ok, detail=""):
    item = {
        "name": name,
        "method": method,
        "path": path,
        "ok": bool(ok),
        "detail": str(detail)[:200],
        "ts": datetime.now().isoformat(timespec="seconds"),
    }
    with open(RESULTS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")
    print(f'{"PASS" if ok else "FAIL"} | {method:6} {path:58} | {str(detail)[:110]}', flush=True)


def login(session):
    resp = session.post(f"{BASE}/api/auth/login", json={"password": PASSWORD}, timeout=30)
    token = None
    if resp.status_code == 200:
        token = (resp.json().get("data") or {}).get("token")
    return token


def main():
    parser = argparse.ArgumentParser(description="Seele 前后端接口测试")
    parser.add_argument("--phase", choices=["read", "write", "heavy", "all"], default="all")
    args = parser.parse_args()

    session = requests.Session()
    session.headers["X-Client-Version"] = VERSION

    token = login(session)
    record("登录", "POST", "/api/auth/login", bool(token), "token ok" if token else "login failed")
    if not token:
        return
    session.headers["Authorization"] = f"Bearer {token}"

    bad = session.post(f"{BASE}/api/auth/login", json={"password": "wrong"}, timeout=30)
    record("错误密码应401", "POST", "/api/auth/login", bad.status_code == 401, bad.status_code)

    latest = discover_latest(session)
    print(f"最新交易日: {latest}", flush=True)

    phases = ["read", "write", "heavy"] if args.phase == "all" else [args.phase]
    for phase in phases:
        t0 = time.time()
        print(f"\n===== 阶段 {phase} 开始 =====", flush=True)
        if phase == "read":
            run_read(session, latest)
        elif phase == "write":
            run_write(session, latest)
        else:
            run_heavy(session, latest)
        print(f"===== 阶段 {phase} 结束，耗时 {time.time()-t0:.0f}s =====", flush=True)


def discover_latest(session):
    try:
        r = session.get(f"{BASE}/api/trade-calendar/latest", timeout=30)
        data = r.json().get("data")
        if isinstance(data, str):
            return data
        if isinstance(data, dict):
            return data.get("trade_date")
    except Exception:
        pass
    return "2026-08-07"


def call(session, method, path, timeout=30, **kw):
    try:
        r = session.request(method, BASE + path, timeout=timeout, **kw)
        try:
            body = r.json()
        except Exception:
            body = r.text[:300]
        return r.status_code, body
    except requests.Timeout:
        return None, f"timeout {timeout}s"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def ok_code(s, body, code=200):
    if s != 200:
        return False
    if isinstance(body, dict) and "code" in body:
        return body.get("code") == code
    return True


def detail_of(body):
    if isinstance(body, dict):
        return str(body.get("message") or body)[:100]
    return str(body)[:100]


def run_read(session, latest):
    for name, method, path in (
        ("健康检查", "GET", "/health"),
        ("根路径", "GET", "/"),
        ("版本", "GET", "/api/version"),
        ("当前用户", "GET", "/api/auth/me"),
        ("调度任务列表", "GET", "/scheduler-jobs"),
        ("最新交易日", "GET", "/api/trade-calendar/latest"),
        ("持仓列表", "GET", "/api/portfolio/positions"),
        ("交易记录", "GET", "/api/portfolio/trades?page_num=1&page_size=5"),
        ("已清仓记录", "GET", "/api/portfolio/closed?page_num=1&page_size=5"),
        ("资产总览", "GET", "/api/portfolio/summary"),
        ("每日盈亏", "GET", "/api/portfolio/daily-pnl"),
        ("持仓分布", "GET", "/api/portfolio/distribution"),
        ("持仓预警", "GET", "/api/portfolio/alerts"),
        ("持仓配置", "GET", "/api/portfolio/config"),
        ("单股日线", "GET", "/api/stock/daily/symbol/000001"),
        ("当日全部A股", "GET", f"/api/stock/daily/date/{latest}/all?page_num=1&page_size=5"),
        ("批量收盘价", "GET", f"/api/stock/daily/close?symbols=000001,562590&trade_date={latest}"),
        ("主升浪检测", "GET", "/api/stock/daily/mainwave-detect/000001"),
        ("公司概况", "GET", "/api/stock/basic/000001/survey"),
        ("财务指标列表", "GET", "/api/financial?page_num=1&page_size=5"),
        ("单股财务", "GET", "/api/financial/000001"),
        ("指数列表", "GET", "/api/index/list"),
        ("日志总览", "GET", "/api/system/logs/overview"),
        ("错误日志", "GET", "/api/system/logs/errors?page_num=1&page_size=5"),
        ("操作日志", "GET", "/api/system/logs/operations?page_num=1&page_size=5"),
        ("活动任务", "GET", "/api/sync/active-tasks"),
        ("任务状态(不存在应404)", "GET", "/api/sync/task/not-exist-task"),
        ("同步日志", "GET", "/api/sync/job-logs?days=5&page_num=1&page_size=5"),
        ("同步详细状态", "GET", "/api/sync/detailed-status"),
        ("流水线列表", "GET", "/api/sync/pipelines"),
        ("流水线详情(不存在应404)", "GET", "/api/sync/pipeline/not-exist"),
        ("图库列表", "GET", "/api/gallery/images"),
        ("访客日志", "GET", "/api/visitor/logs?page_num=1&page_size=5"),
        ("ETF成分股", "GET", "/api/board/constituents/562590"),
        ("市场情绪查询", "GET", f"/api/market/sentiment/daily?start_date=2026-07-28&end_date={latest}"),
        ("回测列表", "GET", "/api/backtest?page_num=1&page_size=5"),
        ("回测任务(不存在应404)", "GET", "/api/backtest/task/not-exist"),
    ):
        s, b = call(session, method, path, timeout=60)
        if "not-exist" in path:
            ok = s == 404
        elif "survey" in path or "financial/000001" in path or "constituents/562590" in path:
            ok = s in (200, 404)
        elif path == "/api/stock/daily/mainwave-detect/000001":
            ok = s == 200
        else:
            ok = ok_code(s, b)
        record(name, method, path, ok, detail_of(b) if s != 404 else "404")

    s, b = call(session, "POST", "/api/stock/basic/page", json={"page_num": 1, "page_size": 5}, timeout=60)
    record("股票基础分页", "POST", "/api/stock/basic/page", ok_code(s, b), detail_of(b))
    s, b = call(session, "POST", "/api/stock/daily/mainwave-detect/batch", json={"symbols": ["000001", "000002"]}, timeout=60)
    record("主升浪批量检测", "POST", "/api/stock/daily/mainwave-detect/batch", ok_code(s, b), detail_of(b))
    s, b = call(session, "POST", "/api/stock/daily/mainwave-picker", json={"trade_date": latest, "page_num": 1, "page_size": 5}, timeout=120)
    record("主升浪选股", "POST", "/api/stock/daily/mainwave-picker", ok_code(s, b), detail_of(b))
    s, b = call(session, "POST", "/api/board/list", json={"page_num": 1, "page_size": 5}, timeout=60)
    record("板块/ETF列表", "POST", "/api/board/list", ok_code(s, b), detail_of(b))
    s, b = call(session, "POST", "/api/board/daily", json={"code": "562590", "page_num": 1, "page_size": 5}, timeout=60)
    record("板块/ETF日线", "POST", "/api/board/daily", ok_code(s, b), detail_of(b))
    s, b = call(session, "POST", "/api/board/constituents/save", json={"board_code": "TEST000", "constituent_symbol": "000001"}, timeout=60)
    saved_false = s == 200 and isinstance(b, dict) and (b.get("data") or {}).get("saved") is False
    record("保存成分股(不存在板块应saved=False)", "POST", "/api/board/constituents/save", saved_false, detail_of(b))
    s, b = call(session, "POST", "/api/visitor/track", json={"path": "/api-surface-test", "platform": "test"}, timeout=60)
    record("访客上报", "POST", "/api/visitor/track", ok_code(s, b), detail_of(b))

    s, b = call(session, "POST", "/api/sync/task/not-exist-task/cancel", timeout=60)
    record("取消任务(不存在404或成功)", "POST", "/api/sync/task/{id}/cancel", s in (200, 404), s)
    s, b = call(session, "POST", "/api/sync/pipeline/not-exist/cancel", timeout=60)
    record("取消流水线(不存在404或成功)", "POST", "/api/sync/pipeline/{id}/cancel", s in (200, 404), s)
    s, b = call(session, "POST", "/api/sync/job-log/99999999/cancel", timeout=60)
    record("取消日志(不存在404或成功)", "POST", "/api/sync/job-log/{id}/cancel", s in (200, 404), s)


def run_write(session, latest):
    s, b = call(session, "GET", "/api/portfolio/config", timeout=60)
    if s == 200 and isinstance(b, dict) and isinstance(b.get("data"), dict):
        cfg = b["data"]
        s, b2 = call(session, "PUT", "/api/portfolio/config", json={
            "initial_capital": float(cfg.get("initial_capital", 35000)),
            "commission_rate": float(cfg.get("commission_rate", 0.000235)),
            "stamp_tax_rate": float(cfg.get("stamp_tax_rate", 0.0005)),
            "transfer_rate": float(cfg.get("transfer_rate", 0.00001)),
        }, timeout=60)
        record("更新持仓配置(同值回写)", "PUT", "/api/portfolio/config", ok_code(s, b2), detail_of(b2))
    else:
        record("更新持仓配置(同值回写)", "PUT", "/api/portfolio/config", False, "config 读取失败")

    s, b = call(session, "GET", "/api/portfolio/positions", timeout=60)
    positions = (b.get("data") or []) if isinstance(b, dict) else []
    if positions:
        p = positions[0]
        s, b2 = call(session, "PUT", f"/api/portfolio/positions/{p['symbol']}", json={
            "stop_loss_price": p.get("stop_loss_price"),
            "take_profit_price": p.get("take_profit_price"),
            "group": p.get("group"),
            "remark": p.get("remark"),
        }, timeout=60)
        record(f"更新持仓({p['symbol']},同值)", "PUT", f"/api/portfolio/positions/{p['symbol']}", ok_code(s, b2), detail_of(b2))
    else:
        s, b2 = call(session, "PUT", "/api/portfolio/positions/000001", json={"group": "default"}, timeout=60)
        record("更新持仓(无持仓应404)", "PUT", "/api/portfolio/positions/000001", s == 404, s)

    s, b2 = call(session, "POST", "/api/portfolio/day-trades", json={
        "symbol": "000001", "name": "平安银行", "trade_date": latest,
        "buy_price": 10.0, "sell_price": 10.1, "quantity": 50,
    }, timeout=60)
    invalid = s == 200 and isinstance(b2, dict) and b2.get("code") == 400
    record("做T录入(非法股数应code400)", "POST", "/api/portfolio/day-trades", invalid, detail_of(b2))

    s, b_daily = call(session, "GET", "/api/stock/daily/symbol/000001", timeout=120)
    last_row = None
    if isinstance(b_daily, dict) and isinstance(b_daily.get("data"), list) and b_daily["data"]:
        last_row = b_daily["data"][-1]
    if last_row:
        trade_date = last_row.get("trade_date") or latest
        price = float(last_row.get("close") or last_row.get("open") or 10.0)
        payload = {
            "symbol": "000001", "name": "平安银行", "trade_type": "BUY",
            "trade_date": trade_date, "price": price, "quantity": 100,
            "remark": "[API测试]",
        }
        s, b2 = call(session, "POST", "/api/portfolio/trades", json=payload, timeout=120)
        trade_id = (b2.get("data") or {}).get("id") if isinstance(b2, dict) else None
        record("录入交易", "POST", "/api/portfolio/trades", ok_code(s, b2) and bool(trade_id), detail_of(b2))
        if trade_id:
            s, b3 = call(session, "PUT", f"/api/portfolio/trades/{trade_id}", json={
                "trade_date": trade_date, "price": price, "quantity": 100,
                "amount": round(price * 100, 4), "remark": "[API测试]更新",
            }, timeout=300)
            record("更新交易", "PUT", f"/api/portfolio/trades/{trade_id}", ok_code(s, b3), detail_of(b3))
            s, b4 = call(session, "DELETE", f"/api/portfolio/trades/{trade_id}", timeout=300)
            record("删除交易", "DELETE", f"/api/portfolio/trades/{trade_id}", ok_code(s, b4), detail_of(b4))
        else:
            record("更新交易", "PUT", "/api/portfolio/trades/{id}", False, "创建失败，跳过")
            record("删除交易", "DELETE", "/api/portfolio/trades/{id}", False, "创建失败，跳过")
    else:
        record("录入交易", "POST", "/api/portfolio/trades", False, "000001 无日线数据")

    s, b2 = call(session, "PUT", "/api/portfolio/trades/99999999", json={}, timeout=60)
    record("更新不存在交易(应404)", "PUT", "/api/portfolio/trades/{id}", s == 404, s)
    s, b2 = call(session, "DELETE", "/api/portfolio/trades/99999999", timeout=60)
    record("删除不存在交易(应404)", "DELETE", "/api/portfolio/trades/{id}", s == 404, s)

    s, b2 = call(session, "POST", "/api/portfolio/rebuild-daily", timeout=300)
    record("重建每日资产数据", "POST", "/api/portfolio/rebuild-daily", ok_code(s, b2), detail_of(b2))
    s, b2 = call(session, "POST", "/api/portfolio/sync", timeout=300)
    record("同步持仓", "POST", "/api/portfolio/sync", ok_code(s, b2), detail_of(b2))

    s, b2 = call(session, "POST", "/api/market/sentiment/compute", params={"trade_date": latest}, timeout=120)
    record("市场情绪计算", "POST", "/api/market/sentiment/compute", ok_code(s, b2), detail_of(b2))

    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
        b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    try:
        r = session.post(f"{BASE}/api/gallery/upload", files={"file": ("api_test.png", io.BytesIO(png), "image/png")}, timeout=120)
        s, b2 = r.status_code, r.json()
        img_id = (b2.get("data") or {}).get("id") if isinstance(b2, dict) else None
        record("上传图片", "POST", "/api/gallery/upload", ok_code(s, b2) and bool(img_id), detail_of(b2))
        if img_id:
            s, b3 = call(session, "DELETE", f"/api/gallery/images/{img_id}", timeout=60)
            record("删除图片", "DELETE", "/api/gallery/images/{id}", ok_code(s, b3), detail_of(b3))
    except Exception as exc:
        record("上传图片", "POST", "/api/gallery/upload", False, str(exc))
    s, b2 = call(session, "DELETE", "/api/gallery/images/99999999", timeout=60)
    record("删除不存在图片(应404)", "DELETE", "/api/gallery/images/{id}", s == 404, s)


def run_heavy(session, latest):
    # 全市场指标计算是同步长任务，实测会阻塞单 uvicorn worker 导致全 API 无响应，
    # 这里用无数据日期做契约验证（404 快速返回），不再触发全市场计算。
    t0 = time.time()
    s, b2 = call(session, "POST", "/api/stock/indicator/compute", params={"trade_date": "2099-01-01"}, timeout=30)
    record(
        "指标计算(契约:无数据日期应404)",
        "POST",
        "/api/stock/indicator/compute",
        s == 404,
        f"实际={s}，耗时{time.time()-t0:.0f}s；全市场同步计算会阻塞服务，建议改后台任务",
    )

    s, b2 = call(session, "POST", "/api/sync/indicator", params={"trade_date": latest, "only_missing": True}, timeout=60)
    record("指标同步(后台任务,仅缺失)", "POST", "/api/sync/indicator", ok_code(s, b2), detail_of(b2))

    s, b2 = call(session, "POST", "/api/backtest", json={
        "start_date": "2026-08-03", "end_date": "2026-08-07", "initial_capital": 40000,
    }, timeout=30)
    task_id = (b2.get("data") or {}).get("task_id") if isinstance(b2, dict) else None
    record("创建回测", "POST", "/api/backtest", ok_code(s, b2) and bool(task_id), detail_of(b2))

    run_id = None
    if task_id:
        run_id = wait_backtest_task(session, task_id)
        record("回测任务状态", "GET", "/api/backtest/task/{id}", run_id is not None, f"run_id={run_id}")

    if run_id:
        s, b2 = call(session, "GET", f"/api/backtest/{run_id}", timeout=60)
        record("回测详情", "GET", f"/api/backtest/{run_id}", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "GET", f"/api/backtest/{run_id}/trades?page_num=1&page_size=5", timeout=60)
        record("回测交易", "GET", f"/api/backtest/{run_id}/trades", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "GET", f"/api/backtest/{run_id}/snapshots?page_num=1&page_size=5", timeout=60)
        record("回测快照", "GET", f"/api/backtest/{run_id}/snapshots", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "GET", f"/api/backtest/{run_id}/decisions?page_num=1&page_size=5", timeout=60)
        record("回测决策", "GET", f"/api/backtest/{run_id}/decisions", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "GET", f"/api/backtest/{run_id}/running-task", timeout=60)
        record("回测运行中任务", "GET", f"/api/backtest/{run_id}/running-task", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "POST", f"/api/backtest/{run_id}/step", timeout=120)
        record("回测步进(成功路径)", "POST", f"/api/backtest/{run_id}/step", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "POST", f"/api/backtest/{run_id}/revert", timeout=90)
        record("回测撤回一天", "POST", f"/api/backtest/{run_id}/revert", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "POST", f"/api/backtest/{run_id}/cancel", timeout=90)
        record("回测取消", "POST", f"/api/backtest/{run_id}/cancel", ok_code(s, b2), detail_of(b2))
        s, b2 = call(session, "DELETE", f"/api/backtest/{run_id}", timeout=90)
        record("删除回测", "DELETE", f"/api/backtest/{run_id}", ok_code(s, b2), detail_of(b2))
    else:
        for name, method, path in (
            ("回测详情", "GET", f"/api/backtest/99999999"),
            ("回测交易", "GET", f"/api/backtest/99999999/trades"),
            ("回测快照", "GET", f"/api/backtest/99999999/snapshots"),
            ("回测决策", "GET", f"/api/backtest/99999999/decisions"),
            ("回测运行中任务", "GET", f"/api/backtest/99999999/running-task"),
            ("回测步进(成功路径)", "POST", f"/api/backtest/99999999/step"),
            ("回测撤回一天", "POST", f"/api/backtest/99999999/revert"),
            ("回测取消", "POST", f"/api/backtest/99999999/cancel"),
            ("删除回测", "DELETE", f"/api/backtest/99999999"),
        ):
            record(name, method, path, False, "run 创建失败，跳过")

    s, b2 = call(session, "POST", "/api/backtest/99999999/step", timeout=60)
    record("回测步进(不存在返回400)", "POST", "/api/backtest/99999999/step", s == 400, s)
    s, b2 = call(session, "POST", "/api/backtest/99999999/step-async", timeout=60)
    record("回测异步步进(不存在应404)", "POST", "/api/backtest/99999999/step-async", s == 404, s)
    s, b2 = call(session, "POST", "/api/backtest/99999999/auto", timeout=60)
    record("回测自动运行(不存在应404)", "POST", "/api/backtest/99999999/auto", s == 404, s)
    s, b2 = call(session, "POST", "/api/backtest/batch-delete", json={"run_ids": [99999999]}, timeout=60)
    record("回测批量删除(仅不存在id)", "POST", "/api/backtest/batch-delete", ok_code(s, b2), detail_of(b2))

    try:
        r = session.post(f"{BASE}/api/agent/chat", json={"message": "只回复两个字：正常", "allow_write": False}, timeout=120)
        s, b2 = r.status_code, r.json()
        if isinstance(b2, dict) and "data" in b2:
            session_id = (b2.get("data") or {}).get("session_id")
            reply = (b2.get("data") or {}).get("reply")
        else:
            # Agent 路由直接返回 ChatResponse，未包 {code,data}
            session_id = (b2 or {}).get("session_id")
            reply = (b2 or {}).get("reply")
        record("Agent对话", "POST", "/api/agent/chat", ok_code(s, b2) and bool(reply), str(reply or detail_of(b2))[:80])
    except Exception as exc:
        session_id = None
        record("Agent对话", "POST", "/api/agent/chat", False, str(exc))
    s, b2 = call(session, "DELETE", f"/api/agent/session/{session_id or 'api-test-session'}", timeout=60)
    record("清除Agent会话", "DELETE", "/api/agent/session/{id}", ok_code(s, b2), detail_of(b2))
    try:
        with session.post(
            f"{BASE}/api/agent/chat/stream",
            json={"message": "只回复两个字：正常", "allow_write": False},
            stream=True,
            timeout=120,
        ) as r:
            events, done = 0, False
            for line in r.iter_lines(decode_unicode=True):
                if line and line.startswith("event:"):
                    events += 1
                    if line == "event: done":
                        done = True
                        break
            record("Agent流式对话", "POST", "/api/agent/chat/stream", r.status_code == 200 and done, f"events={events}")
    except Exception as exc:
        record("Agent流式对话", "POST", "/api/agent/chat/stream", False, str(exc))


def wait_backtest_task(session, task_id, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = session.get(f"{BASE}/api/backtest/task/{task_id}", timeout=30)
            data = r.json().get("data") or {}
            status = data.get("status")
            if status in ("success", "finished", "failed", "error"):
                if status in ("failed", "error"):
                    print("  回测任务失败:", (data.get("error") or "")[:200], flush=True)
                    return None
                return data.get("run_id")
        except Exception:
            pass
        time.sleep(3)
    print("  等待回测任务超时", flush=True)
    return None


if __name__ == "__main__":
    main()
