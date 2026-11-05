# 数据库操作记录

用于记录 seele 项目的数据库表结构、变更历史及操作脚本。

**项目内查询/执行 SQL 统一使用 [`dbsh`](dbsh.md) 命令行工具**（连接配置已固化，
日常直接运行 `python db-ops/dbsh.py` 即可连接远程库）。

## 目录说明

| 文件/目录 | 说明 |
|-----------|------|
| `schema.md` | 当前数据库完整表结构快照 |
| `migrations/` | 数据库变更脚本（按时间命名） |
| `dbsh.py` / `dbsh.cmd` | **标准 SQL 查询工具**（连接 MySQL 执行 SQL，详见 [`dbsh.md`](dbsh.md)） |
| `dbsh.conf` | dbsh 连接配置（gitignore，默认直连远程库，含完整连接信息） |
| `run_migrations.py` | 迁移脚本执行器 |

## 使用方式

- 查看表结构：阅读 `schema.md`
- 执行变更：在 `migrations/` 下新增脚本，记录变更原因，然后执行
- 创建新表：在 `migrations/` 下编写 SQL/脚本，执行后更新 `schema.md`
- **执行任意 SQL（本地/远程）**：使用 [`dbsh`](dbsh.md) 命令行工具
- **远程生产环境迁移**：参考 [`MIGRATION.md`](MIGRATION.md)

## 相关文档

| 文件 | 说明 |
|------|------|
| `schema.md` | 当前数据库完整表结构快照 |
| `CHANGELOG.md` | 数据库变更历史记录 |
| `MIGRATION.md` | 远程生产环境迁移操作手册 |
