-- 2026-08-10: 提示词版本管理
-- 适用版本: feature/mainwave-scorer-v3.0
-- 变更原因: 提示词分段支持版本字段与历史快照，前端可快速返回历史版本
-- 说明: 所有变更幂等；回填 v1 快照只在版本表为空时执行，不覆盖已有记录

-- 1. backtest_prompt_segment 增加 version 字段（默认 1）
SET @exist := (SELECT COUNT(*) FROM information_schema.columns
    WHERE table_schema = DATABASE() AND table_name = 'backtest_prompt_segment' AND column_name = 'version');
SET @sql := IF(@exist = 0,
    'ALTER TABLE backtest_prompt_segment ADD COLUMN version INT NOT NULL DEFAULT 1 COMMENT ''当前提示词版本号'' AFTER id',
    'SELECT "version column already exists" AS msg');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 2. 版本快照表
CREATE TABLE IF NOT EXISTS backtest_prompt_version (
    id INT AUTO_INCREMENT PRIMARY KEY,
    version INT NOT NULL COMMENT '版本号（单调递增）',
    note VARCHAR(255) DEFAULT NULL COMMENT '版本备注',
    segments_json TEXT NOT NULL COMMENT '该版本全部分段快照(JSON)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    UNIQUE KEY uk_prompt_version_no (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='回测提示词版本快照表';

-- 3. 回填 v1 快照（仅当版本表为空时）
SET SESSION group_concat_max_len = 100000;

INSERT INTO backtest_prompt_version (version, note, segments_json)
SELECT 1, '初始版本', (
    SELECT CONCAT('[', GROUP_CONCAT(
        CONCAT(
            '{"segment_key":"', segment_key,
            '","title":"', REPLACE(REPLACE(title, '\\', '\\\\'), '"', '\\"'),
            '","content":"', REPLACE(REPLACE(content, '\\', '\\\\'), '"', '\\"'),
            '","editable":', editable,
            ',"sort_order":', sort_order,
            ',"is_active":', is_active,
            '}'
        ) ORDER BY sort_order ASC, id ASC SEPARATOR ','),
        ']'
    ) FROM backtest_prompt_segment
)
WHERE NOT EXISTS (SELECT 1 FROM backtest_prompt_version WHERE version = 1);
