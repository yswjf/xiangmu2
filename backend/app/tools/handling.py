"""异常处置决策（确定性部分）：把异常映射成处置动作。

处置理由与买家话术仍由 Resolver 用大模型撰写，这里的函数只负责
"遇到什么异常 → 该做什么动作、动哪些订单"，保证决策可复现、可测试。
"""
from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


def find_target(
    assignments: list[dict],
    couriers: dict[str, dict],
    orders: dict[str, dict],
    source_courier: str,
    order_ids: list[str],
    checker,
    extra_moves: list[dict] | None = None,
) -> str | None:
    """寻找可以接收订单的配送员。

    :param assignments: 分派方案
    :param couriers: 配送员池
    :param orders: 订单表
    :param source_courier: 源配送员 ID
    :param order_ids: 待转移订单
    :param checker: 工具调用回调 ``checker(name, params) -> ToolResult``
    :param extra_moves: 本轮已规划的转移（用于累计校验）
    :return: 目标配送员 ID，没有可用配送员时返回 None
    """
    moving = [orders[order_id] for order_id in order_ids if order_id in orders]
    if not moving:
        return None
    for assignment in assignments:
        courier_id = str(assignment.get("courier_id", ""))
        if courier_id == source_courier:
            continue
        courier = couriers.get(courier_id)
        if not courier:
            continue
        # 目标配送员已承接的订单 + 待转移订单一起校验，避免改派后再次超载
        existing = [
            orders[str(order_id)]
            for order_id in assignment.get("order_ids", [])
            if str(order_id) in orders
        ]
        for move in extra_moves or []:
            if move["to_courier"] == courier_id:
                existing.extend(
                    orders[order_id] for order_id in move["order_ids"] if order_id in orders
                )
        result = checker(
            "vrp.check_reassign",
            {
                "courier_id": courier_id,
                "capacity_kg": float(courier.get("capacity_kg", 0.0) or 0.0),
                "speed_kmh": float(courier.get("speed_kmh", 30.0) or 30.0),
                "start_node": str(courier.get("start_node", "")),
                "orders": existing + moving,
                "buffer_min": settings.time_window_buffer_min,
                "start_hour": settings.shift_start_hour,
            },
        )
        if result.ok and result.value.get("feasible"):
            return courier_id
    return None


def plan_redistribution(
    assignments: list[dict],
    couriers: dict[str, dict],
    orders: dict[str, dict],
    source_courier: str,
    order_ids: list[str],
    checker,
) -> list[dict]:
    """把源配送员的订单逐条贪心分配给可接收的配送员。

    :param assignments: 分派方案
    :param couriers: 配送员池
    :param orders: 订单表
    :param source_courier: 源配送员 ID
    :param order_ids: 待转移订单
    :param checker: 工具调用回调
    :return: 转移方案列表 ``[{"to_courier": ..., "order_ids": [...]}]``
    """
    moves: list[dict] = []
    for order_id in order_ids:
        if order_id not in orders:
            continue
        target = find_target(
            assignments, couriers, orders, source_courier, [order_id], checker, extra_moves=moves
        )
        if target is None:
            continue
        for move in moves:
            if move["to_courier"] == target:
                move["order_ids"].append(str(order_id))
                break
        else:
            moves.append({"to_courier": target, "order_ids": [str(order_id)]})
    return moves


def _source_orders(assignments: list[dict], courier_id: str) -> list[str]:
    """取某位配送员当前承接的订单。

    :param assignments: 分派方案
    :param courier_id: 配送员 ID
    :return: 订单 ID 列表
    """
    for item in assignments:
        if str(item.get("courier_id", "")) == courier_id:
            return [str(order_id) for order_id in item.get("order_ids", [])]
    return []


def _reassign_decision(
    anomaly: dict,
    assignments: list[dict],
    couriers: dict[str, dict],
    orders: dict[str, dict],
    checker,
    label: str,
    order_ids: list[str] | None = None,
) -> dict:
    """构造"改派"类处置决策。

    :param anomaly: 异常事件
    :param assignments: 分派方案
    :param couriers: 配送员池
    :param orders: 订单表
    :param checker: 工具调用回调
    :param label: 理由里的场景描述
    :param order_ids: 指定转移订单，缺省取该车全部订单
    :return: 决策字典
    """
    courier_id = str(anomaly.get("target_id", ""))
    moving = order_ids if order_ids is not None else _source_orders(assignments, courier_id)
    if not moving:
        return {
            "action_type": "notify",
            "params": {"courier_id": courier_id},
            "rationale": f"配送员 {courier_id} {label}，但没有待转移订单，先通知买家",
        }
    moves = plan_redistribution(assignments, couriers, orders, courier_id, moving, checker)
    if not moves:
        return {
            "action_type": "escalate",
            "params": {"courier_id": courier_id},
            "rationale": f"配送员 {courier_id} {label}，且没有其他配送员可以承接 {len(moving)} 条订单，需人工调度",
        }
    targets = "、".join(move["to_courier"] for move in moves)
    return {
        "action_type": "reassign",
        "params": {
            "from_courier": courier_id,
            "to_courier": moves[0]["to_courier"],
            "order_ids": [order_id for move in moves for order_id in move["order_ids"]],
            "moves": moves,
        },
        "rationale": (
            f"配送员 {courier_id} {label}，将其承接的 {len(moving)} 条订单改派给配送员 {targets}，"
            f"改派后载重不超过额定容量"
        ),
    }


def decide_action(
    anomaly: dict,
    assignments: list[dict],
    couriers: dict[str, dict],
    orders: dict[str, dict],
    checker,
) -> dict:
    """根据异常类型决定处置动作。

    :param anomaly: 异常事件
    :param assignments: 分派方案
    :param couriers: 配送员池
    :param orders: 订单表
    :param checker: 工具调用回调
    :return: 决策字典（action_type / params / rationale）
    """
    anomaly_type = str(anomaly.get("type", ""))
    courier_id = str(anomaly.get("target_id", ""))
    if anomaly_type == "courier_breakdown":
        return _reassign_decision(
            anomaly, assignments, couriers, orders, checker, "发生故障"
        )
    if anomaly_type == "delivery_delay":
        return _reassign_decision(
            anomaly, assignments, couriers, orders, checker, "预计送达时间超出订单时间窗"
        )
    if anomaly_type == "overload":
        moving = _source_orders(assignments, courier_id)[-1:]
        return _reassign_decision(
            anomaly, assignments, couriers, orders, checker, "揽收超出额定载重", order_ids=moving
        )
    if anomaly_type == "warehouse_surge":
        return {
            "action_type": "notify",
            "params": {"courier_id": courier_id},
            "rationale": f"配送员 {courier_id} 揽收率接近上限，暂停接受新的加单并通知相关买家",
        }
    if anomaly_type == "rush_order":
        return {
            "action_type": "reroute",
            "params": {"courier_id": courier_id},
            "rationale": f"配送员 {courier_id} 收到临时加单，重新规划配送顺序并重新估算到达时间",
        }
    return {
        "action_type": "notify",
        "params": {"courier_id": courier_id},
        "rationale": "异常影响范围可控，先行通知买家",
    }


__all__ = ["find_target", "plan_redistribution", "decide_action"]
