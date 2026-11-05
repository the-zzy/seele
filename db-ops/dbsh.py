#!/usr/bin/env python3
"""dbsh - 连接 MySQL 并执行 SQL 的命令行工具（seele 项目用）。

三种使用方式：
    python dbsh.py                     # 交互式 REPL（输入以 ; 结尾执行）
    python dbsh.py -e "SELECT 1"       # 直接执行单条（可含多条）SQL
    python dbsh.py path/to/file.sql    # 执行 SQL 文件（按顶层分号切分）

连接配置优先级（高 -> 低）：
    命令行参数 (--host/--port/--user/--password/--database/--db-url)
    > 环境变量 (DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME/DATABASE_URL)
    > 配置文件 db-ops/dbsh.conf（或 --config 指定；键名同环境变量）
    默认连接远程库（本地库已废弃，不再回落 seele-backend/.env）；
    密码缺失时交互式提示输入。

安全保护：
    * 默认 autocommit=OFF，REPL 中用 \\commit / \\rollback 手动控制事务
    * 非只读语句（INSERT/UPDATE/DELETE/ALTER/DROP/TRUNCATE/...）执行前要求
      确认，可用 --yes 跳过
    * --dry-run 只打印将要执行的语句，不连接数据库

依赖：pymysql（seele-backend/.venv 已安装）。
"""

import argparse
import csv
import datetime as _dt
import decimal
import getpass
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import pymysql

__version__ = '0.2.0'

MAX_CELL_WIDTH = 120       # 表格模式下单元格最大显示宽度
DEFAULT_MAX_ROWS = 1000    # 默认单次查询最大返回行数（超出截断并提示）

# 只读语句白名单（正则锚定语句开头；命中则不要求确认）
# 注意：SET GLOBAL / SET PERSIST 会改变服务器状态，不算只读
READ_ONLY_RE = re.compile(
    r'^\s*(select|show|desc|describe|explain|use|with'
    r'|set(?!\s+(global|persist)\b)'
    r'|begin|start\s+transaction|commit|rollback|savepoint)\b',
    re.IGNORECASE,
)

HELP_TEXT = """\
dbsh 命令：
  \\h, \\help          显示本帮助
  \\q, \\quit, exit    退出
  \\dt, \\tables       列出当前库的表
  \\d <表名>           查看表结构 (DESCRIBE)
  \\db, \\databases    列出所有数据库
  \\c <库名>           切换到指定数据库
  \\commit             提交当前事务
  \\rollback, \\rb     回滚当前事务
  \\status             查看连接与服务器信息

SQL 语句以 ; 结尾执行，支持多行输入。非只读语句执行前会要求确认。
"""


# ---------------------------------------------------------------- SQL 切分

def split_sql_statements(sql: str) -> list[str]:
    """按顶层分号把 SQL 文本切分为多条语句。

    正确处理：'...' / "..." 字符串（含 '' / "" 转义与 \\ 转义）、`...` 标识符、
    -- 行注释、# 行注释、/* ... */ 块注释（含 /*! ... */、/*+ ... */）。
    返回去空白的语句列表；纯注释/空内容不会产生语句。
    """
    statements: list[str] = []
    buf: list[str] = []
    has_real = False          # 缓冲区里是否存在非注释/非空白的真实内容
    i, n = 0, len(sql)
    quote: str | None = None      # ' " `
    comment: str | None = None    # -- # /*
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ''

        if comment == '/*':
            buf.append(ch)
            if ch == '*' and nxt == '/':
                buf.append(nxt)
                i += 2
                comment = None
            else:
                i += 1
            continue

        if comment in ('--', '#'):
            buf.append(ch)
            if ch == '\n':
                comment = None
            i += 1
            continue

        if quote:
            buf.append(ch)
            has_real = True
            if ch == '\\' and nxt:          # 反斜杠转义，跳过下一字符
                buf.append(nxt)
                i += 2
                continue
            if ch == quote:
                if nxt == quote:            # '' 或 "" 转义
                    buf.append(nxt)
                    i += 2
                    continue
                quote = None
            i += 1
            continue

        # 不在引号/注释内
        if ch in "'\"`":
            quote = ch
            buf.append(ch)
            has_real = True
            i += 1
            continue
        if ch == '-' and nxt == '-':
            after = sql[i + 2] if i + 2 < n else ''
            if after in ('', ' ', '\t', '\n', '\r'):   # MySQL: -- 后须跟空白
                comment = '--'
                buf.append(ch)
                i += 1
                continue
        if ch == '#':
            comment = '#'
            buf.append(ch)
            i += 1
            continue
        if ch == '/' and nxt == '*':
            comment = '/*'
            buf.append(ch)
            i += 1
            continue
        if ch == ';':
            stmt = ''.join(buf).strip()
            if stmt and has_real:
                statements.append(stmt)
            buf = []
            has_real = False
            i += 1
            continue
        buf.append(ch)
        if not ch.isspace():
            has_real = True
        i += 1

    tail = ''.join(buf).strip()
    if tail and has_real:
        statements.append(tail)
    return statements


