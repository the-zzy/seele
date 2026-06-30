# Seele 版本发布 Checklist

> 每次发布新版本前按顺序执行，避免遗漏。

## 1. 发布前准备

- [ ] 确认当前在功能分支，如 `feature/mainwave-scorer-vX.Y`
- [ ] 更新项目根目录 [VERSION](../VERSION) 文件，格式 `X.Y.Z`
- [ ] 执行版本同步：`node seele-frontend/scripts/sync-version.js`
- [ ] 确认 [package.json](../package.json) 和 [seele-frontend/package.json](../seele-frontend/package.json) 版本一致
- [ ] 更新 [db-ops/CHANGELOG.md](../db-ops/CHANGELOG.md)

## 2. 数据库迁移

- [ ] 在 `db-ops/migrations/vX.Y/` 下创建新版本目录（如 `v3.1/`）
- [ ] 在新版本目录下创建 `manifest.json`，声明 `version`、`baseline`、`scripts`
- [ ] 将本次数据库变更 SQL 放入新版本目录
- [ ] 本地执行 dry-run：`cd db-ops && DB_URL=... python run_migrations.py --dry-run`
- [ ] 本地执行迁移：`cd db-ops && DB_URL=... python run_migrations.py`
- [ ] 确认 `schema_migrations` 表已记录本次迁移

## 3. 本地验证

- [ ] 启动后端：`cd seele-backend && python start.py`
- [ ] 访问 `http://127.0.0.1:9000/version` 确认版本号正确
- [ ] 启动前端：`cd seele-frontend && npm run serve`
- [ ] 确认前端页面版本号显示正确
- [ ] 验证核心功能（portfolio、mainwave、agent 等）

## 4. 部署前

- [ ] 生成前端构建：`cd seele-frontend && npm run build`
- [ ] 备份生产数据库
- [ ] 确认生产环境 `.env` 已配置新版本所需的环境变量
- [ ] 检查 [deploy/nginx-seele.conf](../deploy/nginx-seele.conf) 和 [deploy/seele-backend.service](../deploy/seele-backend.service) 是否需要更新

## 5. 生产部署

- [ ] 停止后端服务
- [ ] 上传代码到服务器
- [ ] 在生产环境执行迁移：`cd /www/seele/db-ops && DB_URL=... python run_migrations.py`
- [ ] 安装/升级依赖：`cd /www/seele/seele-backend && pip install -r requirements.txt`
- [ ] 启动后端服务
- [ ] 检查 `/health` 和 `/version`
- [ ] 重载 Nginx（如配置有变更）

## 6. 发布后

- [ ] 清理服务器临时文件
- [ ] 在 Git 打 tag：`git tag vX.Y.Z`
- [ ] 合并功能分支到 `main`
- [ ] 推送 tag 和分支
- [ ] 更新线上文档

## 快速命令参考

```bash
# 版本同步
node seele-frontend/scripts/sync-version.js

# 本地 dry-run
cd db-ops
DB_URL="mysql+pymysql://root:${DB_PASS}@localhost:3306/seele" python run_migrations.py --dry-run

# 本地执行迁移
DB_URL="mysql+pymysql://root:${DB_PASS}@localhost:3306/seele" python run_migrations.py

# 查看已执行迁移
mysql -u root -p seele -e "SELECT version, script_name, applied_at, success FROM schema_migrations ORDER BY version, applied_at;"
```
