"""Router：为每位配送员规划配送顺序与路线。

路径求解全部由工具完成（贪心插入 + 2-opt），本 Agent 不使用大模型。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class RouterAgent(Agent):
    """路径规划 Agent。"""

    name = "router"
    action = "plan_routes"

    def run(self) -> AgentResult:
        """为所有配送员规划路线。

        :return: 执行结果
        """
        assignments = self.ctx.read("assignments") or []
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        couriers = {str(item.get("id")): item for item in (self.ctx.read("couriers") or [])}

        routes: list[dict] = []
        for assignment in assignments:
            courier_id = str(assignment.get("courier_id", ""))
            courier = couriers.get(courier_id)
            if not courier:
                continue
            order_ids = [str(item) for item in assignment.get("order_ids", [])]
            slots: list[tuple[str, dict]] = []
            for order_id in order_ids:
                order = orders.get(order_id)
                if not order:
                    continue
                slots.append(
                    (
                        f"{order_id}:P",
                        {
                            "node": str(order.get("fulfillment_node", "")),
                            "order_id": order_id,
                            "kind": "pickup",
                            "tw_end": 0.0,
                        },
                    )
                )
                slots.append(
                    (
                        f"{order_id}:D",
                        {
                            "node": str(order.get("delivery_node", "")),
                            "order_id": order_id,
                            "kind": "delivery",
                            "tw_end": float(order.get("tw_end", 0.0) or 0.0),
                        },
                    )
                )
            if not slots:
                continue

            solve_result = self.ctx.call_tool(
                "vrp.solve",
                {
                    "start_node": str(courier.get("start_node", "")),
                    "stops": [key for key, _ in slots],
                    "stop_nodes": [info["node"] for _, info in slots],
                    # 出库揽收必须早于派送：把 (出库揽收槽位, 派送槽位) 作为先后约束传给求解器
                    "precedence_pairs": [
                        [f"{order_id}:P", f"{order_id}:D"] for order_id in order_ids
                    ],
                    # 时间窗：派送槽位带截止时刻，供求解器做超时最小化
                    "stop_tw_end": [info["tw_end"] for _, info in slots],
                    "speed_kmh": float(courier.get("speed_kmh", 30.0) or 30.0),
                    "service_min": settings.service_time_min,
                    "start_hour": settings.shift_start_hour,
                    "solver": settings.solver_name,
                },
            )
            if not solve_result.ok:
                logger.warning("路径求解失败 %s: %s", courier_id, solve_result.error)
                continue
            solved = solve_result.value
            slot_map = {key: info for key, info in slots}
            ordered_stops = [slot_map[key] for key in solved.get("stops", []) if key in slot_map]

            if ordered_stops:
                self.ctx.call_tool(
                    "graph.shortest_path",
                    {"from_node": str(courier.get("start_node", "")), "to_node": ordered_stops[0]["node"]},
                )

            routes.append(
                {
                    "courier_id": courier_id,
                    "start_node": str(courier.get("start_node", "")),
                    "ordered_nodes": [stop["node"] for stop in ordered_stops],
                    "stops": ordered_stops,
                    "order_ids": order_ids,
                    "total_distance": float(solved.get("total_distance_km", 0.0)),
                    "solver": str(solved.get("solver", settings.solver_name)),
                }
            )

        total = sum(route["total_distance"] for route in routes)
        summary = f"为 {len(routes)} 位配送员规划路线，累计里程 {round(total, 1)} 公里"
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={"routes": routes},
            writes={"routes": routes},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )


__all__ = ["RouterAgent"]
