#!/usr/bin/env python3
"""月度池指标回填 CLI

把回测需要的 core 指标（ma5/ma10/ma20/ma30/ma60、量额换手均线、chg_5d/10d）
从 `stock_daily` **同源**算出并落库到 `stock_daily_indicator`，只算
「每月满足 L1 条件的几百只」（2020~2026 全期并集仅 893 只），同时把月度名单
落 `stock_pool_monthly`，供后续直接连库回测。

用法（在 seele-backend 目录下）：

    # 1) 先小范围冒烟（6 只股票，不写池表）
    .venv/Scripts/python.exe scripts/backfill_pool_indicators.py \
        --start 2025-01-01 --end 2025-03-31 --limit-symbols 6 --no-pool

    # 2) 全量回填 2020-01-01 ~ 库内最新交易日（默认 8 线程）
    .venv/Scripts/python.exe scripts/backfill_pool_indicators.py

    # 3) 指定年份 / 只补缺失 / 只刷池表
    .venv/Scripts/python.exe scripts/backfill_pool_indicators.py --year 2025 --resume
    .venv/Scripts/python.exe scripts/backfill_pool_indicators.py --pool-only

    # 4) 口径校验（独立 SQL 窗口函数复核，不写库）
    .venv/Scripts/python.exe scripts/backfill_pool_indicators.py --verify-only --verify-date 2026-08-31

说明：
- 不带 `--resume` 时对范围内的股票**全量重算并覆盖**（含 2026 年的旧口径行）；
- 带 `--resume` 时跳过「指标行数 >= 日线行数」的股票，用于中断后续跑，
  代价是旧口径已写满的区间不会被修正；
- 校验口径与回测引擎一致：位置窗口滚动均值，窗口不足 N 根为 NULL。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# app.config 的 env_file 是相对路径 ".env"，必须先切到 seele-backend 再导入，
# 否则从仓库根目录运行会静默退回 localhost（实测 2026-09-20）。
os.chdir(BACKEND_DIR)

from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.services import pool_indicator_backfill as backfill  # noqa: E402


def _log(message: str) -> None:
    print(f'[{datetime.now():%H:%M:%S}] {message}', flush=True)


def _parse_date(value: str) -> date:
    return datetime.strptime(value, '%Y-%m-%d').date()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='月度池 core 指标回填（stock_daily 同源自算 → stock_daily_indicator）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--start', default='2020-01-01', help='起始日期 YYYY-MM-DD（默认 2020-01-01）')
    parser.add_argument('--end', default=None, help='结束日期 YYYY-MM-DD（默认 stock_daily 最新交易日）')
    parser.add_argument('--year', type=int, action='append', default=None,
                        help='只处理某一年，可重复；给出后覆盖 --start/--end')
    parser.add_argument('--warmup-months', type=int, default=backfill.DEFAULT_WARMUP_MONTHS,
                        help=f'指标预热月数（默认 {backfill.DEFAULT_WARMUP_MONTHS}）')
    parser.add_argument('--workers', type=int, default=backfill.DEFAULT_WORKERS,
                        help=f'线程数（默认 {backfill.DEFAULT_WORKERS}）')
    parser.add_argument('--symbol-batch', type=int, default=backfill.DEFAULT_SYMBOL_BATCH,
                        help=f'每个线程任务的股票数（默认 {backfill.DEFAULT_SYMBOL_BATCH}）')
    parser.add_argument('--limit-symbols', type=int, default=None,
                        help='只处理前 N 只池成员（冒烟测试用）')
    parser.add_argument('--symbols', default=None,
                        help='只处理指定代码，逗号分隔（如 000921,600519；冒烟/定点修复用）')
    parser.add_argument('--resume', action='store_true',
                        help='跳过指标覆盖度已完整的股票（断点续跑；不修正旧口径值）')
    parser.add_argument('--no-pool', dest='build_pool', action='store_false',
                        help='不重算 stock_pool_monthly，直接用已有名单')
    parser.add_argument('--pool-only', action='store_true', help='只刷新 stock_pool_monthly')
    parser.add_argument('--indicators-only', action='store_true', help='只回填指标，不刷池表')
    parser.add_argument('--verify-only', action='store_true', help='只做口径校验，不写库')
    parser.add_argument('--verify-date', default=None, help='校验日 YYYY-MM-DD（默认范围内最新交易日）')
    parser.add_argument('--verify-tolerance', type=float, default=backfill.DEFAULT_TOLERANCE,
                        help=f'校验容差（默认 {backfill.DEFAULT_TOLERANCE}）')
    parser.add_argument('--pool-summary', action='store_true', help='打印 stock_pool_monthly 月度概览后退出')
    parser.add_argument('-v', '--verbose', action='store_true', help='打印 debug 日志')
    return parser


def _resolve_range(args) -> tuple:
    if args.year:
        years = sorted(set(args.year))
        return date(years[0], 1, 1), date(years[-1], 12, 31)
    end = _parse_date(args.end) if args.end else None
    return _parse_date(args.start), end


def _print_pool_summary(db, start: date, end: date) -> None:
    rows = backfill.pool_calendar(db, start, end)
    if not rows:
        _log('stock_pool_monthly 为空')
        return
    _log(f'月度池概览：{len(rows)} 个月，成员数 {min(r["members"] for r in rows)} ~ '
         f'{max(r["members"] for r in rows)}')
    for r in rows:
        print(f'  {r["ym"]}  快照 {r["snap_date"]}  {r["members"]:>4} 只')


def _print_verify(report: dict) -> None:
    print('=' * 78)
    print(f'口径校验 @ {report["date"]}：{report.get("symbols", 0)} 只 / {report.get("rows", 0)} 行'
          f'（容差 {report["tolerance"]}）')
    print('=' * 78)
    if report.get('error'):
        print(f'  {report["error"]}')
        return
    print(f'  {"字段":<16}{"比对":>8}{"不一致":>8}{"库中缺失":>10}{"最大绝对差":>12}  判定')
    for name, bucket in report['fields'].items():
        verdict = 'OK' if bucket['mismatch'] == 0 and bucket['missing'] == 0 else '不一致'
        print(f'  {name:<16}{bucket["compared"]:>8}{bucket["mismatch"]:>8}'
              f'{bucket["missing"]:>10}{bucket["max_abs_diff"]:>12.6f}  {verdict}')
        for sample in bucket['samples']:
            print(f'      ! {sample["symbol"]}  库={sample["db"]} 算={sample["calc"]} 差={sample["diff"]}')
    print(f'\n  总体判定：{"PASS" if report["passed"] else "FAIL"}')


def main() -> int:
    args = _build_parser().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        datefmt='%H:%M:%S',
    )

    start, end = _resolve_range(args)
    db = SessionLocal()
    try:
        resolved_end = end
        if resolved_end is None:
            resolved_end = db.query(models.StockDaily.trade_date).order_by(
                models.StockDaily.trade_date.desc()
            ).first()
            resolved_end = resolved_end[0] if resolved_end else None
            if resolved_end is None:
                _log('stock_daily 无数据，退出')
                return 1
        _log(f'范围：{start} ~ {resolved_end}｜线程 {args.workers}｜预热 {args.warmup_months} 个月')

        if args.pool_summary:
            _print_pool_summary(db, start, resolved_end)
            return 0

        if args.verify_only:
            verify_date = _parse_date(args.verify_date) if args.verify_date else resolved_end
            report = backfill.verify_parity(
                verify_date, tolerance=args.verify_tolerance, db=db,
            )
            _print_verify(report)
            return 0 if report['passed'] else 2
        if args.pool_only:
            pool_rows = backfill.build_monthly_pool(db, start, resolved_end)
            stats = backfill.save_monthly_pool(db, pool_rows)
            _log(f'池表刷新完成：{stats}')
            _print_pool_summary(db, start, resolved_end)
            return 0

        build_pool = args.build_pool and not args.indicators_only

        if build_pool:
            pool_rows = backfill.build_monthly_pool(db, start, resolved_end)
            if not pool_rows:
                _log(f'{start} ~ {resolved_end} 没有任何池成员，检查数据范围')
                return 1
            stats = backfill.save_monthly_pool(db, pool_rows)
            _log(f'池表刷新完成：{stats}')
            _print_pool_summary(db, start, resolved_end)

        symbols = backfill.list_pool_symbols(db, start, resolved_end)
        explicit_symbols = None
        if args.symbols:
            explicit_symbols = [s.strip() for s in args.symbols.split(',') if s.strip()]
            unknown = sorted(set(explicit_symbols) - set(symbols))
            if unknown:
                _log(f'提示：{unknown} 不在该区间的池子并集内（池表可能还没建），按其日线数据回填')
            symbols = sorted(set(symbols) | set(explicit_symbols))
        if not symbols:
            _log('池子并集为空，退出（可用 --symbols 指定股票，或先 --pool-only）')
            return 1
        if args.limit_symbols:
            symbols = symbols[:args.limit_symbols]
        _log(f'池子并集 {len(symbols)} 只（全市场 5000+ 只，实际只算这些）')

        def _on_progress(done, total, info):
            pct = done / total * 100 if total else 0
            _log(f'进度 {done}/{total} ({pct:5.1f}%)｜批次 {info["batch"]}/{info["batches"]}'
                 f'｜已写入 {info["rows"]} 行')

        result = backfill.run_backfill(
            start=start,
            end=resolved_end,
            warmup_months=args.warmup_months,
            workers=args.workers,
            symbol_batch=args.symbol_batch,
            resume=args.resume,
            build_pool=False,          # 池表上面已单独刷过
            symbols=symbols,
            on_progress=_on_progress,
        )
        _log('回填结果：' + str({k: v for k, v in result.items() if k != 'pool'}))

        # 结束后本 session 的连接可能在长时间回填期间被网络空闲断开
        # （实测 2013 Lost connection），重建一个再校验。
        db.close()
        db = SessionLocal()
        verify_date = _parse_date(args.verify_date) if args.verify_date else resolved_end
        # 默认只校验该日所属月份的池成员（几十~几百只，快）；
        # 只有显式给了 --symbols 才校验那几只，避免对全期 893 只并集做全历史窗口扫描。
        report = backfill.verify_parity(
            verify_date,
            symbols=explicit_symbols if args.symbols else None,
            tolerance=args.verify_tolerance,
            db=db,
        )
        _print_verify(report)
        return 0 if report['passed'] else 2
    finally:
        db.close()


if __name__ == '__main__':
    raise SystemExit(main())
