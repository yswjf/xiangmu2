"""检查点：每步持久化状态机与黑板快照，支持失败重试与断点续跑。"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class Checkpoint:
    """一个检查点。"""

    id: str
    run_id: str
    step_no: int
    state: str
    blackboard: dict
    created_at: datetime | None = None


class CheckpointStore:
    """检查点存储（SQLite）。"""

    def __init__(self, session_factory=None) -> None:
        """构造存储。

        :param session_factory: 会话工厂，缺省使用全局 ``SessionLocal``
        """
        if session_factory is None:
            from app.core.db import session_factory as default_factory

            session_factory = default_factory
        self._session_factory = session_factory

    def save(self, run_id: str, step_no: int, state: str, blackboard: dict) -> str:
        """保存一个检查点。

        :param run_id: 运行 ID
        :param step_no: 步序号
        :param state: 状态机当前状态
        :param blackboard: 黑板快照
        :return: 检查点 ID
        """
        from app.models import Checkpoint as CheckpointModel

        checkpoint_id = uuid.uuid4().hex
        with self._session_factory() as session:
            session.add(
                CheckpointModel(
                    id=checkpoint_id,
                    run_id=run_id,
                    step_no=step_no,
                    state=state,
                    blackboard=blackboard,
                )
            )
            session.commit()
        logger.debug("检查点已保存 run=%s step=%s state=%s", run_id, step_no, state)
        return checkpoint_id

    def latest(self, run_id: str) -> Checkpoint | None:
        """取最新一个检查点。

        :param run_id: 运行 ID
        :return: 检查点，不存在时返回 None
        """
        from app.models import Checkpoint as CheckpointModel

        with self._session_factory() as session:
            row = session.scalars(
                select(CheckpointModel)
                .where(CheckpointModel.run_id == run_id)
                .order_by(CheckpointModel.step_no.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        return Checkpoint(
            id=row.id,
            run_id=row.run_id,
            step_no=row.step_no,
            state=row.state,
            blackboard=dict(row.blackboard or {}),
            created_at=row.created_at,
        )

    def history(self, run_id: str) -> list[Checkpoint]:
        """列出全部检查点。

        :param run_id: 运行 ID
        :return: 检查点列表（按步序号升序）
        """
        from app.models import Checkpoint as CheckpointModel

        with self._session_factory() as session:
            rows = session.scalars(
                select(CheckpointModel)
                .where(CheckpointModel.run_id == run_id)
                .order_by(CheckpointModel.step_no.asc())
            ).all()
        return [
            Checkpoint(
                id=row.id,
                run_id=row.run_id,
                step_no=row.step_no,
                state=row.state,
                blackboard=dict(row.blackboard or {}),
                created_at=row.created_at,
            )
            for row in rows
        ]


__all__ = ["Checkpoint", "CheckpointStore"]