# ------------------------------------------------------------ 配置解析

def _load_env_file(path: Path) -> dict[str, str]:
    """读取 key=value 形式的 .env / 配置文件（忽略注释与空行，值去除引号）。"""
    env: dict[str, str] = {}
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return env
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        env[key.strip()] = value.strip().strip('"\'')
    return env


def _find_config_files(args: argparse.Namespace) -> list[Path]:
    """返回要读取的配置文件列表（后者覆盖前者）。

    默认依次读 ~/.dbsh.conf（用户级）与 db-ops/dbsh.conf（项目级）；
    --config 指定时只读指定文件。
    """
    if args.config:
        return [Path(args.config)]
    files: list[Path] = []
    user_cfg = Path.home() / '.dbsh.conf'
    if user_cfg.exists():
        files.append(user_cfg)
    proj_cfg = Path(__file__).resolve().parent / 'dbsh.conf'
    if proj_cfg.exists():
        files.append(proj_cfg)
    return files


def _parse_db_url(url: str) -> dict:
    """解析 mysql:// 或 mysql+pymysql:// 连接串。"""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ('mysql', 'mysql+pymysql'):
        raise ValueError(f'不支持的连接串 scheme: {u.scheme!r}（仅支持 mysql / mysql+pymysql）')
    cfg: dict = {'host': u.hostname or '127.0.0.1'}
    if u.port:
        cfg['port'] = u.port
    if u.username:
        cfg['user'] = urllib.parse.unquote(u.username)
    if u.password:
        cfg['password'] = urllib.parse.unquote(u.password)
    db = u.path.lstrip('/')
    if db:
        cfg['database'] = urllib.parse.unquote(db)
    return cfg


def resolve_config(args: argparse.Namespace) -> dict:
    """合并命令行参数、环境变量、配置文件，得到连接配置。

    本地库已废弃，不再回落 seele-backend/.env；默认连接以
    db-ops/dbsh.conf（或 ~/.dbsh.conf）为准，指向远程库。
    """
    env = os.environ
    conf_vars: dict[str, str] = {}
    for f in _find_config_files(args):
        conf_vars.update(_load_env_file(f))

    def pick(env_name: str, default=None):
        return env.get(env_name) or conf_vars.get(env_name) or default

    cfg: dict = {'connect_timeout': args.connect_timeout}

    # 完整连接串：命令行 --db-url > 配置文件 DATABASE_URL
    db_url = args.db_url or conf_vars.get('DATABASE_URL')
    if db_url:
        cfg.update(_parse_db_url(db_url))

    cfg.setdefault('host', args.host or pick('DB_HOST', '127.0.0.1'))
    try:
        cfg.setdefault('port', args.port or int(pick('DB_PORT', '3306')))
    except (TypeError, ValueError):
        raise ValueError(f'DB_PORT 不是合法端口号: {pick("DB_PORT")!r}')
    cfg.setdefault('user', args.user or pick('DB_USER', 'root'))

    if args.password:
        cfg['password'] = args.password
    elif 'password' not in cfg:
        pw = pick('DB_PASSWORD')
        if pw:
            cfg['password'] = pw

    if args.database:
        cfg['database'] = args.database
    elif 'database' not in cfg:
        db = pick('DB_NAME')
        if db:
            cfg['database'] = db
    cfg['_ssh_target'] = args.ssh_target or pick('DB_SSH_TARGET')
    cfg['_ssh_db_host'] = args.ssh_db_host or pick('DB_SSH_DB_HOST', '127.0.0.1')
    cfg['_direct'] = args.direct
    return cfg


