"""Tracer：结构化记录每一步执行轨迹，写库并推送到 SSE 事件缓冲。

评测与前端消费同一张 ``trace_steps`` 表，不做二次埋点。
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class TraceRecord:
    """一条轨迹记录。"""

    step_no: int
    agent: str
    action: str
    state: str = ""
    input_summary: str = ""
    output_summary: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    guardrail: dict = field(default_factory=dict)
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_mock: bool = False
    created_at: str = ""


class Tracer:
    """执行轨迹记录器。"""

    def __init__(self, run_id: str, sink: Callable[[dict], None] | None = None,
                 session_factory=None) -> None:
        """构造追踪器。

        :param run_id: 运行 ID
        :param sink: 事件回调（通常把事件写入 SSE 事件缓冲）
        :param session_factory: 会话工厂
        """
        self.run_id = run_id
        self.sink = sink
        if session_factory is None:
            from app.core.db import session_factory as default_factory

            session_factory = default_factory
        self._session_factory = session_factory
        self._step_no = 0
        self._records: list[TraceRecord] = []

    @property
    def step_no(self) -> int:
        """当前步序号。

        :return: 步序号
        """
        return self._step_no

    def records(self) -> list[TraceRecord]:
        """返回内存中的轨迹。

        :return: 轨迹记录列表
        """
        return list(self._records)

    def step(
        self,
        agent: str,
        action: str,
        state: str = "",
        input_summary: str = "",
        output_summary: str = "",
        tool_calls: list[dict] | None = None,
        guardrail: dict | None = None,
        latency_ms: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        llm_mock: bool = False,
    ) -> TraceRecord:
        """记录一步执行。

        :param agent: Agent 名
        :param action: 动作名
        :param state: 状态机状态
        :param input_summary: 输入摘要
        :param output_summary: 输出摘要
        :param tool_calls: 本步的工具调用记录
        :param guardrail: Guardrail 结论
        :param latency_ms: 耗时（毫秒）
        :param prompt_tokens: 输入 token
        :param completion_tokens: 输出 token
        :param llm_mock: 是否为演示模式
        :return: 轨迹记录
        """
        self._step_no += 1
        record = TraceRecord(
            step_no=self._step_no,
            agent=agent,
            action=action,
            state=state,
            input_summary=input_summary,
            output_summary=output_summary,
            tool_calls=list(tool_calls or []),
            guardrail=dict(guardrail or {}),
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            llm_mock=llm_mock,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )
        self._records.append(record)
        self._persist(record)
        self._push(
            {
                "type": "trace",
                "step_no": record.step_no,
                "agent": record.agent,
                "action": record.action,
                "state": record.state,
                "input_summary": record.input_summary,
                "output_summary": record.output_summary,
                "tool_calls": record.tool_calls,
                "guardrail": record.guardrail,
                "latency_ms": record.latency_ms,
                "prompt_tokens": record.prompt_tokens,
                "completion_tokens": record.completion_tokens,
                "llm_mock": record.llm_mock,
            }
        )
        return record

    def emit(self, event_type: str, payload: dict | None = None) -> dict:
        """发出一个非步骤类事件（状态切换、等待人工、结果等）。

        :param event_type: 事件类型
        :param payload: 事件数据
        :return: 完整事件字典
        """
        event = {"type": event_type, "step_no": self._step_no, **(payload or {})}
        self._persist(
            TraceRecord(
                step_no=self._step_no,
                agent="supervisor",
                action=event_type,
                state=str(payload.get("state", "")) if payload else "",
                input_summary=json.dumps(payload or {}, ensure_ascii=False)[:500],
                output_summary="",
            )
        )
        self._push(event)
        return event

    # ---------- 内部 ----------

    def _push(self, event: dict) -> None:
        """把事件推给订阅者。

        :param event: 事件字典
        """
        if self.sink is None:
            return
        try:
            self.sink(event)
        except Exception as exc:  # noqa: BLE001 - 推送失败不影响主流程
            logger.warning("轨迹事件推送失败: %s", exc)

    def _persist(self, record: TraceRecord) -> None:
        """把轨迹写入数据库。

        :param record: 轨迹记录
        """
        from app.models import TraceStep

        try:
            with self._session_factory() as session:
                session.add(
                    TraceStep(
                        id=uuid.uuid4().hex,
                        run_id=self.run_id,
                        step_no=record.step_no,
                        agent=record.agent,
                        action=record.action,
                        state=record.state,
                        input_summary=record.input_summary,
                        output_summary=record.output_summary,
                        tool_calls=record.tool_calls,
                        guardrail=record.guardrail,
                        latency_ms=record.latency_ms,
                        prompt_tokens=record.prompt_tokens,
                        completion_tokens=record.completion_tokens,
                        llm_mock=record.llm_mock,
                    )
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001 - 轨迹落库失败不应中断调度
            logger.warning("轨迹落库失败: %s", exc)


__all__ = ["Tracer", "TraceRecord"]
