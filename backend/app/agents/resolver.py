"""Resolver：异常处置决策、处置话术与人工升级。

- 决策逻辑（异常 → 动作）在 ``tools/handling.py`` 中，是确定性的；
- 高风险动作（reassign / escalate）写入待审批状态，由 Supervisor 挂起等待人工确认。
"""
from __future__ import annotations

import uuid

from app.agents.base import Agent, AgentResult
from app.core.logging import get_logger
from app.core.prompts import ANOMALY_LABELS, RESOLVER as SYSTEM_PROMPT
from app.harness.guardrails import HUMAN_REQUIRED_ACTIONS
from app.tools.handling import decide_action

logger = get_logger(__name__)



class ResolverAgent(Agent):
    """异常处置 Agent。"""

    name = "resolver"
    action = "resolve_anomalies"

    def run(self) -> AgentResult:
        """对全部异常做出处置决策。"""
        anomalies = self.ctx.read("anomalies") or []
        handled = set(self.ctx.read("handled_anomalies") or [])
        feedback = self.ctx.read("human_feedback") or []
        rejected_events = {str(item.get("event_id", "")) for item in feedback}
        assignments = self.ctx.read("assignments") or []
        couriers = {str(item.get("id")): item for item in (self.ctx.read("couriers") or [])}
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}

        # 保留此前已决策的动作（已批准 / 已驳回 / 已执行），保证处置轨迹完整
        actions: list[dict] = [
            item
            for item in (self.ctx.read("actions") or [])
            if item.get("status") in {"approved", "rejected", "executed"}
        ]
        for anomaly in anomalies:
            anomaly_id = str(anomaly.get("id", ""))
            if anomaly_id in rejected_events:
                actions.append(self._build_action(anomaly, self._fallback_decision(anomaly)))
                continue
            if anomaly_id in handled:
                continue
            decision = decide_action(anomaly, assignments, couriers, orders, self.ctx.call_tool)
            reference = self._reference(anomaly)
            if reference.get("cases"):
                first = reference["cases"][0]
                decision["rationale"] = f"{decision['rationale']}；参考历史案例：{first['title']}"
            actions.append(self._build_action(anomaly, decision, reference))

        pending = [item for item in actions if item.get("status") == "pending"]
        actions_summary = {"action_count": len(actions), "pending_count": len(pending)}
        for status in ("approved", "rejected", "executed"):
            actions_summary[f"{status}_count"] = sum(
                1 for item in actions if item.get("status") == status
            )
        summary = f"生成 {len(actions)} 条处置动作，其中 {len(pending)} 条需要人工确认"
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={"actions": actions},
            writes={"actions": actions, "actions_summary": actions_summary},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    # ---------- 内部 ----------

    @staticmethod
    def _fallback_decision(anomaly: dict) -> dict:
        """人工驳回后的降级处置：只通知买家，不再提议原方案。"""
        return {
            "action_type": "notify",
            "params": {"courier_id": str(anomaly.get("target_id", ""))},
            "rationale": "人工驳回原处置方案，改为通知买家并持续监控运力",
        }

    def _reference(self, anomaly: dict) -> dict:
        """检索同类历史案例，供处置决策参考。

        检索用的是**中文**查询词：案例库里的标题与摘要都是中文，
        若用英文枚举值（如 ``courier_breakdown``）去查，字符 n-gram
        与中文语料几乎不重合，相似度会趋近 0、排序失去意义。
        这里用异常类型的中文标签 + 目标对象拼成查询。
        """
        anomaly_type = str(anomaly.get("type", ""))
        label = ANOMALY_LABELS.get(anomaly_type, anomaly_type)
        target = str(anomaly.get("target_id", ""))
        query = f"{label} {target}".strip()
        result = self.ctx.call_tool(
            "case.search",
            {"query": query, "anomaly_type": str(anomaly.get("type", "")), "limit": 2},
        )
        if not result.ok:
            return {}
        return {"backend": result.value.get("backend", "local"), "cases": result.value.get("cases", [])}

    def _build_action(self, anomaly: dict, decision: dict, reference: dict | None = None) -> dict:
        """构造一条处置动作（含理由与买家话术）。"""
        action_type = str(decision.get("action_type", "notify"))
        params = dict(decision.get("params") or {})
        status = "pending" if action_type in HUMAN_REQUIRED_ACTIONS else "executed"
        rationale = self._explain(str(decision.get("rationale", "")), params)
        return {
            "id": uuid.uuid4().hex,
            "event_id": str(anomaly.get("id", "")),
            "action_type": action_type,
            "params": params,
            "rationale": rationale,
            "customer_message": self._customer_message(anomaly, params),
            "reference_cases": [item.get("id", "") for item in (reference or {}).get("cases", [])],
            "status": status,
            "severity": str(anomaly.get("severity", "medium")),
        }

    def _explain(self, rationale: str, params: dict) -> str:
        """调用大模型润色处置理由（演示模式使用模板）。"""
        if self.ctx.llm_mock:
            return rationale
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"处置参数 {params}，请润色以下理由：{rationale}"},
            ],
            mock_content=rationale,
        )
        return text or rationale

    def _customer_message(self, anomaly: dict, params: dict) -> str:
        """生成买家通知话术。"""
        order_ids = params.get("order_ids") or []
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        order_id = str(order_ids[0]) if order_ids else ""
        customer = str(orders.get(order_id, {}).get("customer", "买家"))
        target = str(params.get("to_courier", "")) or str(params.get("courier_id", ""))
        template = (
            f"{customer}您好，您的订单 {order_id} 因{ANOMALY_LABELS.get(str(anomaly.get('type', '')), '运力安排调整')}"
            f"需要调整，已安排配送员 {target} 接续处理，我们会持续跟进并第一时间同步进展。"
        )
        if self.ctx.llm_mock:
            return template
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"异常类型 {anomaly.get('type')}，买家 {customer}，请写一条通知话术。"},
            ],
            mock_content=template,
        )
        return text or template


__all__ = ["ResolverAgent"]
