"""Reporter：生成复盘报告与客户沟通文案。

报告里的每个数字都来自黑板中的确定性工具输出，大模型只负责组织语言，
并由 Guardrails 校验数值接地性。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.logging import get_logger

logger = get_logger(__name__)

SYSTEM_PROMPT = (
    "你是物流调度复盘分析师。请基于给定的调度数据写一段简短的复盘总结，"
    "只使用给定数据中出现的数字，不要编造任何数值，也不要出现新的百分比。"
)


class ReporterAgent(Agent):
    """报告生成 Agent。"""

    name = "reporter"
    action = "write_report"

    def run(self) -> AgentResult:
        """生成复盘报告。

        :return: 执行结果
        """
        orders = self.ctx.read("orders") or []
        vehicles = self.ctx.read("vehicles") or []
        estimates = self.ctx.read("estimates") or []
        routes = self.ctx.read("routes") or []
        anomalies = self.ctx.read("anomalies") or []
        actions = self.ctx.read("actions") or []
        action_summary = self.ctx.read("actions_summary") or {}
        dispatch_summary = self.ctx.read("dispatch_summary") or {}

        total = next(
            (item for item in estimates if str(item.get("vehicle_id")) == "TOTAL"), {}
        )
        cost = total.get("cost") or {}
        overview = {
            "order_count": len(orders),
            "assigned_count": int(dispatch_summary.get("assigned_count", len(orders)) or 0),
            "unassigned_count": int(dispatch_summary.get("unassigned_count", 0) or 0),
            "vehicle_count": len(vehicles),
            "route_count": len(routes),
            "total_distance_km": float(total.get("total_distance_km", 0.0) or 0.0),
            "total_duration_h": float(total.get("total_duration_h", 0.0) or 0.0),
            "total_cost": float(cost.get("total", 0.0) or 0.0),
            "late_count": int(total.get("late_count", 0) or 0),
            "anomaly_count": len(anomalies),
            "action_count": int(action_summary.get("action_count", len(actions)) or 0),
            "pending_count": int(action_summary.get("pending_count", 0) or 0),
            "approved_count": int(action_summary.get("approved_count", 0) or 0),
        }
        summary = self._summary_text(overview)
        customer_messages = [
            str(item.get("customer_message", ""))
            for item in actions
            if item.get("customer_message")
        ]
        report = {
            "title": "智慧物流调度复盘报告",
            "summary": summary,
            "overview": overview,
            "routes": [
                {
                    "vehicle_id": route.get("vehicle_id", ""),
                    "order_count": len(route.get("order_ids", [])),
                    "total_distance": float(route.get("total_distance", 0.0) or 0.0),
                    "ordered_nodes": route.get("ordered_nodes", []),
                }
                for route in routes
            ],
            "anomalies": [
                {
                    "type": item.get("type", ""),
                    "target_id": item.get("target_id", ""),
                    "severity": item.get("severity", ""),
                }
                for item in anomalies
            ],
            "actions": [
                {
                    "action_type": item.get("action_type", ""),
                    "status": item.get("status", ""),
                    "rationale": item.get("rationale", ""),
                }
                for item in actions
            ],
            "customer_messages": customer_messages,
        }
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={"report": report, "summary": summary},
            writes={"report": report},
            summary=summary[:160],
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    def _summary_text(self, overview: dict) -> str:
        """生成复盘总结（演示模式使用模板，保证数值全部接地）。

        :param overview: 概览数据
        :return: 总结文本
        """
        template = (
            f"本次调度共安排 {overview['assigned_count']} 条订单，未分配 {overview['unassigned_count']} 条，"
            f"由 {overview['vehicle_count']} 台车执行，"
            f"总里程 {overview['total_distance_km']} 公里，总工时 {overview['total_duration_h']} 小时，"
            f"成本 {overview['total_cost']} 元；"
            f"识别异常 {overview['anomaly_count']} 条，生成处置动作 {overview['action_count']} 条，"
            f"其中 {overview['approved_count']} 条已获人工批准、{overview['pending_count']} 条待人工确认，"
            f"迟单 {overview['late_count']} 条。"
        )
        if self.ctx.llm_mock:
            return template
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": template},
            ],
            mock_content=template,
        )
        return text or template


__all__ = ["ReporterAgent"]