def start_ssh_tunnel(target: str, remote_host: str, remote_port: int,
                     timeout: int) -> tuple[subprocess.Popen, int]:
    """在本机回环地址开启临时端口转发；调用方负责关闭进程。"""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        local_port = probe.getsockname()[1]
    command = [
        'ssh', '-N', '-o', 'BatchMode=yes',
        '-o', 'ExitOnForwardFailure=yes',
        '-o', f'ConnectTimeout={timeout}',
        '-L', f'127.0.0.1:{local_port}:{remote_host}:{remote_port}',
        target,
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               creationflags=flags)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            detail = process.stderr.read().decode('utf-8', errors='replace').strip()
            stop_ssh_tunnel(process)
            raise RuntimeError(f'SSH 隧道启动失败: {detail or "进程已退出"}')
        try:
            with socket.create_connection(('127.0.0.1', local_port), timeout=0.25):
                return process, local_port
        except OSError:
            time.sleep(0.1)
    stop_ssh_tunnel(process)
    raise RuntimeError('SSH 隧道启动超时')


def stop_ssh_tunnel(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    if process.stderr:
        process.stderr.close()


def connect(cfg: dict) -> pymysql.connections.Connection:
    """建立连接；密码缺失时交互式提示。"""
    password = cfg.get('password')
    if password is None:
        try:
            password = getpass.getpass(
                f'请输入 {cfg["user"]}@{cfg["host"]}:{cfg.get("port", 3306)} 的数据库密码: '
            )
        except (EOFError, KeyboardInterrupt):
            sys.exit(2)
    return pymysql.connect(
        host=cfg['host'],
        port=cfg.get('port', 3306),
        user=cfg['user'],
        password=password,
        database=cfg.get('database') or None,
        charset='utf8mb4',
        autocommit=False,
        connect_timeout=cfg.get('connect_timeout', 10),
    )


# ------------------------------------------------------------ 语句分类与确认

def _safe_input(prompt: str = '') -> str:
    """input() 的安全封装。

    Python 3.13 的 input() 在 stdin 为终端时会走 _pyrepl（新版 readline），
    它会调用 GetConsoleScreenBufferInfo 获取控制台尺寸；当 stdout 被重定向为
    管道/文件时该调用失败（WinError 123），stdlib 内部会无限重试导致卡死。
    此处检测到该场景时退回普通读取，规避此问题。
    """
    if sys.stdin.isatty() and not sys.stdout.isatty():
        if prompt:
            sys.stdout.write(prompt)
            sys.stdout.flush()
        line = sys.stdin.readline()
        if line == '':
            raise EOFError
        return line.rstrip('\n')
    return input(prompt)


def _strip_leading_comments(stmt: str) -> str:
    """去掉语句开头的注释与空白，返回剩余部分（用于关键字分类）。

    语句常以注释行开头（如 migrations 脚本），关键字分类应看注释之后的
    第一个真实 token，否则 `-- xxx\nSET @v := ...` 会被误判为非只读。
    """
    i, n = 0, len(stmt)
    while i < n:
        while i < n and stmt[i].isspace():
            i += 1
        if stmt.startswith('--', i):
            j = stmt.find('\n', i)
            i = n if j == -1 else j + 1
            continue
        if stmt.startswith('#', i):
            j = stmt.find('\n', i)
            i = n if j == -1 else j + 1
            continue
        if stmt.startswith('/*', i):
            j = stmt.find('*/', i + 2)
            i = n if j == -1 else j + 2
            continue
        break
    return stmt[i:]


def is_read_only(stmt: str) -> bool:
    return bool(READ_ONLY_RE.match(_strip_leading_comments(stmt)))


def _preview(stmt: str, limit: int = 120) -> str:
    one_line = ' '.join(stmt.split())
    return one_line if len(one_line) <= limit else one_line[: limit - 3] + '...'


def confirm_write(stmt: str, yes: bool) -> bool:
    """非只读语句执行前确认；--yes 跳过，输入非 y/yes 或 EOF 视为取消。"""
    if yes:
        return True
    try:
        ans = _safe_input(f'将执行非只读语句，确认继续？\n  {_preview(stmt)}\n(y/N): ')
    except (EOFError, KeyboardInterrupt):
        return False
    return ans.strip().lower() in ('y', 'yes')


# ------------------------------------------------------------ 结果输出

def _cell_str(value) -> str:
    if value is None:
        return 'NULL'
    if isinstance(value, _dt.datetime):
        return value.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, bytes):
        return f'<bytes:{len(value)}>'
    s = str(value)
    return s.replace('\n', '\\n').replace('\r', '\\r')


