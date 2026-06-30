# 远程数据库迁移操作手册

> 本文档用于指导 Seele 项目远程生产环境的数据库迁移操作。
>
> 适用服务器：`$PROD_SERVER_IP`（具体 IP 从环境变量或安全配置源注入，禁止写入仓库）

## 一、迁移前准备

### 1.1 备份数据库

**任何迁移操作前必须先备份。**

```bash
ssh -i "$SSH_KEY_PATH" root@$PROD_SERVER_IP
mysqldump -u root -p seele > /tmp/seele_backup_$(date +%Y%m%d_%H%M%S).sql
```

### 1.2 停止后端服务

防止迁移过程中有写入导致锁表或数据不一致：

```bash
systemctl stop seele-backend
# 确认 9000 端口无监听
ss -tlnp | grep 9000
```

### 1.3 确认当前数据库状态

```bash
cd /www/seele/seele-backend
DB_PASS="${DB_PASS:?请设置 DB_PASS 环境变量}"
mysql -u root -p"$DB_PASS" seele -e "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name IN ('portfolio_trade', 'portfolio_config', 'sync_job_log', 'board_constituent') AND column_name IN ('name', 'commission', 'stamp_tax', 'transfer_fee', 'fee', 'commission_rate', 'stamp_tax_rate', 'transfer_rate', 'extra_info') ORDER BY table_name, ordinal_position;"
mysql -u root -p"$DB_PASS" seele -e "SHOW TABLES LIKE 'backtest%';"
```

## 二、迁移脚本规范

### 2.1 脚本存放位置

所有迁移脚本统一放在：

```
db-ops/migrations/YYYY-MM-DD-<brief-description>.sql
```

### 2.2 脚本内容要求

- 每个脚本顶部必须包含：适用版本、变更原因、执行顺序说明
- 必须幂等（可重复执行不报错）
- 必须避免破坏已有数据

### 2.3 远程 MySQL 特殊限制

远程 MySQL 版本显示为 `8.0.45 Source distribution`，但实际**不支持**以下语法：

```sql
-- 不支持
ALTER TABLE xxx DROP COLUMN IF EXISTS column_name;
ALTER TABLE xxx ADD COLUMN IF NOT EXISTS column_name ...;
```

**正确写法**：使用 `information_schema.columns` 做条件判断。

```sql
SET @exist := (SELECT COUNT(*) FROM information_schema.columns
    WHERE table_schema = DATABASE()
    AND table_name = 'portfolio_trade'
    AND column_name = 'fee');
SET @sql := IF(@exist = 1,
    'ALTER TABLE portfolio_trade DROP COLUMN fee',
    'SELECT "fee column already dropped" AS msg');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
```

### 2.4 保留字处理

`current_date` 是 MySQL 保留字，用作列名时必须加反引号：

```sql
CREATE TABLE backtest_run (
    id INT AUTO_INCREMENT PRIMARY KEY,
    `current_date` DATE NOT NULL COMMENT '当前已处理日期',
    ...
);
```

## 三、迁移执行流程（推荐）

项目已提供轻量级迁移 runner：`db-ops/run_migrations.py`。它会自动发现 `db-ops/migrations/v*/manifest.json`，按语义版本排序执行，并通过 `schema_migrations` 表记录已执行的脚本，避免重复执行。

### 3.1 本地/开发环境

```bash
cd db-ops
DB_URL="mysql+pymysql://root:${DB_PASS}@localhost:3306/seele" python run_migrations.py --dry-run
DB_URL="mysql+pymysql://root:${DB_PASS}@localhost:3306/seele" python run_migrations.py
```

### 3.2 生产环境

```bash
# 1. 备份
mysqldump -u root -p"${DB_PASS}" seele > /tmp/seele_backup_$(date +%Y%m%d_%H%M%S).sql

# 2. 停止后端
systemctl stop seele-backend

# 3. 执行迁移（runner 会自动跳过已执行脚本）
cd /www/seele/db-ops
DB_URL="mysql+pymysql://root:${DB_PASS}@localhost:3306/seele" python run_migrations.py --dry-run
DB_URL="mysql+pymysql://root:${DB_PASS}@localhost:3306/seele" python run_migrations.py

# 4. 启动后端
systemctl start seele-backend
```

### 3.3 查看已执行迁移

```sql
SELECT version, script_name, checksum, applied_at, success
FROM schema_migrations
ORDER BY version, applied_at;
```

### 3.4 手动执行兜底脚本

如果 runner 不可用，也可以直接执行版本汇总脚本：

```bash
# v3.0 迁移（自包含，不依赖 CWD）
mysql -u root -p seele < /www/seele/db-ops/migrations/v3.0/v3.0-deploy.sql
```

## 四、迁移脚本规范

### 4.1 目录结构

新版本迁移脚本统一放在版本目录下：

```
db-ops/migrations/
├── schema_migrations.sql
├── v3.0/
│   ├── manifest.json
│   ├── v3.0-deploy.sql
│   └── 2026-06-30-*.sql
└── v3.1/  # 未来版本
    ├── manifest.json
    └── ...
```

### 4.2 manifest.json

每个版本目录必须包含 `manifest.json`：

```json
{
  "version": "3.0.0",
  "baseline": "2.4.0",
  "description": "迁移说明",
  "scripts": [
    "2026-06-30-add-stock-basic-industry-detail.sql",
    "2026-06-30-backfill-portfolio-trade-fees.sql"
  ]
}
```

### 4.3 脚本内容要求

- 每个脚本顶部必须包含：适用版本、变更原因、执行顺序说明
- 必须幂等（可重复执行不报错）
- 必须避免破坏已有数据

### 4.4 远程 MySQL 特殊限制

远程 MySQL 版本显示为 `8.0.45 Source distribution`，但实际**不支持**以下语法：

```sql
-- 不支持
ALTER TABLE xxx DROP COLUMN IF EXISTS column_name;
ALTER TABLE xxx ADD COLUMN IF NOT EXISTS column_name ...;
```

**正确写法**：使用 `information_schema.columns` 做条件判断。

```sql
SET @exist := (SELECT COUNT(*) FROM information_schema.columns
    WHERE table_schema = DATABASE()
    AND table_name = 'portfolio_trade'
    AND column_name = 'fee');
SET @sql := IF(@exist = 1,
    'ALTER TABLE portfolio_trade DROP COLUMN fee',
    'SELECT "fee column already dropped" AS msg');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
```

### 4.5 保留字处理

`current_date` 是 MySQL 保留字，用作列名时必须加反引号。