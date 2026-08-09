# 持仓管理数据同步脚本

用于将本地环境的持仓管理数据导出，并覆盖远程阿里云服务器对应表数据。

## 涉及表

- `portfolio_trade`
- `portfolio_position`
- `portfolio_closed`
- `portfolio_daily_position`
- `portfolio_daily_summary`
- `portfolio_config`

## 前置要求

1. 本地和远程 MySQL 均已安装 `mysqldump` / `mysql` 客户端
2. 本地和远程表结构完全一致
3. 已备份远程生产数据库
4. 已获取远程服务器 SSH 私钥和数据库密码

## 操作步骤

### 方式一：一键同步（推荐）

在 git bash 中执行：

```bash
cd db-ops/scripts
PROD_SERVER_IP='远程IP' \
SSH_KEY_PATH='/path/to/key' \
REMOTE_DB_PASS='远程密码' \
LOCAL_DB_PASS='本地密码' \
  ./sync_portfolio_data.sh
```

脚本会自动完成：导出本地数据 → 上传 SQL 和导入脚本 → 远程执行覆盖导入。

### 方式二：分步执行

#### 1. 本地导出

```bash
cd db-ops/scripts
LOCAL_DB_PASS='本地密码' ./export_portfolio_local.sh
```

导出文件形如：`portfolio_data_20260630_143052.sql`

#### 2. 上传到远程服务器

```bash
scp -i "$SSH_KEY_PATH" portfolio_data_20260630_143052.sql root@$PROD_SERVER_IP:/tmp/
```

#### 3. 远程导入覆盖

SSH 登录远程服务器后执行：

```bash
REMOTE_DB_PASS='远程密码' ./import_portfolio_remote.sh /tmp/portfolio_data_xxx.sql
```

导入脚本会先 `TRUNCATE` 清空上述 6 张表，再写入本地数据。

## 注意事项

- 脚本中不包含任何真实密码或服务器地址，请通过环境变量传入
- 远程服务器 IP、SSH 私钥路径、数据库密码禁止写入仓库
- 导入前务必确认远程数据库已完成备份
