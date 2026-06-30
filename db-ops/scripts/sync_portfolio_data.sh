#!/usr/bin/env bash
set -euo pipefail

# 一键同步本地持仓管理数据到远程服务器
# 用法：
#   PROD_SERVER_IP=xxx SSH_KEY_PATH=/path/to/key REMOTE_DB_PASS=xxx \
#   LOCAL_DB_PASS=xxx ./sync_portfolio_data.sh

LOCAL_DB_HOST=${LOCAL_DB_HOST:-127.0.0.1}
LOCAL_DB_PORT=${LOCAL_DB_PORT:-3306}
LOCAL_DB_USER=${LOCAL_DB_USER:-root}
LOCAL_DB_PASS=${LOCAL_DB_PASS:-}
LOCAL_DB_NAME=${LOCAL_DB_NAME:-seele}

REMOTE_HOST=${PROD_SERVER_IP:-}
REMOTE_USER=${REMOTE_USER:-root}
REMOTE_SSH_KEY=${SSH_KEY_PATH:-}
REMOTE_DB_PASS=${REMOTE_DB_PASS:-}
REMOTE_DB_NAME=${REMOTE_DB_NAME:-seele}
REMOTE_IMPORT_DIR=${REMOTE_IMPORT_DIR:-/tmp}

if [[ -z "$REMOTE_HOST" || -z "$REMOTE_SSH_KEY" || -z "$REMOTE_DB_PASS" || -z "$LOCAL_DB_PASS" ]]; then
  echo '错误：缺少必要参数'
  echo '需要设置：PROD_SERVER_IP, SSH_KEY_PATH, REMOTE_DB_PASS, LOCAL_DB_PASS'
  echo '可选设置：LOCAL_DB_HOST, LOCAL_DB_PORT, LOCAL_DB_USER, LOCAL_DB_NAME, REMOTE_USER, REMOTE_DB_NAME'
  exit 1
fi

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)

echo ''
echo '警告：此操作将覆盖远程生产数据库的以下表：'
echo '  portfolio_trade, portfolio_position, portfolio_closed,'
echo '  portfolio_daily_position, portfolio_daily_summary, portfolio_config'
echo "目标服务器: $REMOTE_HOST"
echo ''
read -p '已备份远程数据库并确认继续吗？(yes/no): ' confirm
if [[ "$confirm" != 'yes' ]]; then
  echo '已取消'
  exit 0
fi

echo ''
echo '=== 1. 导出本地持仓数据 ==='
LOCAL_DB_HOST="$LOCAL_DB_HOST" \
LOCAL_DB_PORT="$LOCAL_DB_PORT" \
LOCAL_DB_USER="$LOCAL_DB_USER" \
LOCAL_DB_PASS="$LOCAL_DB_PASS" \
LOCAL_DB_NAME="$LOCAL_DB_NAME" \
  "$SCRIPT_DIR/export_portfolio_local.sh"

DUMP_FILE=$(ls -t "$SCRIPT_DIR"/portfolio_data_*.sql | head -1)
DUMP_NAME=$(basename "$DUMP_FILE")
REMOTE_DUMP_PATH="$REMOTE_IMPORT_DIR/$DUMP_NAME"

echo ''
echo '=== 2. 上传 SQL 文件到远程 ==='
scp -i "$REMOTE_SSH_KEY" "$DUMP_FILE" "$REMOTE_USER@$REMOTE_HOST:$REMOTE_DUMP_PATH"

echo ''
echo '=== 3. 上传导入脚本到远程 ==='
scp -i "$REMOTE_SSH_KEY" "$SCRIPT_DIR/import_portfolio_remote.sh" "$REMOTE_USER@$REMOTE_IMPORT_DIR/"

echo ''
echo '=== 4. 远程执行导入 ==='
ssh -i "$REMOTE_SSH_KEY" "$REMOTE_USER@$REMOTE_HOST" \
  "REMOTE_DB_HOST=127.0.0.1 REMOTE_DB_PASS='$REMOTE_DB_PASS' REMOTE_DB_NAME='$REMOTE_DB_NAME' bash $REMOTE_IMPORT_DIR/import_portfolio_remote.sh $REMOTE_DUMP_PATH"

echo ''
echo '=== 同步完成 ==='
echo "导出文件保留在本地: $DUMP_FILE"
