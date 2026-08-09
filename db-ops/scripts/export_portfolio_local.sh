#!/usr/bin/env bash
set -euo pipefail

# 导出本地持仓管理数据（仅数据，不覆盖表结构）
# 用法：LOCAL_DB_PASS=xxx ./export_portfolio_local.sh

LOCAL_DB_HOST=${LOCAL_DB_HOST:-127.0.0.1}
LOCAL_DB_PORT=${LOCAL_DB_PORT:-3306}
LOCAL_DB_USER=${LOCAL_DB_USER:-root}
LOCAL_DB_PASS=${LOCAL_DB_PASS:-}
LOCAL_DB_NAME=${LOCAL_DB_NAME:-seele}

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
DUMP_FILE="$SCRIPT_DIR/portfolio_data_$(date +%Y%m%d_%H%M%S).sql"
TABLES='portfolio_trade portfolio_position portfolio_closed portfolio_daily_position portfolio_daily_summary portfolio_config'

echo "导出本地持仓管理数据表: $TABLES"
mysqldump \
  --host="$LOCAL_DB_HOST" \
  --port="$LOCAL_DB_PORT" \
  --user="$LOCAL_DB_USER" \
  --password="$LOCAL_DB_PASS" \
  --no-create-info \
  --single-transaction \
  --set-gtid-purged=OFF \
  "$LOCAL_DB_NAME" $TABLES > "$DUMP_FILE"

echo "导出完成: $DUMP_FILE"
