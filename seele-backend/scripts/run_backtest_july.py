"""运行 2026-07 全月回测（使用优化后的提示词），并输出进度与结果摘要。

用法（在 seele-backend 目录下）：
    .venv\\Scripts\\python.exe scripts\\run_backtest_july.py
"""

import json
import sys
import time
import uuid
from datetime import datetime

sys.path.insert(0, '.')

from app import models, schemas
from app.crud import backtest_run_crud
from app.database import SessionLocal
from app.services import backtest_engine


def _log(msg: str) -> None:
    print(f'[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}', flush=True)


def main() -> None:
    task_id = f'july-2026-{uuid.uuid4().hex[:8]}'
    db = SessionLocal()
    try:
        task = models.BacktestTask(
            task_id=task_id,
            run_id=None,
            status='running',
            progress_current=0,
            progress_total=0,
        )
        db.add(task)
        db.commit()
        _log(f'task_id={task_id}')

        obj_in = schemas.BacktestCreate(
            start_date='2026-07-01',
            end_date='2026-07-31',
            initial_capital=40000.0,
            ai_model='deepseek-v4-pro',
        )
        result = backtest_engine.create_run(db, obj_in)
        run = result['run']
        db.query(models.BacktestTask).filter(
            models.BacktestTask.task_id == task_id
        ).update({'run_id': run.id})
        db.commit()
        _log(f'created run_id={run.id}, 首日 reasoning={result["reasoning"]}')

        def on_progress(cur: int, total: int) -> None:
            _log(f'progress {cur}/{total}')

        res = backtest_engine.run_until_end(
            db, run.id, task_id, on_progress=on_progress
        )
        _log(f'run_until_end result: {json.dumps(res, ensure_ascii=False, default=str)}')

        # 汇总
        run = backtest_run_crud.get_by_id(db, run.id)
        summary = {
            'run_id': run.id,
            'status': run.status,
            'start_date': str(run.start_date),
            'end_date': str(run.end_date),
            'current_date': str(run.current_date),
            'initial_capital': float(run.initial_capital),
            'cash': float(run.cash),
            'total_market_value': float(run.total_market_value),
            'total_return_pct': float(run.total_return_pct),
            'ai_model': run.ai_model,
        }
        _log(f'SUMMARY {json.dumps(summary, ensure_ascii=False)}')
    except Exception as exc:
        _log(f'ERROR {exc!r}')
        db.rollback()
        db.query(models.BacktestTask).filter(
            models.BacktestTask.task_id == task_id
        ).update({'status': 'failed', 'error': str(exc), 'finished_at': datetime.now()})
        db.commit()
        raise
    finally:
        db.close()
if __name__ == '__main__':
    main()
