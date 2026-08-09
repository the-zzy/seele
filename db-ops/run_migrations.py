#!/usr/bin/env python3
"""Seele lightweight database migration runner.

Usage:
    cd db-ops
    DB_URL="mysql+pymysql://root:pass@localhost:3306/seele" python run_migrations.py
    DB_URL="mysql+pymysql://root:pass@localhost:3306/seele" python run_migrations.py --dry-run
    DB_URL="mysql+pymysql://root:pass@localhost:3306/seele" python run_migrations.py --version 3.0.0
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import pymysql


MIGRATIONS_DIR = Path(__file__).resolve().parent / 'migrations'


def _get_database_url() -> str:
    """获取数据库连接 URL。"""
    url = os.getenv('DB_URL')
    if url:
        return url

    env_file = Path(__file__).resolve().parents[1] / 'seele-backend' / '.env'
    if env_file.exists():
        env_vars = {}
        with env_file.open(encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                env_vars[key.strip()] = value.strip().strip('"\'')

        # 优先读取完整的 DATABASE_URL
        if 'DATABASE_URL' in env_vars:
            return env_vars['DATABASE_URL']

        # 否则从分散的配置组装
        required = ['DB_HOST', 'DB_PORT', 'DB_USER', 'DB_PASSWORD', 'DB_NAME']
        if all(k in env_vars for k in required):
            return (
                f"mysql+pymysql://{env_vars['DB_USER']}:"
                f"{env_vars['DB_PASSWORD']}@{env_vars['DB_HOST']}:"
                f"{env_vars['DB_PORT']}/{env_vars['DB_NAME']}"
            )

    raise RuntimeError(
        'DB_URL not set and database config not found in seele-backend/.env. '
        'Please set DB_URL environment variable.'
    )


def _parse_mysql_url(url: str) -> dict:
    """解析 mysql+pymysql://user:password@host:port/dbname 格式。"""
    m = re.match(r'mysql\+pymysql://([^:]+):([^@]*)@([^:/]+):(\d+)/(.+)', url)
    if not m:
        raise ValueError(f'Unsupported DB_URL format: {url}')
    return {
        'user': m.group(1),
        'password': m.group(2),
        'host': m.group(3),
        'port': int(m.group(4)),
        'database': m.group(5),
    }


def _ensure_schema_migrations_table(conn) -> None:
    """确保 schema_migrations 表存在。"""
    schema_sql = (MIGRATIONS_DIR / 'schema_migrations.sql').read_text(encoding='utf-8')
    with conn.cursor() as cur:
        cur.execute(schema_sql)
    conn.commit()


def _discover_versions() -> list[dict]:
    """发现所有带 manifest.json 的版本目录，按语义版本排序。"""
    versions = []
    for item in sorted(MIGRATIONS_DIR.iterdir()):
        manifest = item / 'manifest.json'
        if item.is_dir() and manifest.exists():
            data = json.loads(manifest.read_text(encoding='utf-8'))
            data['_dir'] = item
            versions.append(data)

    def _sem_ver_key(v: dict) -> tuple:
        try:
            return tuple(int(x) for x in v['version'].split('.'))
        except ValueError:
            return (0,)

    versions.sort(key=_sem_ver_key)
    return versions


def _file_checksum(path: Path) -> str:
    """计算文件 SHA256 checksum。"""
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _run_script(
    conn,
    version: str,
    script_path: Path,
    dry_run: bool,
    force: bool,
) -> bool:
    """执行单个迁移脚本并记录结果。"""
    checksum = _file_checksum(script_path)
    script_name = script_path.name

    with conn.cursor() as cur:
        cur.execute(
            'SELECT checksum, success FROM schema_migrations '
            'WHERE version = %s AND script_name = %s',
            (version, script_name),
        )
        row = cur.fetchone()
        if row:
            existing_checksum, success = row
            if existing_checksum == checksum and success:
                print(f'  [SKIP] {script_name} already applied')
                return True
            if existing_checksum != checksum:
                raise RuntimeError(
                    f'{script_name} checksum mismatch: '
                    f'expected {checksum}, found {existing_checksum}'
                )
            if success or not force:
                raise RuntimeError(
                    f'{script_name} was previously failed. '
                    'Use --force to retry or fix manually.'
                )

    sql = script_path.read_text(encoding='utf-8')
    print(f'  [RUN]  {script_name}')

    if dry_run:
        print(f'  [DRY-RUN] would execute {len(sql)} chars')
        return True

    start = time.time()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
    except Exception as e:
        conn.rollback()
        elapsed = int((time.time() - start) * 1000)
        with conn.cursor() as cur:
            cur.execute(
                'INSERT INTO schema_migrations '
                '(version, script_name, checksum, execution_time_ms, success) '
                'VALUES (%s, %s, %s, %s, 0) '
                'ON DUPLICATE KEY UPDATE checksum=VALUES(checksum), '
                'execution_time_ms=VALUES(execution_time_ms), success=0, applied_at=CURRENT_TIMESTAMP',
                (version, script_name, checksum, elapsed),
            )
        conn.commit()
        raise RuntimeError(f'Failed to run {script_name}: {e}') from e

    elapsed = int((time.time() - start) * 1000)
    with conn.cursor() as cur:
        cur.execute(
            'INSERT INTO schema_migrations '
            '(version, script_name, checksum, execution_time_ms, success) '
            'VALUES (%s, %s, %s, %s, 1) '
            'ON DUPLICATE KEY UPDATE checksum=VALUES(checksum), '
            'execution_time_ms=VALUES(execution_time_ms), success=1, applied_at=CURRENT_TIMESTAMP',
            (version, script_name, checksum, elapsed),
        )
    conn.commit()
    print(f'  [OK]   {script_name} ({elapsed}ms)')
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description='Seele DB migration runner')
    parser.add_argument('--version', help='Only run migrations for this version')
    parser.add_argument('--dry-run', action='store_true', help='Print what would run')
    parser.add_argument('--force', action='store_true', help='Retry previously failed migrations')
    args = parser.parse_args()

    db_url = _get_database_url()
    cfg = _parse_mysql_url(db_url)

    conn = pymysql.connect(
        host=cfg['host'],
        port=cfg['port'],
        user=cfg['user'],
        password=cfg['password'],
        database=cfg['database'],
        charset='utf8mb4',
        autocommit=False,
        client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS,
    )

    try:
        _ensure_schema_migrations_table(conn)
        versions = _discover_versions()
        if not versions:
            print('[WARN] No migration versions found')
            return 0

        for v in versions:
            if args.version and v['version'] != args.version:
                continue
            print(f"[VERSION] {v['version']} (baseline {v.get('baseline', '-')})")
            for script_name in v.get('scripts', []):
                script_path = v['_dir'] / script_name
                if not script_path.exists():
                    raise RuntimeError(f'Script not found: {script_path}')
                _run_script(conn, v['version'], script_path, args.dry_run, args.force)
        print('[DONE]')
        return 0
    finally:
        conn.close()


if __name__ == '__main__':
    sys.exit(main())
