"""通过 dbsh 读取板块代码并导出历史日线 SQL，供本机远程库导入。"""
import concurrent.futures
import argparse
import json
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.sector_history import fetch_board_history  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def sql_number(value):
    return 'NULL' if value is None else str(value)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('--market', action='store_true', help='导出东方财富概念和 ETF 历史日线')
    args = parser.parse_args()
    output = args.output
    sql = ("SELECT code AS board_code FROM board_info WHERE (category='concept' AND source='em') OR category='etf'"
           if args.market else 'SELECT DISTINCT board_code FROM stock_sector_level')
    result = subprocess.run([
        sys.executable, str(ROOT / 'db-ops/dbsh.py'), '-e',
        sql, '--json', '--max-rows', '5000',
    ], cwd=ROOT, capture_output=True, text=True, check=True)
    codes = [row['board_code'] for row in json.loads(result.stdout)]
    if len(codes) < 400:
        raise ValueError(f'板块仅 {len(codes)} 个，拒绝导出')
    output.parent.mkdir(parents=True, exist_ok=True)
    failures = []
    total = 0
    previous_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(30)
    try:
        with output.open('w', encoding='utf-8') as out:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                futures = {executor.submit(fetch_board_history, code): code for code in codes}
                for done, future in enumerate(concurrent.futures.as_completed(futures), 1):
                    code = futures[future]
                    try:
                        records = future.result()
                        for start in range(0, len(records), 500):
                            values = []
                            for row in records[start:start + 500]:
                                values.append("('%s','%s',%s,%s,%s,%s,%s,%s,%s)" % (
                                    code, row['trade_date'], *(sql_number(row[key]) for key in
                                    ('open', 'high', 'low', 'close', 'volume', 'amount', 'pct_chg'))))
                            out.write('INSERT INTO board_daily (code,trade_date,open,high,low,close,volume,amount,pct_chg) VALUES\n')
                            out.write(',\n'.join(values))
                            out.write(' ON DUPLICATE KEY UPDATE open=VALUES(open),high=VALUES(high),low=VALUES(low),close=VALUES(close),volume=VALUES(volume),amount=VALUES(amount),pct_chg=VALUES(pct_chg);\n')
                        total += len(records)
                    except Exception as exc:
                        failures.append(code)
                        print(f'\n{code}: {exc}', file=sys.stderr)
                    if done % 25 == 0 or done == len(codes):
                        print(f'{done}/{len(codes)} boards, {total} rows, {len(failures)} failed', flush=True)
    finally:
        socket.setdefaulttimeout(previous_timeout)
    print(f'输出 {output}，失败板块: {failures}')
    if failures:
        raise RuntimeError('存在失败板块；可导入成功部分，失败部分需重试')


if __name__ == '__main__':
    main()