def _json_value(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat(sep=' ') if isinstance(value, _dt.datetime) else value.isoformat()
    return str(value)


def print_table(headers: list[str], rows: list[tuple], out) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            w = min(len(_cell_str(cell)), MAX_CELL_WIDTH)
            if i < len(widths) and w > widths[i]:
                widths[i] = w

    def fmt_row(cells) -> str:
        parts = []
        for i, w in enumerate(widths):
            s = _cell_str(cells[i]) if i < len(cells) else ''
            if len(s) > MAX_CELL_WIDTH:
                s = s[: MAX_CELL_WIDTH - 3] + '...'
            parts.append(' ' + s.ljust(w) + ' ')
        return '|' + '|'.join(parts) + '|'

    sep = '+' + '+'.join('-' * (w + 2) for w in widths) + '+'
    out.write(sep + '\n')
    out.write(fmt_row(headers) + '\n')
    out.write(sep + '\n')
    for row in rows:
        out.write(fmt_row(row) + '\n')
    out.write(sep + '\n')


def print_csv(headers: list[str], rows: list[tuple], out) -> None:
    w = csv.writer(out, lineterminator='\n')
    w.writerow(headers)
    for row in rows:
        w.writerow(['' if c is None else _cell_str(c) for c in row])


def print_json(headers: list[str], rows: list[tuple], out) -> None:
    data = [dict(zip(headers, (_json_value(c) for c in row))) for row in rows]
    json.dump(data, out, ensure_ascii=False, default=str)
    out.write('\n')


def _print_result(fmt: str, headers: list[str], rows: list[tuple], truncated: bool, out) -> None:
    if fmt == 'csv':
        print_csv(headers, rows, out)
    elif fmt == 'json':
        print_json(headers, rows, out)
    else:
        print_table(headers, rows, out)
        print(f'({len(rows)} rows{"，已截断（用 --max-rows 调整）" if truncated else ""})')


# ------------------------------------------------------------ 语句执行

def _fetch_rows(cur, max_rows: int) -> tuple[list[tuple], bool]:
    """拉取结果，超过 max_rows 后继续排空结果集但不缓存。"""
    rows: list[tuple] = []
    truncated = False
    while True:
        batch = cur.fetchmany(200)
        if not batch:
            break
        for r in batch:
            if len(rows) < max_rows:
                rows.append(r)
            else:
                truncated = True
    return rows, truncated


def run_statement(
    conn,
    stmt: str,
    *,
    fmt: str = 'table',
    out=None,
    yes: bool = False,
    max_rows: int = DEFAULT_MAX_ROWS,
    dry_run: bool = False,
    commit_after: bool = False,
) -> int:
    """执行单条语句。

    返回 0 成功；2 表示用户取消了非只读语句。执行出错抛出 pymysql.MySQLError。
    commit_after=True 时在成功执行后自动 COMMIT（用于 -e / 文件模式）。
    """
    out = out or sys.stdout
    read_only = is_read_only(stmt)

    if dry_run:
        kind = 'READ' if read_only else 'WRITE'
        out.write(f'[DRY-RUN][{kind}] {_preview(stmt)}\n')
        return 0

    if not read_only and not confirm_write(stmt, yes):
        out.write('已取消执行。\n')
        return 2

    with conn.cursor() as cur:
        cur.execute(stmt)
        first_set = True
        while True:
            if cur.description:
                headers = [d[0] for d in cur.description]
                rows, truncated = _fetch_rows(cur, max_rows)
                _print_result(fmt, headers, rows, truncated, out)
            elif first_set:
                out.write(f'Query OK, {cur.rowcount} rows affected\n')
            first_set = False
            if not cur.nextset():
                break

    if commit_after and not read_only:
        conn.commit()
    return 0


def _query_scalar(conn, sql: str):
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            row = cur.fetchone()
            return row[0] if row else None
    except pymysql.MySQLError:
        return None


# ------------------------------------------------------------ 三种使用模式

def _run_meta(conn, line: str, args: argparse.Namespace, out) -> None:
    """处理 REPL 中以 \\ 开头的元命令。"""
    parts = line.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ''

    def exec_stmt(sql: str) -> None:
        try:
            run_statement(conn, sql, fmt=args.format, out=out, yes=args.yes,
                          max_rows=args.max_rows)
        except pymysql.MySQLError as e:
            conn.rollback()
            out.write(f'错误: {e}\n')

    if cmd in ('\\h', '\\help', '\\?'):
        out.write(HELP_TEXT)
    elif cmd in ('\\dt', '\\tables'):
        exec_stmt('SHOW TABLES')
    elif cmd in ('\\d', '\\desc', '\\describe'):
        if not arg:
            out.write('用法: \\d <表名>\n')
            return
        exec_stmt(f'DESCRIBE `{arg.replace("`", "``")}`')
    elif cmd in ('\\db', '\\databases'):
        exec_stmt('SHOW DATABASES')
    elif cmd in ('\\c', '\\use', '\\connect'):
        if not arg:
            out.write('用法: \\c <数据库名>\n')
            return
        exec_stmt(f'USE `{arg.replace("`", "``")}`')
    elif cmd == '\\commit':
        conn.commit()
        out.write('已提交。\n')
    elif cmd in ('\\rollback', '\\rb'):
        conn.rollback()
        out.write('已回滚。\n')
    elif cmd == '\\status':
        # 注意：current_user 是 MySQL 保留字，别名须避开
        exec_stmt('SELECT VERSION() AS version, CURRENT_USER() AS login_user, '
                  'DATABASE() AS `database`, CONNECTION_ID() AS connection_id')
    else:
        out.write(f'未知命令: {cmd}（输入 \\help 查看帮助）\n')


def repl(conn, cfg: dict, args: argparse.Namespace) -> int:
    out = sys.stdout
    current_db = cfg.get('database') or _query_scalar(conn, 'SELECT DATABASE()')
    version = _query_scalar(conn, 'SELECT VERSION()') or '?'
    out.write(f'已连接 {cfg["user"]}@{cfg["host"]}:{cfg.get("port", 3306)}  (MySQL {version})\n')
    out.write('输入 SQL 语句（以 ; 结尾执行），\\help 查看命令，exit 或 \\q 退出。\n')

    buffer = ''
    while True:
        prompt = f'dbsh [{current_db or "(none)"}]> ' if not buffer else '          -> '
        try:
            line = _safe_input(prompt)
        except EOFError:
            out.write('\n')
            break
        except KeyboardInterrupt:
            out.write('\n')
            buffer = ''
            continue

        stripped = line.strip()
        if not buffer and not stripped:
            continue
        if not buffer and stripped:
            low = stripped.lower()
            if low in ('exit', 'quit', '\\q', '\\quit'):
                break
            if stripped.startswith('\\'):
                _run_meta(conn, stripped, args, out)
                current_db = _query_scalar(conn, 'SELECT DATABASE()') or current_db
                continue

        buffer += line + '\n'
        statements = split_sql_statements(buffer)
        ends_with_semi = buffer.rstrip().endswith(';')
        if not ends_with_semi:
            if not statements and not buffer.strip():
                buffer = ''
            continue  # 语句未结束，继续收集多行输入

        for stmt in statements:
            try:
                run_statement(conn, stmt, fmt=args.format, out=out,
                              yes=args.yes, max_rows=args.max_rows)
            except pymysql.MySQLError as e:
                conn.rollback()
                out.write(f'错误: {e}\n')
        current_db = _query_scalar(conn, 'SELECT DATABASE()') or current_db
        buffer = ''
    return 0


def run_execute(conn, sql: str, args: argparse.Namespace) -> int:
    statements = split_sql_statements(sql)
    if not statements:
        print('没有可执行的语句。')
        return 0
    for stmt in statements:
        try:
            code = run_statement(conn, stmt, fmt=args.format, yes=args.yes,
                                 max_rows=args.max_rows, commit_after=True)
        except pymysql.MySQLError as e:
            conn.rollback()
            print(f'错误: {e}', file=sys.stderr)
            return 1
        if code == 2:
            return 0  # 用户取消了非只读语句
    return 0


def run_file(conn, path: str, args: argparse.Namespace) -> int:
    sql = Path(path).read_text(encoding='utf-8')
    statements = split_sql_statements(sql)
    if not statements:
        print('文件中没有可执行的 SQL 语句。')
        return 0

    total = len(statements)
    for idx, stmt in enumerate(statements, 1):
        print(f'-- [{idx}/{total}] {_preview(stmt)}')
        if args.dry_run:
            print(f'   [DRY-RUN][{"READ" if is_read_only(stmt) else "WRITE"}]')
            continue
        try:
            code = run_statement(conn, stmt, fmt=args.format, yes=args.yes,
                                 max_rows=args.max_rows, commit_after=True)
        except pymysql.MySQLError as e:
            conn.rollback()
            print(f'   [FAIL] {e}', file=sys.stderr)
            print(f'执行中止：第 {idx} 条语句失败。', file=sys.stderr)
            return 1
        if code == 2:
            print('   [SKIP] 用户取消')
    print('[DONE]')
    return 0


# ---------------------------------------------------------------- 入口

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='dbsh',
        description='连接 MySQL 并执行 SQL 的命令行工具。'
                    '不带参数进入交互式 REPL；详见 db-ops/dbsh.md。',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            '连接配置优先级：命令行参数 > 环境变量(DB_HOST/DB_PORT/DB_USER/'
            'DB_PASSWORD/DB_NAME/DATABASE_URL) > seele-backend/.env\n'
            '安全：默认 autocommit=OFF；非只读语句执行前需确认（--yes 跳过）。'
        ),
    )
    parser.add_argument('sql_file', nargs='?', metavar='SQL_FILE',
                        help='要执行的 SQL 文件路径（按顶层分号切分，逐条执行）')
    parser.add_argument('-e', '--execute', metavar='SQL',
                        help='直接执行给定 SQL（可含多条语句），执行后退出')

    g = parser.add_argument_group('连接参数（优先级高于环境变量）')
    g.add_argument('--config', metavar='PATH',
                   help='配置文件路径（默认依次读 ~/.dbsh.conf 与 db-ops/dbsh.conf）')
    g.add_argument('--host', help='数据库主机')
    g.add_argument('--port', type=int, help='数据库端口，默认 3306')
    g.add_argument('--user', help='数据库用户')
    g.add_argument('--password', help='数据库密码（不传且无环境变量时交互式提示）')
    g.add_argument('--database', '--db', dest='database', help='目标数据库名')
    g.add_argument('--db-url', metavar='URL',
                   help='完整连接串，如 mysql+pymysql://user:pass@host:3306/db')
    g.add_argument('--connect-timeout', type=int, default=10, metavar='N',
                   help='连接超时（秒），默认 10')
    g.add_argument('--ssh-target', metavar='USER@HOST',
                   help='SSH 跳板目标；也可在配置文件写 DB_SSH_TARGET')
    g.add_argument('--ssh-db-host', metavar='HOST',
                   help='SSH 服务器所见的数据库地址，默认 127.0.0.1')
    g.add_argument('--direct', action='store_true',
                   help='忽略已配置的 SSH 隧道，直接连接数据库')

    g = parser.add_argument_group('输出与安全')
    g.add_argument('--format', choices=['table', 'csv', 'json'], default='table',
                   help='输出格式，默认 table')
    g.add_argument('--csv', action='store_true', help='简写：--format csv')
    g.add_argument('--json', action='store_true', help='简写：--format json')
    g.add_argument('-y', '--yes', action='store_true', help='跳过非只读语句的确认')
    g.add_argument('--dry-run', action='store_true',
                   help='只打印将要执行的语句并分类，不连接数据库')
    g.add_argument('--max-rows', type=int, default=DEFAULT_MAX_ROWS, metavar='N',
                   help=f'单次查询最大返回行数，默认 {DEFAULT_MAX_ROWS}')
    parser.add_argument('--version', action='version', version=f'dbsh {__version__}')
    return parser


