"""对比 2026-07 关键交易日候选池内强势股与 AI 实际买入股的评分。"""

import sys
from datetime import date

sys.path.insert(0, '.')

from app.database import SessionLocal
from app.services import backtest_engine

FOCUS_DAYS = {
    date(2026, 7, 14): {'missed': ['600428'], 'bought': ['603087']},
    date(2026, 7, 17): {'missed': ['600428'], 'bought': ['601918']},
    date(2026, 7, 20): {'missed': ['600428'], 'bought': ['603345', '002603']},
    date(2026, 7, 24): {'missed': ['600988', '601168', '002379'], 'bought': ['601600']},
    date(2026, 7, 28): {'missed': ['600428'], 'bought': ['601888']},
    date(2026, 7, 29): {'missed': ['000975', '002379', '600988', '600428'], 'bought': ['600312']},
}


def fmt(s):
    return (
        f"{s['symbol']} {s.get('name','')} layer={s.get('layer')} close={s.get('close')} "
        f"pb={s.get('pullback_score')} mom={s.get('momentum_score')} "
        f"vm={s.get('volume_momentum')} rank(按pb+mom排序后)"
    )


def main():
    db = SessionLocal()
    try:
        for d, cfg in FOCUS_DAYS.items():
            pool, _ = backtest_engine._get_pool(db, d)
            pool_sorted = sorted(
                pool,
                key=lambda s: (s.get('pullback_score', 0) + s.get('momentum_score', 0)),
                reverse=True,
            )
            rank = {s['symbol']: i + 1 for i, s in enumerate(pool_sorted)}
            by_sym = {s['symbol']: s for s in pool}
            print(f'--- {d} ---')
            for tag, syms in (('错过的强势股', cfg['missed']), ('AI 实际买入', cfg['bought'])):
                for sym in syms:
                    if sym in by_sym:
                        s = by_sym[sym]
                        print(
                            f"  {tag} {s['symbol']} {s.get('name','')} "
                            f"layer={s.get('layer')} close={s.get('close')} "
                            f"pb={s.get('pullback_score')} mom={s.get('momentum_score')} "
                            f"vm={s.get('volume_momentum')} 池内排名#{rank.get(sym)}"
                        )
                    else:
                        print(f"  {tag} {sym} 不在当日池中")
            print()
    finally:
        db.close()


if __name__ == '__main__':
    main()
