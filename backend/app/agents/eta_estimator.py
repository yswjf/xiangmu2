"""EtaEstimator：计算 ETA、里程与成本。

所有数值由确定性工具计算，大模型只负责解释成本构成。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.config import settings
from app.tools.eta import merge_arrivals
from app.core.logging import get_logger

logger = get_logger(__name__)

SYSTEM_PROMPT = (
    "你是物流成本分析师。请根据给定的里程、工时与成本分项，用两三句话说明成本构成，"
    "不要编造任何数字，只使用给定数据中出现的数值。"
)


class EtaEstimatorAgent(Agent):
    """ETA / 成本核算 Agent。"""

    name = "eta_estimator"
    action = "estimate_eta_cost"

    def run(self) -> AgentResult:
        """计算全部路线的 ETA 与成本。

        :return: 执行结果
        """
        routes = self.ctx.read("routes") or []
        vehicles = {str(item.get("id")): item for item in (self.ctx.read("vehicles") or [])}
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        anomalies = self.ctx.read("anomalies") or []

        # 异常按目标车辆归集，用于计算该车的异常罚金
        anomalies_by_vehicle: dict[str, int] = {}
        for anomaly in anomalies:
            target = str(anomaly.get("target_id", "") or "")
            if target:
                anomalies_by_vehicle[target] = anomalies_by_vehicle.get(target, 0) + 1

        estimates: list[dict] = []
        total_distance = 0.0
        total_duration = 0.0
        total_cost = 0.0
        distance_cost = 0.0
        labor_cost = 0.0
        late_count = 0
        for route in routes:
            vehicle_id = str(route.get("vehicle_id", ""))
            vehicle = vehicles.get(vehicle_id, {})
            speed = float(vehicle.get("speed_kmh", 30.0) or 30.0)
            stops = [
                {
                    "node": str(stop.get("node", "")),
                    "order_id": str(stop.get("order_id", "")),
                    "kind": str(stop.get("kind", "delivery")),
                    "tw_end": float(stop.get("tw_end", 0.0) or 0.0),
                    "service_min": settings.service_time_min,
                }
                for stop in route.get("stops", [])
            ]
            start_hour = settings.shift_start_hour
            eta_result = self.ctx.call_tool(
                "eta.estimate",
                {
                    "vehicle_id": vehicle_id,
                    "speed_kmh": speed,
                    "start_node": str(route.get("start_node", "")),
                    "stops": stops,
                    "start_hour": start_hour,
                },
            )
            if not eta_result.ok:
                logger.warning("ETA 计算失败 %s: %s", vehicle_id, eta_result.error)
                continue
            estimate = eta_result.value
            load = sum(
                float(orders.get(str(order_id), {}).get("weight_kg", 0.0) or 0.0)
                for order_id in route.get("order_ids", [])
            )
            anomaly_count = anomalies_by_vehicle.get(vehicle_id, 0)
            cost_result = self.ctx.call_tool(
                "cost.calc",
                {
                    "distance_km": float(estimate.get("total_distance_km", 0.0)),
                    "duration_h": float(estimate.get("total_duration_h", 0.0)),
                    "load_kg": load,
                    "anomaly_count": anomaly_count,
                },
            )
            cost = cost_result.value if cost_result.ok else {}
            estimates.append(
                {
                    "vehicle_id": vehicle_id,
                    "total_distance_km": float(estimate.get("total_distance_km", 0.0)),
                    "total_duration_h": float(estimate.get("total_duration_h", 0.0)),
                    "finish_hour": float(estimate.get("finish_hour", 0.0)),
                    "finish_text": str(estimate.get("finish_text", "")),
                    "late_count": int(estimate.get("late_count", 0)),
                    "max_late_min": float(estimate.get("max_late_min", 0.0)),
                    "load_kg": round(load, 1),
                    "cost": cost,
                    "stops": estimate.get("stops", []),
                }
            )
            total_distance += float(estimate.get("total_distance_km", 0.0))
            total_duration += float(estimate.get("total_duration_h", 0.0))
            total_cost += float(cost.get("total", 0.0) or 0.0)
            distance_cost += float(cost.get("distance_cost", 0.0) or 0.0)
            labor_cost += float(cost.get("labor_cost", 0.0) or 0.0)
            late_count += int(estimate.get("late_count", 0))

        estimates.append(
            {
                "vehicle_id": "TOTAL",
                "total_distance_km": round(total_distance, 2),
                "total_duration_h": round(total_duration, 3),
                "load_kg": round(sum(item["load_kg"] for item in estimates), 1),
                "late_count": late_count,
                "cost": {
                    "distance_cost": round(distance_cost, 2),
                    "labor_cost": round(labor_cost, 2),
                    "penalty": 0.0,
                    "total": round(total_cost, 2),
                    "unit": "元",
                },
            }
        )

        summary = (
            f"总里程 {round(total_distance, 1)} 公里，总工时 {round(total_duration, 2)} 小时，"
            f"成本 {round(total_cost, 2)} 元，迟单 {late_count} 条"
        )
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={"estimates": estimates, "routes": merge_arrivals(routes, estimates)},
            writes={"estimates": estimates},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )


__all__ = ["EtaEstimatorAgent"]
