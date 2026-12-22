"""导出东方财富概念板块及成分的 SQL，供 dbsh 导入远程库。"""
import concurrent.futures
import socket
import sys
from pathlib import Path

from pymysql.converters import escape_string

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.sector_levels import _fetch  # noqa: E402


def main():
    output = Path(sys.argv[1])
    boards = _fetch('m:90+t:3+f:!50')
    if len(boards) < 300:
        raise ValueError(f'仅获取 {len(boards)} 个概念，拒绝导出')
    members = {}
    previous_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = {executor.submit(_fetch, f'b:{b["f12"]}+f:!50', 'f12,f14'): b for b in boards}
            for done, future in enumerate(concurrent.futures.as_completed(futures), 1):
                board = futures[future]
                members[board['f12']] = future.result()
                if done % 50 == 0 or done == len(boards):
                    print(f'{done}/{len(boards)}', flush=True)
    finally:
        socket.setdefaulttimeout(previous_timeout)
    rows = [(board['f12'], str(stock['f12']), stock.get('f14') or '')
            for board in boards for stock in members[board['f12']]]
    if len(rows) < 10000:
        raise ValueError(f'成分仅 {len(rows)} 条，拒绝导出')
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('w', encoding='utf-8') as out:
        for start in range(0, len(boards), 300):
            values = [f"('{b['f12']}','{escape_string(b['f14'])}','concept','em')" for b in boards[start:start + 300]]
            out.write('INSERT INTO board_info (code,name,category,source) VALUES ' + ','.join(values)
                      + ' ON DUPLICATE KEY UPDATE name=VALUES(name),category=VALUES(category),source=VALUES(source);\n')
        for start in range(0, len(rows), 500):
            values = [f"('{code}','{symbol}','{escape_string(name)}',CURDATE())"
                      for code, symbol, name in rows[start:start + 500]]
            out.write('INSERT INTO board_constituent (board_code,constituent_symbol,name,update_date) VALUES '
                      + ','.join(values)
                      + ' ON DUPLICATE KEY UPDATE name=VALUES(name),update_date=VALUES(update_date);\n')
    print(f'输出 {len(boards)} 个概念、{len(rows)} 条成分 → {output}')


if __name__ == '__main__':
    main()
