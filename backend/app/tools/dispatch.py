"""订单分派算法（确定性）：载重与时间窗硬约束下的贪心择优。

调度 Agent 只负责调用这里的算法并解释结果，自身保持精简。
"""
from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.schemas.tools import EtaEstimateParams, StopSpec
from app.tools.eta import estimate_route

logger = get_logger(__name__)

#: 单车最多承担的订单数（控制路线长度）
MAX_ORDERS_PER_VEHICLE = 6


def build_stops(orders: list[dict]) -> list[dict]:
    """把订单展开成站点序列（先取后送）。

    :param orders: 订单列表
    :return: 站点列表
    """
    stops: list[dict] = []
    for order in orders:
        stops.append(
            {
                "node": str(order.get("fulfillment_node", "")),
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


def _estimate(courier: dict, orders: list[dict], network) -> dict:
    """估算某位配送员承接给定订单后的到达情况。

    :param courier: 配送员信息
    :param orders: 订单列表
    :param network: 配送网络
    :return: ETA 估算结果
    """
    return estimate_route(
        EtaEstimateParams(
            courier_id=str(courier.get("id", "")),
            speed_kmh=float(courier.get("speed_kmh", 30.0) or 30.0),
            start_node=str(courier.get("start_node", "")),
            stops=[StopSpec(**stop) for stop in build_stops(orders)],
            start_hour=settings.shift_start_hour,
        ),
        network=network,
    )


def _best_courier(
    order: dict,
    couriers: list[dict],
    assigned: dict[str, list[dict]],
    loads: dict[str, float],
    network,
    deadline: float,
    buffer_hours: float,
    weight: float,
    soft_cap: float,
) -> dict | None:
    """在候选配送员中挑选最优的一台。

    :param order: 订单
    :param couriers: 配送员池
    :param assigned: 已分配订单
    :param loads: 当前载重
    :param network: 配送网络
    :param deadline: 时间窗上限
    :param buffer_hours: 时间窗缓冲（小时）
    :param weight: 订单重量
    :param soft_cap: 揽收率软上限
    :return: 选中的配送员信息，没有可行配送员时返回 None
    """
    best: dict | None = None
    best_score: float | None = None
    for courier in couriers:
        courier_id = str(courier["id"])
        capacity = float(courier.get("capacity_kg", 0.0) or 0.0)
        if loads[courier_id] + weight > capacity:
            continue
        if len(assigned[courier_id]) >= MAX_ORDERS_PER_VEHICLE:
            continue
        load_ratio = (loads[courier_id] + weight) / capacity if capacity > 0 else 1.0
        if load_ratio > soft_cap + 1e-9:
            continue
        estimate = _estimate(courier, assigned[courier_id] + [order], network)
        delivery = next(
            (
                item
                for item in estimate.get("stops", [])
                if item.get("order_id") == str(order.get("id")) and item.get("kind") == "delivery"
            ),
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
                "courier_id": courier_id,
                "arrival_hour": arrival,
                "distance_km": estimate.get("total_distance_km", 0.0),
            }
    return best


def pick_courier(
    order: dict,
    couriers: list[dict],
    assigned: dict[str, list[dict]],
    loads: dict[str, float],
    network,
) -> dict | None:
    """为订单选择最合适的配送员（先在留有余量的配送员里选，再放宽到硬载重上限）。

    :param order: 订单
    :param couriers: 配送员池
    :param assigned: 已分配订单
    :param loads: 当前载重
    :param network: 配送网络
    :return: 选中的配送员信息，没有可行配送员时返回 None
    """
    weight = float(order.get("weight_kg", 0.0) or 0.0)
    deadline = float(order.get("tw_end", 0.0) or 0.0)
    buffer_hours = settings.time_window_buffer_min / 60.0
    for soft_cap in (settings.surge_ratio, 1.0):
        best = _best_courier(
            order, couriers, assigned, loads, network, deadline, buffer_hours, weight, soft_cap
        )
        if best is not None:
            return best
    return None


def sort_orders(orders: list[dict]) -> list[dict]:
    """按紧急度与时间窗排序（加急优先，其次时限早的先派）。

    :param orders: 订单列表
    :return: 排序后的订单
    """
    return sorted(
        orders,
        key=lambda item: (
            0 if item.get("priority") == "urgent" else 1,
            float(item.get("tw_end", 0.0) or 0.0),
            -float(item.get("weight_kg", 0.0) or 0.0),
        ),
    )


def reason_for(orders: list[dict]) -> str:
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


def assign_orders(orders: list[dict], couriers: list[dict], network) -> dict:
    """把订单分配给配送员。

    :param orders: 订单列表
    :param couriers: 配送员池
    :param network: 配送网络
    :return: ``{"assignments": [...], "unassigned": [...]}``
    """
    loads = {str(courier["id"]): 0.0 for courier in couriers}
    assigned: dict[str, list[dict]] = {str(courier["id"]): [] for courier in couriers}
    unassigned: list[dict] = []

    for order in sort_orders(orders):
        choice = pick_courier(order, couriers, assigned, loads, network)
        if choice is None:
            unassigned.append(order)
            continue
        courier_id = choice["courier_id"]
        assigned[courier_id].append(order)
        loads[courier_id] += float(order.get("weight_kg", 0.0) or 0.0)

    assignments: list[dict] = []
    for courier in couriers:
        courier_id = str(courier["id"])
        courier_orders = assigned[courier_id]
        if not courier_orders:
            continue
        assignments.append(
            {
                "courier_id": courier_id,
                "order_ids": [str(item.get("id")) for item in courier_orders],
                "load_kg": round(loads[courier_id], 1),
                "capacity_kg": float(courier.get("capacity_kg", 0.0) or 0.0),
                "stop_count": len(build_stops(courier_orders)),
                "reason": reason_for(courier_orders),
            }
        )
    return {"assignments": assignments, "unassigned": unassigned}


def validate_assignments(
    assignments: list[dict],
    couriers: list[dict],
    orders: dict[str, dict],
    network,
    checker,
) -> tuple[list[str], list[str]]:
    """用确定性校验器复核载重与时间窗。

    :param assignments: 分派方案
    :param couriers: 配送员池
    :param orders: 订单表
    :param network: 配送网络
    :param checker: 工具调用回调 ``checker(name, params) -> ToolResult``
    :return: (载重违规, 时间窗违规)
    """
    capacity_violations: list[str] = []
    window_violations: list[str] = []
    for assignment in assignments:
        courier_id = str(assignment.get("courier_id", ""))
        capacity_result = checker(
            "validators.check_capacity",
            {
                "courier_id": courier_id,
                "capacity_kg": float(assignment.get("capacity_kg", 0.0) or 0.0),
                "load_kg": float(assignment.get("load_kg", 0.0) or 0.0),
            },
        )
        if capacity_result.ok and not capacity_result.value.get("ok", True):
            capacity_violations.append(str(capacity_result.value.get("violation", "")))

        courier_orders = [
            orders[str(order_id)]
            for order_id in assignment.get("order_ids", [])
            if str(order_id) in orders
        ]
        if not courier_orders:
            continue
        courier = next((item for item in couriers if str(item.get("id")) == courier_id), {})
        estimate = _estimate(courier, courier_orders, network)
        window_result = checker(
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
                    f"{courier_id} 订单 {violation.get('order_id')} 超时 {violation.get('late_min')} 分钟"
                )
    return capacity_violations, window_violations


__all__ = [
    "MAX_ORDERS_PER_VEHICLE",
    "build_stops",
    "pick_courier",
    "sort_orders",
    "reason_for",
    "assign_orders",
    "validate_assignments",
]
