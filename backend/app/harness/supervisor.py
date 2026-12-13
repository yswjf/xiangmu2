"""Supervisor：状态机式编排。

每一步由 Supervisor 决定下一个激活哪个 Agent，Agent 之间不互相调用；
异常处置后会自动回到 ROUTE 动态重规划，而不是从头再来。
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.agents.anomaly_detector import AnomalyDetectorAgent
from app.agents.base import Agent, AgentResult
from app.agents.dispatcher import DispatcherAgent
from app.agents.eta_estimator import EtaEstimatorAgent
from app.agents.order_parser import OrderParserAgent
from app.agents.reporter import ReporterAgent
from app.agents.resolver import ResolverAgent
from app.agents.router import RouterAgent
from app.core.config import settings
from app.core.logging import get_logger
from app.harness.context import HarnessContext
from app.services.scenario import ScenarioData

logger = get_logger(__name__)

#: 状态机状态
STATES: tuple[str, ...] = (
    "INIT", "PARSE", "DISPATCH", "ROUTE", "ESTIMATE", "MONITOR",
    "ANOMALY", "RESOLVE", "HUMAN_REVIEW", "REPORT", "DONE", "FAILED",
)


@dataclass
class RunOutcome:
    """一次调度的最终结果。"""

    run_id: str
    status: str = "done"
    state: str = "DONE"
    steps: int = 0
    replans: int = 0
    guardrail_failures: int = 0
    report: dict = field(default_factory=dict)
    pending_actions: list = field(default_factory=list)
    error: str = ""
    duration_ms: int = 0


class Supervisor:
    """调度编排器。"""

    def __init__(
        self,
        ctx: HarnessContext,
        scenario: ScenarioData,
        human_gate: Callable[[dict], dict] | None = None,
    ) -> None:
        """构造编排器。

        :param ctx: Harness 上下文
        :param scenario: 场景数据
        :param human_gate: 人工审批回调，接收待审批动作并返回审批结论
        """
        self.ctx = ctx
        self.scenario = scenario
        self.human_gate = human_gate
        self.agents: dict[str, Agent] = {
            "order_parser": OrderParserAgent(ctx),
            "dispatcher": DispatcherAgent(ctx),
            "router": RouterAgent(ctx),
            "eta_estimator": EtaEstimatorAgent(ctx),
            "anomaly_detector": AnomalyDetectorAgent(ctx),
            "resolver": ResolverAgent(ctx),
            "reporter": ReporterAgent(ctx),
        }
        self.step_count = 0
        self.replans = 0
        self.guardrail_failures = 0
        self.error = ""
        self._last_replan_signature: str | None = None

    # ---------- 主循环 ----------

    def run(self) -> RunOutcome:
        """执行完整调度流程。

        :return: 运行结果
        """
        started = time.perf_counter()
        state = "INIT"
        self.ctx.state = state
        outcome = RunOutcome(run_id=self.ctx.run_id, state=state)
        while state not in {"DONE", "FAILED"}:
            if self.step_count >= self.ctx.max_steps:
                self.error = f"超过最大步数 {self.ctx.max_steps}，提前结束"
                state = "FAILED"
                break
            state = self._advance(state)
        outcome.status = "done" if state == "DONE" else "failed"
        outcome.state = state
        outcome.steps = self.step_count
        outcome.replans = self.replans
        outcome.guardrail_failures = self.guardrail_failures
        outcome.error = self.error
        outcome.report = self.ctx.read("report") or {}
        outcome.pending_actions = [
            item for item in (self.ctx.read("actions") or []) if item.get("status") == "pending"
        ]
        outcome.duration_ms = int((time.perf_counter() - started) * 1000)
        return outcome

    def _advance(self, state: str) -> str:
        """根据当前状态推进到下一个状态。

        :param state: 当前状态
        :return: 下一个状态
        """
        self.ctx.state = state
        if state == "INIT":
            self._load_scenario()
            return "PARSE"
        if state == "PARSE":
            self._run_agent("order_parser")
            return "DISPATCH"
        if state == "DISPATCH":
            self._run_agent("dispatcher")
            return "ROUTE"
        if state == "ROUTE":
            self._run_agent("router")
            return "ESTIMATE"
        if state == "ESTIMATE":
            self._run_agent("eta_estimator")
            return "MONITOR"
        if state == "MONITOR":
            self._run_agent("anomaly_detector")
            anomalies = self.ctx.read("anomalies") or []
            return "ANOMALY" if anomalies else "REPORT"
        if state == "ANOMALY":
            before = {str(item.get("id")) for item in (self.ctx.read("actions") or [])}
            self._run_agent("resolver")
            actions = self.ctx.read("actions") or []
            if any(item.get("status") == "pending" for item in actions):
                return "HUMAN_REVIEW"
            return self._after_resolution(actions, before)
        if state == "HUMAN_REVIEW":
            return self._human_review()
        if state == "RESOLVE":
            before = {str(item.get("id")) for item in (self.ctx.read("actions") or [])}
            self._run_agent("resolver")
            actions = self.ctx.read("actions") or []
            if any(item.get("status") == "pending" for item in actions):
                return "HUMAN_REVIEW"
            return self._after_resolution(actions, before)
        if state == "REPORT":
            self._run_agent("reporter")
            return "DONE"
        logger.warning("未知状态：%s", state)
        return "FAILED"

    # ---------- 步骤 ----------

    def _load_scenario(self) -> None:
        """揽收场景到黑板。"""
        scenario = self.scenario
        self.ctx.write(
            "orders_raw",
            [
                {"id": str(item.get("id")), "raw_text": str(item.get("raw_text", ""))}
                for item in scenario.orders
            ],
            "scenario_loader",
        )
        self.ctx.write("nodes", scenario.nodes(), "scenario_loader")
        self.ctx.write("couriers", scenario.couriers, "scenario_loader")
        self.ctx.write("anomaly_plan", scenario.anomaly or {}, "scenario_loader")
        self.step_count += 1
        self.ctx.tracer.step(
            agent="scenario_loader",
            action="load_scenario",
            state="INIT",
            output_summary=(
                f"揽收订单 {len(scenario.orders)} 条、配送员 {len(scenario.couriers)} 位"
                + (f"，注入异常 {scenario.anomaly.get('type')}" if scenario.anomaly else "")
            ),
            latency_ms=0,
        )
        self.ctx.checkpoint()

    def _run_agent(self, name: str) -> AgentResult:
        """执行一个 Agent：运行 → 守卫校验 → 打回重做 → 写回黑板 → 记录轨迹。

        :param name: Agent 名
        :return: Agent 的执行结果
        """
        agent = self.agents[name]
        self.ctx.reset_step()
        started = time.perf_counter()
        result = agent.run()
        violations: list[str] = []
        for attempt in range(2):
            guard = self.ctx.guardrails.validate(name, result.payload, self.ctx.blackboard)
            if guard.ok:
                # 重做成功：清空上一轮的违规记录，避免把已修复的问题记进轨迹
                violations = []
                break
            violations = guard.violations
            self.guardrail_failures += 1
            logger.warning("%s 守卫校验未通过：%s", name, violations)
            self.ctx.last_violations = violations
            if attempt == 0:
                result = agent.run()
        latency_ms = int((time.perf_counter() - started) * 1000)

        # 重做后仍不通过：丢弃该 Agent 的写入结果，回退到确定性模板，
        # 不让非法数据进入黑板（校验失败即打回，最多重做一次）。
        if violations:
            logger.warning("%s 守卫重做后仍未通过，丢弃本次写入：%s", name, violations)
            result = self._fallback_result(agent, result, violations)

        for key, value in result.writes.items():
            self.ctx.write(key, value, name)
        self.step_count += 1
        self.ctx.tracer.step(
            agent=name,
            action=result.action,
            state=self.ctx.state,
            input_summary=self._input_summary(name),
            output_summary=result.summary,
            tool_calls=[call.__dict__ for call in self.ctx.tool_calls],
            guardrail={"ok": not violations, "violations": violations},
            latency_ms=latency_ms,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            llm_mock=result.llm_mock,
        )
        self._persist(name, result)
        self.ctx.checkpoint()
        if name == "router":
            self.ctx.tracer.emit(
                "routes",
                {
                    "routes": [
                        {
                            "courier_id": route.get("courier_id", ""),
                            "start_node": route.get("start_node", ""),
                            "ordered_nodes": route.get("ordered_nodes", []),
                            "total_distance": route.get("total_distance", 0.0),
                        }
                        for route in result.writes.get("routes", [])
                    ]
                },
            )
        return result

    def _fallback_result(self, agent: Agent, result: AgentResult, violations: list[str]) -> AgentResult:
        """构造守卫校验失败后的降级结果。

        重做一次仍未通过时，丢弃原结果并退回确定性模板：
        保留 Agent 的动作名与摘要，但清空待写回黑板的数据与解释文本，
        避免非法数据进入黑板。

        :param agent: 执行的 Agent
        :param result: 原始执行结果
        :param violations: 触发降级的违规说明
        :return: 降级后的结果
        """
        logger.warning("%s 降级为确定性模板", agent.name)
        return AgentResult(
            agent=result.agent,
            action=result.action,
            payload={},
            writes={},
            summary=f"{result.summary}（守卫校验未通过，已降级为确定性模板）",
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            llm_mock=result.llm_mock,
        )

    def _input_summary(self, name: str) -> str:
        """生成步骤输入摘要。

        :param name: Agent 名
        :return: 摘要文本
        """
        if name == "order_parser":
            return f"待解析订单 {len(self.ctx.read('orders_raw') or [])} 条"
        if name == "dispatcher":
            return f"订单 {len(self.ctx.read('orders') or [])} 条，配送员 {len(self.ctx.read('couriers') or [])} 位"
        if name == "router":
            return f"分派方案 {len(self.ctx.read('assignments') or [])} 条"
        if name == "eta_estimator":
            return f"路线 {len(self.ctx.read('routes') or [])} 条"
        if name == "anomaly_detector":
            return f"路线 {len(self.ctx.read('routes') or [])} 条，配送员 {len(self.ctx.read('couriers') or [])} 位"
        if name == "resolver":
            return f"异常 {len(self.ctx.read('anomalies') or [])} 条"
        if name == "reporter":
            return f"轨迹步数 {self.step_count}"
        return ""

    # ---------- 异常处置与重规划 ----------

    def _replan(self, reason: str) -> str:
        """触发动态重规划。

        :param reason: 重规划原因
        :return: 下一个状态
        """
        self.replans += 1
        logger.info("触发动态重规划（第 %s 次）：%s", self.replans, reason)
        self.ctx.tracer.emit("replan", {"reason": reason, "replans": self.replans})
        return "ROUTE"

    def _after_resolution(self, actions: list[dict], before: set[str]) -> str:
        """处置完成后的分支：需要重算则重规划，否则直接出报告。

        :param actions: 处置动作列表
        :param before: 本轮决策前已有的动作 ID 集合（只对本轮新动作判定是否重规划）
        :return: 下一个状态
        """
        replan_types = {"reassign", "split", "reroute"}
        changed = [
            item
            for item in actions
            if str(item.get("id", "")) not in before
            and str(item.get("action_type", "")) in replan_types
            and str(item.get("status", "")) in {"executed", "approved"}
        ]
        self._mark_handled_batch(actions)
        if not changed:
            return "REPORT"
        signature = self._assignment_signature()
        if self._last_replan_signature is not None and signature == self._last_replan_signature:
            logger.info("分派方案未发生变化，跳过重复重规划")
            return "REPORT"
        self._last_replan_signature = signature
        return self._replan("处置动作改变了运力安排，重新规划")

    def _assignment_signature(self) -> str:
        """计算分派方案指纹（用于判断是否真的需要重规划）。

        :return: 指纹字符串
        """
        assignments = self.ctx.read("assignments") or []
        return json.dumps(
            [
                {"courier_id": item.get("courier_id"), "order_ids": item.get("order_ids", [])}
                for item in assignments
            ],
            sort_keys=True,
            ensure_ascii=False,
        )

    def _mark_handled_batch(self, actions: list[dict]) -> None:
        """把已决策的异常标记为已处理。

        :param actions: 处置动作列表
        """
        handled = list(self.ctx.read("handled_anomalies") or [])
        changed = False
        for action in actions:
            event_id = str(action.get("event_id", ""))
            status = str(action.get("status", ""))
            if not event_id or status == "pending":
                continue
            if event_id not in handled:
                handled.append(event_id)
                changed = True
        if changed:
            self.ctx.write("handled_anomalies", handled, "supervisor")

    def _human_review(self) -> str:
        """等待人工审批并处理结果。

        :return: 下一个状态
        """
        actions = self.ctx.read("actions") or []
        pending = next((item for item in actions if item.get("status") == "pending"), None)
        if pending is None:
            return self._replan("没有待审批动作")
        self.ctx.tracer.emit(
            "awaiting_human",
            {
                "action_id": pending.get("id", ""),
                "action_type": pending.get("action_type", ""),
                "rationale": pending.get("rationale", ""),
                "params": pending.get("params", {}),
                "state": self.ctx.state,
            },
        )
        if self.human_gate is None:
            decision = {"decision": "reject", "approved_by": "", "reason": "无人工审批通道"}
        else:
            decision = self.human_gate(pending)
        approved = str(decision.get("decision", "reject")) == "approve"

        updated = []
        for item in actions:
            if item.get("id") == pending.get("id"):
                item = dict(item)
                item["status"] = "approved" if approved else "rejected"
                item["approved_by"] = str(decision.get("approved_by", ""))
                item["reject_reason"] = str(decision.get("reason", ""))
            updated.append(item)
        self.ctx.write("actions", updated, "supervisor")
        self.ctx.write(
            "actions_summary",
            {
                "action_count": len(updated),
                "pending_count": sum(1 for item in updated if item.get("status") == "pending"),
                "approved_count": sum(1 for item in updated if item.get("status") == "approved"),
                "rejected_count": sum(1 for item in updated if item.get("status") == "rejected"),
                "executed_count": sum(1 for item in updated if item.get("status") == "executed"),
            },
            "supervisor",
        )
        self.ctx.tracer.emit(
            "human_decision",
            {
                "action_id": pending.get("id", ""),
                "decision": "approve" if approved else "reject",
                "approved_by": str(decision.get("approved_by", "")),
                "reason": str(decision.get("reason", "")),
            },
        )

        if approved:
            self._apply_action(pending)
            self._mark_handled(pending)
            return self._replan("人工批准后重新规划")
        self._record_feedback(pending, str(decision.get("reason", "")))
        rounds = len(self.ctx.read("human_feedback") or [])
        if rounds > settings.human_max_rounds:
            logger.warning("人工驳回次数超过上限，转入报告")
            return "REPORT"
        return "RESOLVE"

    def _mark_handled(self, action: dict) -> None:
        """把已处置的异常标记为已处理，避免重规划后重复提议。

        :param action: 已批准的动作
        """
        handled = list(self.ctx.read("handled_anomalies") or [])
        event_id = str(action.get("event_id", ""))
        if event_id and event_id not in handled:
            handled.append(event_id)
        self.ctx.write("handled_anomalies", handled, "supervisor")

    def _record_feedback(self, action: dict, reason: str) -> None:
        """记录人工驳回意见，供 Resolver 重新决策。

        :param action: 被驳回的动作
        :param reason: 驳回理由
        """
        feedback = list(self.ctx.read("human_feedback") or [])
        feedback.append(
            {
                "event_id": str(action.get("event_id", "")),
                "action_type": str(action.get("action_type", "")),
                "reason": reason,
            }
        )
        self.ctx.write("human_feedback", feedback, "supervisor")

    def _apply_action(self, action: dict) -> None:
        """把已批准的处置动作应用到黑板。

        :param action: 动作字典
        """
        action_type = str(action.get("action_type", ""))
        params = action.get("params") or {}
        if action_type not in {"reassign", "split"}:
            return
        assignments = self.ctx.read("assignments") or []
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        source = str(params.get("from_courier", ""))
        moves = [
            {"to_courier": str(move.get("to_courier", "")), "order_ids": [str(x) for x in (move.get("order_ids") or [])]}
            for move in (params.get("moves") or [])
            if move.get("to_courier")
        ]
        if not moves:
            moves = [
                {
                    "to_courier": str(params.get("to_courier", "")),
                    "order_ids": [str(item) for item in (params.get("order_ids") or [])],
                }
            ]
        moving = [order_id for move in moves for order_id in move["order_ids"]]
        if not source or not moving:
            return
        updated: list[dict] = []
        for item in assignments:
            courier_id = str(item.get("courier_id", ""))
            new_item = dict(item)
            if courier_id == source:
                new_item["order_ids"] = [o for o in item.get("order_ids", []) if str(o) not in moving]
            for move in moves:
                if courier_id == move["to_courier"]:
                    new_item["order_ids"] = list(item.get("order_ids", [])) + move["order_ids"]
            new_item["load_kg"] = round(
                sum(
                    float(orders.get(str(order_id), {}).get("weight_kg", 0.0) or 0.0)
                    for order_id in new_item.get("order_ids", [])
                ),
                1,
            )
            updated.append(new_item)
        self.ctx.write("assignments", updated, "supervisor")
        logger.info(
            "已应用处置动作 %s：%s -> %s，转移 %s 条订单",
            action_type,
            source,
            "、".join(move["to_courier"] for move in moves),
            len(moving),
        )

    # ---------- 落库 ----------

    def _persist(self, name: str, result: AgentResult) -> None:
        """把业务对象写入数据库（供接口与评测使用）。

        :param name: Agent 名
        :param result: Agent 执行结果
        """
        try:
            from app.core.db import session_factory
            from app.models import AnomalyEvent, Order, ResolutionAction, Route, Courier

            run_id = self.ctx.run_id
            with session_factory() as session:
                if name == "order_parser":
                    session.query(Order).filter(Order.run_id == run_id).delete(synchronize_session=False)
                    for item in result.writes.get("orders", []):
                        session.add(
                            Order(
                                id=f"{run_id}-{item.get('id')}",
                                run_id=run_id,
                                customer=str(item.get("customer", "")),
                                fulfillment_node=str(item.get("fulfillment_node", "")),
                                delivery_node=str(item.get("delivery_node", "")),
                                weight_kg=float(item.get("weight_kg", 0.0) or 0.0),
                                tw_start=float(item.get("tw_start", 0.0) or 0.0),
                                tw_end=float(item.get("tw_end", 0.0) or 0.0),
                                priority=str(item.get("priority", "normal")),
                                raw_text=str(item.get("raw_text", "")),
                                parse_source=str(item.get("parse_source", "rule")),
                                status="assigned" if item.get("courier_id") else "parsed",
                            )
                        )
                elif name == "dispatcher":
                    session.query(Courier).filter(Courier.run_id == run_id).delete(synchronize_session=False)
                    for courier in self.ctx.read("couriers") or []:
                        session.add(
                            Courier(
                                id=f"{run_id}-{courier.get('id')}",
                                run_id=run_id,
                                capacity_kg=float(courier.get("capacity_kg", 0.0) or 0.0),
                                speed_kmh=float(courier.get("speed_kmh", 0.0) or 0.0),
                                start_node=str(courier.get("start_node", "")),
                                courier_name=str(courier.get("courier_name", "")),
                                status="assigned"
                                if any(
                                    str(a.get("courier_id")) == str(courier.get("id"))
                                    for a in result.writes.get("assignments", [])
                                )
                                else "idle",
                            )
                        )
                elif name == "router":
                    session.query(Route).filter(Route.run_id == run_id).delete(synchronize_session=False)
                    for item in result.writes.get("routes", []):
                        session.add(
                            Route(
                                id=uuid.uuid4().hex,
                                run_id=run_id,
                                courier_id=str(item.get("courier_id", "")),
                                ordered_nodes=list(item.get("ordered_nodes", [])),
                                stops=list(item.get("stops", [])),
                                total_distance=float(item.get("total_distance", 0.0) or 0.0),
                                total_duration=0.0,
                                cost=0.0,
                                solver=str(item.get("solver", "")),
                            )
                        )
                elif name == "eta_estimator":
                    estimates = {
                        str(item.get("courier_id")): item
                        for item in result.writes.get("estimates", [])
                    }
                    for row in session.query(Route).filter(Route.run_id == run_id).all():
                        estimate = estimates.get(str(row.courier_id), {})
                        row.total_distance = float(estimate.get("total_distance_km", 0.0) or 0.0)
                        row.total_duration = float(estimate.get("total_duration_h", 0.0) or 0.0)
                        row.cost = float((estimate.get("cost") or {}).get("total", 0.0) or 0.0)
                elif name == "anomaly_detector":
                    session.query(AnomalyEvent).filter(AnomalyEvent.run_id == run_id).delete(
                        synchronize_session=False
                    )
                    for item in result.writes.get("anomalies", []):
                        session.add(
                            AnomalyEvent(
                                id=uuid.uuid4().hex,
                                run_id=run_id,
                                type=str(item.get("type", "")),
                                target_id=str(item.get("target_id", "")),
                                severity=str(item.get("severity", "medium")),
                                detected_at=datetime.now(),
                                details=dict(item.get("details", {})),
                                status="open",
                            )
                        )
                elif name == "resolver":
                    session.query(ResolutionAction).filter(
                        ResolutionAction.run_id == run_id
                    ).delete(synchronize_session=False)
                    for item in result.writes.get("actions", []):
                        session.add(
                            ResolutionAction(
                                id=str(item.get("id", uuid.uuid4().hex)),
                                run_id=run_id,
                                event_id=str(item.get("event_id", "")),
                                action_type=str(item.get("action_type", "")),
                                params=dict(item.get("params", {})),
                                rationale=str(item.get("rationale", "")),
                                customer_message=str(item.get("customer_message", "")),
                                status=str(item.get("status", "pending")),
                            )
                        )
                session.commit()
        except Exception as exc:  # noqa: BLE001 - 落库失败不应中断调度
            logger.warning("业务数据落库失败（%s）: %s", name, exc)


__all__ = ["Supervisor", "RunOutcome", "STATES"]
