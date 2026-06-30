-- schema_migrations 迁移记录表
-- 用于 db-ops/run_migrations.py 跟踪已执行的迁移脚本

CREATE TABLE IF NOT EXISTS schema_migrations (
    id INT AUTO_INCREMENT PRIMARY KEY,
    version VARCHAR(32) NOT NULL COMMENT '迁移目标版本，如 3.0.0',
    script_name VARCHAR(255) NOT NULL COMMENT '脚本文件名',
    checksum VARCHAR(64) NOT NULL COMMENT '脚本内容 SHA256',
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    execution_time_ms INT DEFAULT 0 COMMENT '执行耗时（毫秒）',
    success TINYINT(1) DEFAULT 1 COMMENT '是否成功',
    UNIQUE KEY uk_version_script (version, script_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_unicode_ci
  COMMENT='数据库迁移执行记录表';
