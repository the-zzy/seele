#!/bin/bash
# Seele 正式环境部署脚本（在服务器上执行）
# 用法: bash remote-deploy.sh /tmp/seele-release-<version>-<ts>.tar.gz
#
# 流程: 备份代码 → 解压替换（保留 .env/.venv/uploads）→ 迁移(dry-run后执行)
#       → 依赖 → Nginx 合入流式接口(保留 Certbot SSL) → 重启 → 验证
set -euo pipefail

PKG="${1:-}"
if [ -z "$PKG" ] || [ ! -f "$PKG" ]; then
    echo "用法: bash remote-deploy.sh <发布包.tar.gz>"
    exit 1
fi
if [ "$(id -u)" -ne 0 ]; then
    echo "请以 root 运行"
    exit 1
fi

DEST=/www/seele
BACKUP_DIR="$DEST/backups"
TS=$(date +%Y%m%d_%H%M%S)

echo "===== [1/7] 备份旧代码 ====="
mkdir -p "$BACKUP_DIR"
cd "$DEST"
tar czf "$BACKUP_DIR/seele-code-backup-$TS.tar.gz" \
    --exclude='.venv' --exclude='uploads' --exclude='__pycache__' \
    VERSION seele-backend frontend-dist db-ops deploy 2>/dev/null || true
echo "代码备份: $BACKUP_DIR/seele-code-backup-$TS.tar.gz"

echo "===== [2/7] 清空前端目录并解压发布包 ====="
rm -rf "$DEST/frontend-dist"
mkdir -p "$DEST/frontend-dist"
rm -rf "$DEST/db-ops"
tar xzf "$PKG" -C "$DEST"
echo "解压完成"

echo "===== [3/7] 确认 .env 与虚拟环境保留 ====="
test -f "$DEST/seele-backend/.env" || { echo "ERROR: .env 丢失"; exit 1; }
test -x "$DEST/seele-backend/.venv/bin/python" || { echo "ERROR: .venv 丢失"; exit 1; }
grep -q '^DEPLOY_ENV=prod' "$DEST/seele-backend/.env" && echo "OK: DEPLOY_ENV=prod" || echo "WARN: DEPLOY_ENV 不是 prod"
echo "OK: .env 与 .venv 均保留"

echo "===== [4/7] 数据库迁移（dry-run 后正式执行）====="
cd "$DEST/db-ops"
"$DEST/seele-backend/.venv/bin/python" run_migrations.py --dry-run
"$DEST/seele-backend/.venv/bin/python" run_migrations.py

echo "===== [5/7] 安装/校验后端依赖 ====="
cd "$DEST/seele-backend"
.venv/bin/python -c "import multipart" 2>/dev/null || .venv/bin/pip install python-multipart -q
.venv/bin/pip install -r requirements.txt -q
echo "依赖 OK"

echo "===== [6/7] Nginx 合并流式接口配置 ====="
test -f "$DEST/deploy/private-path.txt" || { echo "ERROR: 缺少私有网址配置"; exit 1; }
cd "$DEST/seele-backend"
.venv/bin/python - <<'PYEOF'
import os
import subprocess
from app.config import get_settings

password = get_settings().admin_password
if not password:
    raise SystemExit('ERROR: ADMIN_PASSWORD 未配置')
hashed = subprocess.run(
    ['openssl', 'passwd', '-apr1', '-stdin'],
    input=password + '\n', text=True, capture_output=True, check=True,
).stdout.strip()
path = '/www/seele/.studio-htpasswd'
with open(path, 'w', encoding='utf-8') as f:
    f.write('admin:' + hashed + '\n')
os.chmod(path, 0o644)
PYEOF
cat > "$DEST/deploy/nginx-stream-location.conf" <<'NGINX'
    location /api/agent/chat/stream {
        proxy_pass http://127.0.0.1:9000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_connect_timeout 60s;
        proxy_send_timeout 300s;
        proxy_read_timeout 300s;
        proxy_buffering off;
        proxy_cache off;
        proxy_set_header X-Accel-Buffering no;
    }
NGINX
python3 - <<'PYEOF'
import shutil
import re
path = "/etc/nginx/conf.d/seele.conf"
block = open("/www/seele/deploy/nginx-stream-location.conf", encoding="utf-8").read().strip() + "\n"
content = open(path, encoding="utf-8").read()
private_path = open('/www/seele/deploy/private-path.txt', encoding='utf-8').read().strip()
if not re.fullmatch(r'/s/[a-f0-9]{32}/', private_path):
    raise SystemExit('ERROR: 私有网址格式无效')
private_block = f'''location ^~ {private_path} {{
        auth_basic "Private";
        auth_basic_user_file /www/seele/.studio-htpasswd;
        try_files $uri $uri/ {private_path}index.html;
        add_header Cache-Control "private, no-store";
    }}'''
original = content
content, removed = re.subn(
    r'(?m)^[ \t]*location \^~ /s/[a-f0-9]{32}/ \{[^}]*\}\n?', '', content)
content, count = re.subn(r'(?m)^(\s*)location / \{',
    lambda match: match.group(1) + private_block + '\n' + match.group(1) + 'location / {', content)
if count == 0:
    raise SystemExit('ERROR: Nginx 配置中没有 location /，请手动检查')
print(f'已更新私有页面鉴权配置到 {count} 个 server block（清理旧块 {removed} 个）')
if "/api/agent/chat/stream" in content:
    print("OK: stream location 已存在，跳过")
else:
    marker = "location /api {"
    if marker in content:
        content = content.replace(marker, block + "\n" + marker, 1)
    else:
        content = content.rstrip() + "\n\n" + block
    print("已插入 stream location")
if content != original:
    shutil.copy2(path, path + '.bak.pre-private')
    open(path, "w", encoding="utf-8").write(content)
PYEOF
nginx -t && systemctl reload nginx
echo "Nginx OK"

echo "===== [7/7] 重启后端服务 ====="
systemctl restart seele-backend
sleep 6

echo "===== 验证 ====="
echo "--- 启动日志 ---"
journalctl -u seele-backend -n 50 --no-pager | grep -E "Application startup complete|ERROR|Traceback" || true
echo "--- 端口 ---"
ss -tlnp | grep 9000 || netstat -tlnp | grep 9000 || true
echo "--- /api/version ---"
curl -s http://127.0.0.1:9000/api/version || true
echo ""
echo "--- /health ---"
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://127.0.0.1:9000/health || true
echo "===== 部署脚本完成 ====="
