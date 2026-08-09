#!/usr/bin/env bash
set -euo pipefail

# 在远程服务器上执行，覆盖持仓管理数据
# 用法：REMOTE_DB_PASS=xxx ./import_portfolio_remote.sh /tmp/portfolio_data_xxx.sql

REMOTE_DB_HOST=${REMOTE_DB_HOST:-127.0.0.1}
REMOTE_DB_PORT=${REMOTE_DB_PORT:-3306}
REMOTE_DB_USER=${REMOTE_DB_USER:-seele}
REMOTE_DB_PASS=${REMOTE_DB_PASS:-}
REMOTE_DB_NAME=${REMOTE_DB_NAME:-seele}

DUMP_FILE=${1:-}

if [[ -z "$DUMP_FILE" ]]; then
  echo "用法: $0 <dump_file.sql>"
  exit 1
fi

if [[ ! -f "$DUMP_FILE" ]]; then
  echo "错误: 找不到文件 $DUMP_FILE"
  exit 1
fi

echo "开始清空并导入持仓管理数据到 $REMOTE_DB_NAME"

mysql \
  --host="$REMOTE_DB_HOST" \
  --port="$REMOTE_DB_PORT" \
  --user="$REMOTE_DB_USER" \
  --password="$REMOTE_DB_PASS" \
  "$REMOTE_DB_NAME" <<'EOF'
SET FOREIGN_KEY_CHECKS = 0;
TRUNCATE TABLE portfolio_trade;
TRUNCATE TABLE portfolio_position;
TRUNCATE TABLE portfolio_closed;
TRUNCATE TABLE portfolio_daily_position;
TRUNCATE TABLE portfolio_daily_summary;
TRUNCATE TABLE portfolio_config;
EOF

mysql \
  --host="$REMOTE_DB_HOST" \
  --port="$REMOTE_DB_PORT" \
  --user="$REMOTE_DB_USER" \
  --password="$REMOTE_DB_PASS" \
  "$REMOTE_DB_NAME" < "$DUMP_FILE"

mysql \
  --host="$REMOTE_DB_HOST" \
  --port="$REMOTE_DB_PORT" \
  --user="$REMOTE_DB_USER" \
  --password="$REMOTE_DB_PASS" \
  "$REMOTE_DB_NAME" <<'EOF'
SET FOREIGN_KEY_CHECKS = 1;
EOF

echo "导入完成"