def main(argv: list[str] | None = None) -> int:
    # 统一 UTF-8 输出，避免 Windows 控制台代码页（GBK）导致中文乱码，
    # 也保证 --csv/--json 输出到文件/管道时编码一致。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError, OSError):
            pass

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.sql_file and args.execute:
        parser.error('SQL_FILE 与 -e/--execute 不能同时使用')
    if args.dry_run and not (args.sql_file or args.execute):
        parser.error('--dry-run 需要配合 SQL_FILE 或 -e/--execute 使用')

    if args.json:
        args.format = 'json'
    elif args.csv:
        args.format = 'csv'

    # --dry-run：不建立连接，只解析并打印语句
    if args.dry_run:
        if args.sql_file:
            sql = Path(args.sql_file).read_text(encoding='utf-8')
        else:
            sql = args.execute
        statements = split_sql_statements(sql)
        if not statements:
            print('没有可执行的 SQL 语句。')
            return 0
        for idx, stmt in enumerate(statements, 1):
            print(f'[{idx}/{len(statements)}] '
                  f'[{"READ" if is_read_only(stmt) else "WRITE"}] {_preview(stmt)}')
        return 0

    try:
        cfg = resolve_config(args)
    except ValueError as e:
        print(f'配置错误: {e}', file=sys.stderr)
        return 2

    tunnel = None
    try:
        if cfg['_ssh_target'] and not cfg['_direct']:
            tunnel, local_port = start_ssh_tunnel(
                cfg['_ssh_target'], cfg['_ssh_db_host'], cfg['port'],
                cfg['connect_timeout'],
            )
            cfg['host'] = '127.0.0.1'
            cfg['port'] = local_port
        conn = connect(cfg)
    except (RuntimeError, OSError) as e:
        print(f'连接失败: {e}', file=sys.stderr)
        return 1
    except pymysql.err.OperationalError as e:
        code = getattr(e, 'args', (None,))[0]
        hint = {
            2003: '无法连接数据库（主机不可达或端口未开放）',
            1045: '认证失败，请检查用户名/密码',
            1049: '数据库不存在，请检查库名',
            1130: '当前 IP 未被 MySQL 授权（Host ... is not allowed）。'
                  '若远程库只允许本机连接，请先用 SSH 隧道，再连 127.0.0.1:本地端口',
        }.get(code, '')
        print(f'连接失败: {e}', file=sys.stderr)
        if hint:
            print(f'提示: {hint}', file=sys.stderr)
        return 1
    except pymysql.MySQLError as e:
        print(f'连接失败: {e}', file=sys.stderr)
        return 1
    finally:
        if 'conn' not in locals() and tunnel is not None:
            stop_ssh_tunnel(tunnel)

    try:
        if args.execute:
            return run_execute(conn, args.execute, args)
        if args.sql_file:
            return run_file(conn, args.sql_file, args)
        return repl(conn, cfg, args)
    except pymysql.MySQLError as e:
        print(f'错误: {e}', file=sys.stderr)
        return 1
    finally:
        conn.close()
        if tunnel is not None:
            stop_ssh_tunnel(tunnel)


if __name__ == '__main__':
    sys.exit(main())
