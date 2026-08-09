"""对比提示词历史版本的差异"""

import json
import sys

sys.path.insert(0, '.')

from app.database import SessionLocal
from sqlalchemy import text


def main():
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                'SELECT version, note, created_at, segments_json '
                'FROM backtest_prompt_version ORDER BY version'
            )
        ).all()
        print(f'版本数: {len(rows)}')
        for r in rows:
            print(f'  v{r[0]} note={r[1]} time={r[2]}')
        if not rows:
            return

        # 逐版本比较每个分段的 content
        prev = None
        for r in rows:
            segs = {s['segment_key']: s['content'] for s in json.loads(r[3])}
            if prev is not None:
                changed = [
                    k for k in segs
                    if prev.get(k) != segs.get(k)
                ]
                print(f'  v{prev_version} -> v{r[0]} 变化分段: {changed or "无"}')
                for k in changed:
                    a, b = prev[k], segs[k]
                    print(f'    [{k}]')
                    print(f'      v{prev_version}: {a[:100]}')
                    print(f'      v{r[0]}: {b[:100]}')
            prev = segs
            prev_version = r[0]

        # 当前生效版本
        cur = db.execute(text('SELECT DISTINCT version FROM backtest_prompt_segment')).all()
        print('当前生效版本:', [c[0] for c in cur])
    finally:
        db.close()


if __name__ == '__main__':
    main()
