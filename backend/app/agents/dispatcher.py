"""Dispatcher：把订单分配给车辆，满足载重与时间窗硬约束。

分配算法本身是确定性的（按紧急度与时间窗排序，贪心选代价最小的车辆），
大模型只负责解释分配理由。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.config import settings
from app.core.logging import get_logger
from app.schemas.tools import EtaEstimateParams, StopSpec
from app.tools.eta import estimate_route
from app.tools.graph import get_network

logger = get_logger(__name__)

#: 单车最多承担的订单数（控制路线长度）
MAX_ORDERS_PER_VEHICLE = 6

SYSTEM_PROMPT = (
    "你是物流调度主管。请根据给定的车辆与订单分派方案，用两到三句话解释分派理由，"
    "重点说明紧急订单的处理与时间窗满足情况，不要编造任何数字。"
)


class DispatcherAgent(Agent):
    """订单分派 Agent。"""

    name = "dispatcher"
    action = "assign_orders"

    def run(self) -> AgentResult:
        """完成订单分派。

        :return: 执行结果
        """
        orders = self.ctx.read("orders") or []
        vehicles = self.ctx.read("vehicles") or []
        network = get_network()

        loads = {str(vehicle["id"]): 0.0 for vehicle in vehicles}
        assigned: dict[str, list[dict]] = {str(vehicle["id"]): [] for vehicle in vehicles}
        unassigned: list[dict] = []

        ordered = sorted(
            orders,
            key=lambda item: (
                0 if item.get("priority") == "urgent" else 1,
                float(item.get("tw_end", 0.0) or 0.0),
                -float(item.get("weight_kg", 0.0) or 0.0),
            ),
        )
        for order in ordered:
            choice = self._pick_vehicle(order, vehicles, assigned, loads, network)
            if choice is None:
                unassigned.append(order)
                continue
            vehicle_id = choice["vehicle_id"]
            assigned[vehicle_id].append(order)
            loads[vehicle_id] += float(order.get("weight_kg", 0.0) or 0.0)

        assignments: list[dict] = []
        capacity_violations: list[str] = []
        window_violations: list[str] = []
        for vehicle in vehicles:
            vehicle_id = str(vehicle["id"])
            vehicle_orders = assigned[vehicle_id]
            if not vehicle_orders:
                continue
            load = round(loads[vehicle_id], 1)
            capacity_result = self.ctx.call_tool(
                "validators.check_capacity",
                {
                    "vehicle_id": vehicle_id,
                    "capacity_kg": float(vehicle.get("capacity_kg", 0.0)),
                    "load_kg": load,
                },
            )
            if capacity_result.ok and not capacity_result.value.get("ok", True):
                capacity_violations.append(str(capacity_result.value.get("violation", "")))

            stops = self._stops_for(vehicle_orders)
            estimate = estimate_route(
                EtaEstimateParams(
                    vehicle_id=vehicle_id,
                    speed_kmh=float(vehicle.get("speed_kmh", 30.0)),
                    start_node=str(vehicle.get("start_node", "")),
                    stops=[StopSpec(**stop) for stop in stops],
                    start_hour=settings.shift_start_hour,
                ),
                network=network,
            )
            window_result = self.ctx.call_tool(
                "validators.check_window",
                {
                    "stops": [
                        {
                            "order_id": stop.get("order_id"),
                            "node": stop.get("node"),
                            "arrival_hour": stop.get("arrival_hour"),
                            "tw_end": stop.get("tw_end"),
                        }
                        for stop in estimate.get("stops", [])
                    ],
                    "buffer_min": settings.time_window_buffer_min,
                },
            )
            if window_result.ok and not window_result.value.get("ok", True):
                for violation in window_result.value.get("violations", []):
                    window_violations.append(
                        f"{vehicle_id} 订单 {violation.get('order_id')} 超时 {violation.get('late_min')} 分钟"
                    )

            assignments.append(
                {
                    "vehicle_id": vehicle_id,
                    "order_ids": [str(item.get("id")) for item in vehicle_orders],
                    "load_kg": load,
                    "capacity_kg": float(vehicle.get("capacity_kg", 0.0)),
                    "stop_count": len(stops),
                    "reason": self._reason(vehicle_orders),
                }
            )

        if unassigned:
            logger.warning("有 %s 条订单未能分配（载重或时间窗不满足）", len(unassigned))

        rationale = self._explain(assignments, unassigned)
        payload = {
            "assignments": assignments,
            "unassigned": [str(item.get("id")) for item in unassigned],
            "rationale": rationale,
            "capacity_violations": capacity_violations,
            "window_violations": window_violations,
        }
        dispatch_summary = {
            "assigned_count": sum(len(item["order_ids"]) for item in assignments),
            "unassigned_count": len(unassigned),
            "vehicle_count": len(assignments),
        }
        writes = {"assignments": assignments, "dispatch_summary": dispatch_summary}
        summary = (
            f"分派 {sum(len(item['order_ids']) for item in assignments)} 条订单到 "
            f"{len(assignments)} 台车，未分配 {len(unassigned)} 条"
        )
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload=payload,
            writes=writes,
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    # ---------- 内部 ----------

    @staticmethod
    def _stops_for(orders: list[dict]) -> list[dict]:
        """把订单展开成站点序列（先取后送）。

        :param orders: 订单列表
        :return: 站点列表
        """
        stops: list[dict] = []
        for order in orders:
            stops.append(
                {
                    "node": str(order.get("pickup_node", "")),
                    "order_id": str(order.get("id", "")),
                    "kind": "pickup",
                    "tw_end": 0.0,
                    "service_min": settings.service_time_min,
                }
            )
            stops.append(
                {
                    "node": str(order.get("delivery_node", "")),
                    "order_id": str(order.get("id", "")),
                    "kind": "delivery",
                    "tw_end": float(order.get("tw_end", 0.0) or 0.0),
                    "service_min": settings.service_time_min,
                }
            )
        return stops

    def _pick_vehicle(
        self,
        order: dict,
        vehicles: list[dict],
        assigned: dict[str, list[dict]],
        loads: dict[str, float],
        network,
    ) -> dict | None:
        """为订单选择最合适的车辆。

        :param order: 订单
        :param vehicles: 车辆池
        :param assigned: 已分配订单
        :param loads: 当前载重
        :param network: 路网
        :return: 选中的车辆信息，没有可行车辆时返回 None
        """
        weight = float(order.get("weight_kg", 0.0) or 0.0)
        deadline = float(order.get("tw_end", 0.0) or 0.0)
        buffer_hours = settings.time_window_buffer_min / 60.0
        # 两轮择优：先在留有余量的车辆里选，实在没有再放宽到硬载重上限
        for soft_cap in (settings.surge_ratio, 1.0):
            best = self._best_vehicle(
                order, vehicles, assigned, loads, network, deadline, buffer_hours, weight, soft_cap
            )
            if best is not None:
                return best
        return None

    def _best_vehicle(
        self,
        order: dict,
        vehicles: list[dict],
        assigned: dict[str, list[dict]],
        loads: dict[str, float],
        network,
        deadline: float,
        buffer_hours: float,
        weight: float,
        soft_cap: float,
    ) -> dict | None:
        """在候选车辆中挑选最优的一台。

        :param order: 订单
        :param vehicles: 车辆池
        :param assigned: 已分配订单
        :param loads: 当前载重
        :param network: 路网
        :param deadline: 时间窗上限
        :param buffer_hours: 时间窗缓冲（小时）
        :param weight: 订单重量
        :param soft_cap: 装载率软上限
        :return: 选中的车辆信息，没有可行车辆时返回 None
        """
        best: dict | None = None
        best_score: float | None = None
        for vehicle in vehicles:
            vehicle_id = str(vehicle["id"])
            capacity = float(vehicle.get("capacity_kg", 0.0) or 0.0)
            if loads[vehicle_id] + weight > capacity:
                continue
            if len(assigned[vehicle_id]) >= MAX_ORDERS_PER_VEHICLE:
                continue
            load_ratio = (loads[vehicle_id] + weight) / capacity if capacity > 0 else 1.0
            if load_ratio > soft_cap + 1e-9:
                continue
            stops = self._stops_for(assigned[vehicle_id] + [order])
            estimate = estimate_route(
                EtaEstimateParams(
                    vehicle_id=vehicle_id,
                    speed_kmh=float(vehicle.get("speed_kmh", 30.0)),
                    start_node=str(vehicle.get("start_node", "")),
                    stops=[StopSpec(**stop) for stop in stops],
                    start_hour=settings.shift_start_hour,
                ),
                network=network,
            )
            delivery = next(
                (item for item in estimate.get("stops", []) if item.get("order_id") == str(order.get("id"))
                 and item.get("kind") == "delivery"),
                None,
            )
            if delivery is None:
                continue
            arrival = float(delivery.get("arrival_hour", 0.0))
            if deadline and arrival > deadline - buffer_hours:
                continue
            score = (
                arrival * 100.0
                + load_ratio * 20.0
                + 0.02 * float(estimate.get("total_distance_km", 0.0))
            )
            if best_score is None or score < best_score:
                best_score = score
                best = {
                    "vehicle_id": vehicle_id,
                    "arrival_hour": arrival,
                    "distance_km": estimate.get("total_distance_km", 0.0),
                }
        return best

    @staticmethod
    def _reason(orders: list[dict]) -> str:
        """生成一条确定性的分派理由。

        :param orders: 分配给该车的订单
        :return: 理由文本
        """
        urgent = sum(1 for item in orders if item.get("priority") == "urgent")
        total = sum(float(item.get("weight_kg", 0.0) or 0.0) for item in orders)
        earliest = min(float(item.get("tw_end", 0.0) or 0.0) for item in orders)
        parts = [f"承接 {len(orders)} 单"]
        if urgent:
            parts.append(f"含 {urgent} 单加急")
        parts.append(f"总重 {round(total, 1)}kg")
        parts.append(f"最早时限 {earliest:.1f}")
        return "，".join(parts)

    def _explain(self, assignments: list[dict], unassigned: list[dict]) -> str:
        """调用大模型解释分派理由（演示模式退回模板）。

        :param assignments: 分派方案
        :param unassigned: 未分配订单
        :return: 解释文本
        """
        template = (
            f"共 {len(assignments)} 台车承担配送任务，"
            f"每台车按载重与时间窗择优承接订单；"
            f"其中未分配订单 {len(unassigned)} 条。"
        )
        if self.ctx.llm_mock:
            return template
        lines = [
            f"- {item['vehicle_id']}：{item['reason']}" for item in assignments[:8]
        ]
        user = "\n".join(lines)
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user},
            ],
            mock_content=template,
        )
        return text or template


__all__ = ["DispatcherAgent", "MAX_ORDERS_PER_VEHICLE"]
