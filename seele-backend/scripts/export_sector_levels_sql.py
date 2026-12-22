"""抓取东方财富三级行业并导出供 dbsh 执行的 SQL。"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

from pymysql.converters import escape_string

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.sector_levels import fetch_sector_levels  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    boards, members = fetch_sector_levels(lambda n, total: print(f'\r{n}/{total}', end='', flush=True))
    values = {}
    snapshot_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    for level, board in boards:
        pct = board.get('f3')
        pct_sql = str(float(pct)) if isinstance(pct, (int, float)) else 'NULL'
        for symbol in members[(level, board['f12'])]:
            key = (symbol, level)
            if key in values:
                raise ValueError(f'同一股票在同级行业重复: {key}')
            values[key] = f"('{escape_string(symbol)}',{level},'{escape_string(board['f12'])}','{escape_string(board['f14'])}',{pct_sql},'{snapshot_at}')"
    if len(values) < 10000:
        raise ValueError(f'成分映射仅 {len(values)} 条，拒绝导出不完整数据')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('w', encoding='utf-8') as out:
        rows = list(values.values())
        for start in range(0, len(rows), 500):
            out.write('INSERT INTO stock_sector_level (symbol,level,board_code,board_name,change_pct,quoted_at) VALUES\n')
            out.write(',\n'.join(rows[start:start + 500]))
            out.write(' ON DUPLICATE KEY UPDATE board_code=VALUES(board_code),board_name=VALUES(board_name),change_pct=VALUES(change_pct),quoted_at=VALUES(quoted_at);\n')
        out.write(f"DELETE FROM stock_sector_level WHERE quoted_at < '{snapshot_at}';\n")
    print(f'\n{len(boards)} 个板块、{len(values)} 条映射、{len({key[0] for key in values})} 只股票 → {args.output}')


if __name__ == '__main__':
    main()
