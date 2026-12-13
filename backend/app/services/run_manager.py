"""RunManager：调度运行的生命周期管理。

- 每次调度在后台线程里跑 Supervisor；
- 事件进入线程安全的 EventBuffer，供 SSE 回放与续传；
- 人工审批通过线程 Event 实现"挂起—恢复"；
- 进程重启后可从 checkpoint 断点续跑。
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.config import settings
from app.core.db import session_factory
from app.core.llm import AgentLLM
from app.core.logging import get_logger
from app.harness.blackboard import Blackboard
from app.harness.checkpoint import CheckpointStore
from app.harness.context import HarnessContext
from app.harness.guardrails import Guardrails
from app.harness.supervisor import RunOutcome, Supervisor
from app.harness.tracer import Tracer
from app.models import Run
from app.services.scenario import ScenarioData

logger = get_logger(__name__)

#: 人工审批等待超时（秒）
APPROVAL_TIMEOUT = 300.0


class EventBuffer:
    """线程安全的事件缓冲（带序号，支持断线续传）。"""

    def __init__(self) -> None:
        self._events: list[dict] = []
        self._condition = threading.Condition()

    def append(self, event: dict) -> int:
        """追加一个事件。

        :param event: 事件字典
        :return: 事件序号
        """
        with self._condition:
            self._events.append(event)
            index = len(self._events) - 1
            self._condition.notify_all()
            return index

    def since(self, index: int) -> list[dict]:
        """取指定序号之后的事件。

        :param index: 起始序号（不含）
        :return: 事件列表
        """
        with self._condition:
            if index < 0:
                index = 0
            return list(self._events[index:])

    def wait(self, index: int, timeout: float = 1.0) -> list[dict]:
        """等待新事件。

        :param index: 当前已知的事件序号
        :param timeout: 等待秒数
        :return: 新事件列表（可能为空）
        """
        deadline = time.monotonic() + timeout
        with self._condition:
            while len(self._events) <= index and time.monotonic() < deadline:
                self._condition.wait(timeout=0.2)
            return list(self._events[index:])

    def __len__(self) -> int:
        with self._condition:
            return len(self._events)


@dataclass
class RunHandle:
    """一次运行的运行时句柄。"""

    run_id: str
    scenario_id: str
    events: EventBuffer = field(default_factory=EventBuffer)
    thread: threading.Thread | None = None
    decision: dict | None = None
    decision_event: threading.Event = field(default_factory=threading.Event)
    outcome: RunOutcome | None = None
    context: HarnessContext | None = None
    status: str = "pending"
    error: str = ""


class RunManager:
    """调度运行管理器（进程内单例）。"""

    def __init__(self) -> None:
        self._runs: dict[str, RunHandle] = {}
        self._lock = threading.Lock()

    # ---------- 创建 ----------

    def create_run(self, scenario: ScenarioData, harness_enabled: bool = True) -> RunHandle:
        """创建并启动一次调度。

        :param scenario: 场景数据
        :param harness_enabled: 是否走 Harness 编排（False 走单 Agent 基线）
        :return: 运行句柄
        """
        run_id = uuid.uuid4().hex
        handle = RunHandle(run_id=run_id, scenario_id=scenario.id)
        with self._lock:
            self._runs[run_id] = handle
        self._create_run_row(run_id, scenario.id, harness_enabled)

        context = HarnessContext(
            run_id=run_id,
            scenario_id=scenario.id,
            blackboard=Blackboard(),
            tracer=Tracer(run_id, sink=handle.events.append),
            guardrails=Guardrails(),
            checkpoints=CheckpointStore(),
            llm=AgentLLM(),
            harness_enabled=harness_enabled,
        )
        handle.context = context
        handle.events.append(
            {
                "type": "run_started",
                "run_id": run_id,
                "scenario_id": scenario.id,
                "harness_enabled": harness_enabled,
                "llm_mock": context.llm_mock,
                "nodes": list(scenario.nodes().values()),
                "order_count": len(scenario.orders),
                "courier_count": len(scenario.couriers),
            }
        )

        if harness_enabled:
            supervisor = Supervisor(context, scenario, human_gate=self._make_gate(handle))
            target = supervisor.run
        else:
            from app.services.single_agent import run_single_agent

            target = lambda: run_single_agent(context, scenario)  # noqa: E731 - 简化闭包

        thread = threading.Thread(target=self._run_wrapper, args=(handle, target), name=f"run-{run_id[:8]}")
        thread.daemon = True
        handle.thread = thread
        thread.start()
        return handle

    def _run_wrapper(self, handle: RunHandle, target) -> None:
        """运行线程包装：统一处理异常与状态更新。

        :param handle: 运行句柄
        :param target: 实际执行体
        """
        try:
            outcome = target()
            handle.outcome = outcome
            handle.status = outcome.status
            handle.events.append(
                {
                    "type": "done",
                    "run_id": handle.run_id,
                    "status": outcome.status,
                    "state": outcome.state,
                    "steps": outcome.steps,
                    "replans": outcome.replans,
                    "duration_ms": outcome.duration_ms,
                    "report": outcome.report,
                    "error": outcome.error,
                }
            )
        except Exception as exc:  # noqa: BLE001 - 任何异常都要回到前端
            logger.exception("调度运行失败 run=%s", handle.run_id)
            handle.status = "failed"
            handle.error = str(exc)
            handle.events.append({"type": "error", "run_id": handle.run_id, "message": str(exc)})
        finally:
            self._update_run_row(handle)

    # ---------- 人工审批 ----------

    def _make_gate(self, handle: RunHandle):
        """构造人工审批回调。

        :param handle: 运行句柄
        :return: 审批回调
        """

        def gate(action: dict) -> dict:
            handle.decision_event.clear()
            handle.decision = None
            if not handle.decision_event.wait(timeout=APPROVAL_TIMEOUT):
                logger.warning("人工审批超时，按驳回处理 run=%s", handle.run_id)
                return {"decision": "reject", "approved_by": "", "reason": "审批超时"}
            return handle.decision or {"decision": "reject", "approved_by": "", "reason": "无审批结论"}

        return gate

    def approve(self, run_id: str, action_id: str, approver: str = "") -> dict:
        """批准一条待审批动作。

        :param run_id: 运行 ID
        :param action_id: 动作 ID
        :param approver: 审批人
        :return: 处理结果
        """
        return self._decide(run_id, action_id, "approve", approver, "")

    def reject(self, run_id: str, action_id: str, approver: str = "", reason: str = "") -> dict:
        """驳回一条待审批动作。

        :param run_id: 运行 ID
        :param action_id: 动作 ID
        :param approver: 审批人
        :param reason: 驳回理由
        :return: 处理结果
        """
        return self._decide(run_id, action_id, "reject", approver, reason)

    def _decide(
        self, run_id: str, action_id: str, decision: str, approver: str, reason: str
    ) -> dict:
        """记录人工决策并唤醒挂起的运行。

        :param run_id: 运行 ID
        :param action_id: 动作 ID
        :param decision: approve / reject
        :param approver: 审批人
        :param reason: 理由
        :return: 处理结果
        """
        handle = self.get(run_id)
        if handle is None:
            return {"ok": False, "message": "运行不存在"}
        handle.decision = {
            "decision": decision,
            "approved_by": approver,
            "reason": reason,
            "action_id": action_id,
        }
        handle.decision_event.set()
        return {"ok": True, "decision": decision, "action_id": action_id}

    # ---------- 查询 ----------

    def get(self, run_id: str) -> RunHandle | None:
        """取运行句柄。

        :param run_id: 运行 ID
        :return: 句柄，不存在时返回 None
        """
        with self._lock:
            return self._runs.get(run_id)

    def list_runs(self) -> list[dict]:
        """列出内存中的运行。

        :return: 运行摘要列表
        """
        with self._lock:
            handles = list(self._runs.values())
        return [
            {
                "run_id": handle.run_id,
                "scenario_id": handle.scenario_id,
                "status": handle.status,
                "events": len(handle.events),
                "error": handle.error,
            }
            for handle in handles
        ]

    def events_since(self, run_id: str, index: int) -> list[dict]:
        """取指定序号之后的事件。

        :param run_id: 运行 ID
        :param index: 起始序号
        :return: 事件列表
        """
        handle = self.get(run_id)
        if handle is None:
            return []
        return handle.events.since(index)

    def wait_events(self, run_id: str, index: int, timeout: float = 1.0) -> list[dict]:
        """等待新事件。

        :param run_id: 运行 ID
        :param index: 当前序号
        :param timeout: 等待秒数
        :return: 新事件列表
        """
        handle = self.get(run_id)
        if handle is None:
            return []
        return handle.events.wait(index, timeout)

    # ---------- 数据库 ----------

    def _create_run_row(self, run_id: str, scenario_id: str, harness_enabled: bool) -> None:
        """写入运行记录。

        :param run_id: 运行 ID
        :param scenario_id: 场景 ID
        :param harness_enabled: 是否走 Harness
        """
        try:
            with session_factory() as session:
                session.add(
                    Run(
                        id=run_id,
                        scenario_id=scenario_id,
                        harness_enabled=harness_enabled,
                        status="running",
                        state="INIT",
                    )
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001 - 落库失败不影响运行
            logger.warning("运行记录落库失败: %s", exc)

    def _update_run_row(self, handle: RunHandle) -> None:
        """更新运行记录。

        :param handle: 运行句柄
        """
        outcome = handle.outcome
        try:
            with session_factory() as session:
                row = session.get(Run, handle.run_id)
                if row is None:
                    return
                row.status = handle.status
                row.state = outcome.state if outcome else handle.status
                row.error = handle.error or (outcome.error if outcome else "")
                row.duration_ms = outcome.duration_ms if outcome else 0
                row.updated_at = datetime.now()
                row.finished_at = datetime.now()
                session.commit()
        except Exception as exc:  # noqa: BLE001 - 落库失败不影响运行
            logger.warning("运行记录更新失败: %s", exc)


#: 进程内单例
RUN_MANAGER = RunManager()


__all__ = ["EventBuffer", "RunHandle", "RunManager", "RUN_MANAGER", "APPROVAL_TIMEOUT"]
