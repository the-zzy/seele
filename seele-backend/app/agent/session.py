"""
会话管理（数据库持久化）

会话与消息落库到 agent_session / agent_message，
后端重启、前端刷新后均可按 session_id 恢复历史。
"""

import json
from typing import List

from sqlalchemy.orm import Session

from app import models


class SessionManager:
    """基于数据库的会话管理器"""

    def __init__(self, max_messages: int = 50):
        self._max_messages = max_messages

    def get(self, session_id: str, db: Session) -> List[dict]:
        """获取会话历史消息（按时间正序，仅返回最近 max_messages 条）"""
        rows = (
            db.query(models.AgentMessage)
            .filter(models.AgentMessage.session_id == session_id)
            .order_by(models.AgentMessage.id.asc())
            .all()
        )
        messages = []
        for row in rows:
            if not row.content:
                continue
            try:
                messages.append(json.loads(row.content))
            except (ValueError, TypeError):
                continue
        return messages[-self._max_messages:]

    def append(self, session_id: str, messages: List[dict], db: Session):
        """追加消息到会话并落库，超量时裁剪最早的记录"""
        if not messages:
            return

        # 会话行不存在时创建
        session_row = (
            db.query(models.AgentSession)
            .filter(models.AgentSession.session_id == session_id)
            .first()
        )
        if not session_row:
            db.add(models.AgentSession(session_id=session_id))
            db.flush()

        for msg in messages:
            db.add(models.AgentMessage(
                session_id=session_id,
                role=msg.get('role', 'assistant'),
                content=json.dumps(msg, ensure_ascii=False, default=str),
            ))
        db.commit()

        # 裁剪：每条会话最多保留 100 条消息，避免无限增长
        total = (
            db.query(models.AgentMessage.id)
            .filter(models.AgentMessage.session_id == session_id)
            .count()
        )
        if total > self._max_messages * 2:
            keep_ids = (
                db.query(models.AgentMessage.id)
                .filter(models.AgentMessage.session_id == session_id)
                .order_by(models.AgentMessage.id.desc())
                .limit(self._max_messages * 2)
                .all()
            )
            keep_set = {row[0] for row in keep_ids}
            db.query(models.AgentMessage).filter(
                models.AgentMessage.session_id == session_id,
                ~models.AgentMessage.id.in_(keep_set),
            ).delete(synchronize_session=False)
            db.commit()

    def clear(self, session_id: str, db: Session):
        """清除会话及全部消息"""
        db.query(models.AgentMessage).filter(
            models.AgentMessage.session_id == session_id
        ).delete(synchronize_session=False)
        db.query(models.AgentSession).filter(
            models.AgentSession.session_id == session_id
        ).delete(synchronize_session=False)
        db.commit()


session_manager = SessionManager()
