"""AnomalyDetector：对照实时状态与规则引擎识别异常。

判定完全由 ``rules.check`` 工具完成，本 Agent 不使用大模型。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.logging import get_logger

logger = get_logger(__name__)


class AnomalyDetectorAgent(Agent):
    """异常识别 Agent。"""

    name = "anomaly_detector"
    action = "detect_anomalies"

    def run(self) -> AgentResult:
        """识别全部异常。

        :return: 执行结果
        """
        routes = self.ctx.read("routes") or []
        estimates = {str(item.get("vehicle_id")): item for item in (self.ctx.read("estimates") or [])}
        vehicles = {str(item.get("id")): item for item in (self.ctx.read("vehicles") or [])}
        assignments = {
            str(item.get("vehicle_id")): item for item in (self.ctx.read("assignments") or [])
        }
        injected_plan = self.ctx.read("anomaly_plan") or {}

        anomalies: list[dict] = []
        route_map = {str(item.get("vehicle_id")): item for item in routes}
        for vehicle_id, vehicle in vehicles.items():
            route = route_map.get(vehicle_id, {})
            assignment = assignments.get(vehicle_id, {})
            estimate = estimates.get(vehicle_id, {})
            injected = self._injected_for(injected_plan, vehicle_id)

            estimate_payload = {
                "max_late_min": float(estimate.get("max_late_min", 0.0) or 0.0),
                "late_stops": [
                    {
                        "order_id": stop.get("order_id", ""),
                        "node": stop.get("node", ""),
                        "arrival_text": stop.get("arrival_text", ""),
                        "late_min": stop.get("late_min", 0.0),
                    }
                    for stop in estimate.get("stops", [])
                    if float(stop.get("late_min", 0.0) or 0.0) > 0
                ],
            }
            if injected.get("type") == "delay":
                params = injected.get("params") or {}
                extra = float(params.get("delay_min", 0.0) or 0.0)
                estimate_payload["max_late_min"] = max(
                    float(estimate_payload["max_late_min"]), extra
                )

            result = self.ctx.call_tool(
                "rules.check",
                {
                    "vehicle": {
                        "id": vehicle_id,
                        "capacity_kg": float(vehicle.get("capacity_kg", 0.0) or 0.0),
                        "load_kg": float(assignment.get("load_kg", 0.0) or 0.0),
                    },
                    "route": {"order_ids": route.get("order_ids", [])},
                    "estimate": estimate_payload,
                    "injected": injected,
                },
            )
            if not result.ok:
                logger.warning("异常规则检查失败 %s: %s", vehicle_id, result.error)
                continue
            for event in result.value.get("events", []):
                event = dict(event)
                # 稳定的异常 ID：同一车辆同一类型在多轮重规划中保持一致
                event["id"] = f"{event.get('type')}:{event.get('target_id')}"
                event["detected_by"] = self.name
                anomalies.append(event)

        types = sorted({event.get("type", "") for event in anomalies})
        summary = f"识别到 {len(anomalies)} 条异常，类型：{'、'.join(types) if types else '无'}"
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={"anomalies": anomalies},
            writes={"anomalies": anomalies},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    @staticmethod
    def _injected_for(plan: dict, vehicle_id: str) -> dict:
        """取出作用于指定车辆的注入异常。

        :param plan: 注入计划
        :param vehicle_id: 车辆 ID
        :return: 注入异常字典
        """
        if not plan:
            return {}
        target = str(plan.get("target", ""))
        if target and target != vehicle_id:
            return {}
        return plan


__all__ = ["AnomalyDetectorAgent"]
