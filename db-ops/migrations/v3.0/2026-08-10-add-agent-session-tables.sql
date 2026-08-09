-- 2026-08-10: AI 助手会话持久化
-- 适用版本: feature/mainwave-scorer-v3.0
-- 变更原因: 会话历史落库，后端重启/前端刷新后可恢复对话记录
-- 说明: 幂等；配合启动时 Base.metadata.create_all 使用

CREATE TABLE IF NOT EXISTS agent_session (
    id INT AUTO_INCREMENT PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL COMMENT '会话UUID',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    UNIQUE KEY uk_agent_session_id (session_id),
    KEY idx_agent_session_updated_at (updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='AI助手会话表';

CREATE TABLE IF NOT EXISTS agent_message (
    id INT AUTO_INCREMENT PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL COMMENT '会话UUID',
    role VARCHAR(20) NOT NULL COMMENT '角色: user/assistant/tool',
    content TEXT NULL COMMENT '消息内容(JSON)',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    KEY idx_agent_message_session_id (session_id),
    KEY idx_agent_message_session_id_id (session_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='AI助手消息表';
