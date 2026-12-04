"""EtaEstimator：计算 ETA、里程与成本。

所有数值由确定性工具计算，大模型只负责解释成本构成。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.config import settings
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
                    "service_min": 10.0,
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
            cost_result = self.ctx.call_tool(
                "cost.calc",
                {
                    "distance_km": float(estimate.get("total_distance_km", 0.0)),
                    "duration_h": float(estimate.get("total_duration_h", 0.0)),
                    "load_kg": load,
                    "anomaly_count": 0,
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
            payload={"estimates": estimates, "routes": self._routes_with_arrivals(routes, estimates)},
            writes={"estimates": estimates},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    @staticmethod
    def _routes_with_arrivals(routes: list[dict], estimates: list[dict]) -> list[dict]:
        """把到达时刻合并回路线，供时间窗守卫校验。

        :param routes: 路线
        :param estimates: 估算结果
        :return: 带到达时刻的路线
        """
        arrival_map = {
            str(item.get("vehicle_id")): {
                str(stop.get("order_id")) + ":" + str(stop.get("kind")): stop
                for stop in item.get("stops", [])
            }
            for item in estimates
            if item.get("vehicle_id") != "TOTAL"
        }
        merged: list[dict] = []
        for route in routes:
            stops = []
            lookups = arrival_map.get(str(route.get("vehicle_id")), {})
            for stop in route.get("stops", []):
                key = str(stop.get("order_id")) + ":" + str(stop.get("kind"))
                arrival = lookups.get(key, {})
                stops.append(
                    {
                        "order_id": stop.get("order_id", ""),
                        "node": stop.get("node", ""),
                        "kind": stop.get("kind", ""),
                        "tw_end": stop.get("tw_end", 0.0),
                        "arrival_hour": float(arrival.get("arrival_hour", 0.0) or 0.0),
                        "late_min": float(arrival.get("late_min", 0.0) or 0.0),
                    }
                )
            merged.append({"vehicle_id": route.get("vehicle_id", ""), "stops": stops})
        return merged


__all__ = ["EtaEstimatorAgent"]
