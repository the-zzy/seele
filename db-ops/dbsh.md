# dbsh - 数据库命令行工具

连接 MySQL 并执行 SQL 的命令行工具，用于方便地连接本地/远程数据库执行查询与变更。
单文件实现（`dbsh.py`），仅依赖 `pymysql`（seele-backend venv 已安装）。

## 使用方式

```bash
# 交互式 REPL（推荐日常使用）
python db-ops/dbsh.py

# 直接执行单条（可含多条）SQL，执行后退出
python db-ops/dbsh.py -e "SELECT * FROM stock_basic LIMIT 5"

# 执行 SQL 文件（按顶层分号切分，逐条执行）
python db-ops/dbsh.py db-ops/migrations/2026-04-26-00-init-schema.sql

# 只看文件会执行什么，不连数据库
python db-ops/dbsh.py some_migration.sql --dry-run

# 输出为 CSV / JSON（适合管道处理）
python db-ops/dbsh.py -e "SELECT code, name FROM stock_basic LIMIT 3" --csv
python db-ops/dbsh.py -e "SELECT * FROM stock_basic LIMIT 3" --json
```

Windows 下也可用快捷入口（等价于上面命令，自动使用 seele-backend venv）：

```bash
db-ops/dbsh.cmd -e "SELECT VERSION()"
```

## 连接配置

优先级从高到低：

1. **命令行参数**：`--host --port --user --password --database`，或 `--db-url`
2. **环境变量**：`DB_HOST DB_PORT DB_USER DB_PASSWORD DB_NAME`，或 `DATABASE_URL`
3. **配置文件**：`db-ops/dbsh.conf`（项目级，已 gitignore）或 `~/.dbsh.conf`
   （用户级），键名同环境变量；可用 `--config <路径>` 指定其他文件

本地库已废弃：**默认连接远程库**，完整连接配置（含密码）固化在 `db-ops/dbsh.conf`，
不再读取 `seele-backend/.env`。密码缺失时交互式提示输入（不会回显，也不落盘）。

如数据库公网端口不开放，在本地忽略的 `db-ops/dbsh.conf` 增加 `DB_SSH_TARGET=用户@服务器`。此时 `dbsh` 会自动建立仅绑定 `127.0.0.1` 的临时 SSH 隧道，经服务器本机的数据库端口连接，并在退出时关闭隧道；无需开放公网 3306，也无需手动启动 SSH。用 `--direct` 临时跳过隧道；用 `--ssh-target`、`--ssh-db-host` 临时覆盖 SSH 目标及服务器所见的数据库地址。SSH 认证使用本机已有密钥配置，不在项目中保存私钥。

```bash
# 默认即连远程库，直接运行：
python db-ops/dbsh.py                    # 交互式 REPL
python db-ops/dbsh.py -e "SELECT 1"      # 单条执行

# 用命令行参数临时覆盖（如连其他环境）
python db-ops/dbsh.py --host 127.0.0.1 --port 13306

# 或完整连接串（最高优先级）
DATABASE_URL="mysql+pymysql://root:pass@1.2.3.4:3306/seele" python db-ops/dbsh.py
```

> **敏感信息规范**：真实服务器 IP、数据库密码禁止写入仓库或文档。
> `db-ops/dbsh.conf` 已加入 `.gitignore`（git check-ignore 可验证），
> 仅保存在本地，不会入库。

## REPL 命令

| 命令 | 说明 |
|------|------|
| `\h` / `\help` | 显示帮助 |
| `\q` / `\quit` / `exit` | 退出 |
| `\dt` / `\tables` | 列出当前库的表 |
| `\d <表名>` | 查看表结构 (DESCRIBE) |
| `\db` / `\databases` | 列出所有数据库 |
| `\c <库名>` | 切换到指定数据库 |
| `\commit` | 提交当前事务 |
| `\rollback` / `\rb` | 回滚当前事务 |
| `\status` | 查看连接与服务器信息 |

SQL 语句以 `;` 结尾执行，支持多行输入。

## 安全保护

- **默认 autocommit=OFF**：REPL 中执行写语句后需 `\commit` 才会真正落库；
  `-e` 与文件模式在语句执行成功后自动提交（可配合 `--dry-run` 预览）。
- **非只读语句确认**：`INSERT/UPDATE/DELETE/ALTER/DROP/TRUNCATE/...` 执行前会
  要求输入 `y` 确认，可用 `-y` / `--yes` 跳过（脚本场景）。
- **`--dry-run`**：只打印将要执行的语句及其分类（READ/WRITE），不建立连接。
- **`--max-rows`**：单次查询最多返回 N 行（默认 1000），超出截断并提示。

## 已知限制

- 按顶层分号切分语句，**不支持存储过程/触发器定义中的 `DELIMITER` 语法**；
  项目 migrations 目录的脚本均不含该语法，如有此类脚本请改用 mysql 客户端。
- 直连远程 3306 要求数据库对当前网络可达；若生产库仅监听内网，配置 `DB_SSH_TARGET` 即可使用自动隧道。若 SSH 服务器与数据库不在同一台机器，用 `DB_SSH_DB_HOST` 指向数据库私网地址。
