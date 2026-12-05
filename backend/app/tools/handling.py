"""异常处置决策（确定性部分）：把异常映射成处置动作。

处置理由与客户话术仍由 Resolver 用大模型撰写，这里的函数只负责
"遇到什么异常 → 该做什么动作、动哪些订单"，保证决策可复现、可测试。
"""
from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


def find_target(
    assignments: list[dict],
    vehicles: dict[str, dict],
    orders: dict[str, dict],
    source_vehicle: str,
    order_ids: list[str],
    checker,
    extra_moves: list[dict] | None = None,
) -> str | None:
    """寻找可以接收订单的车辆。

    :param assignments: 分派方案
    :param vehicles: 车辆池
    :param orders: 订单表
    :param source_vehicle: 源车辆 ID
    :param order_ids: 待转移订单
    :param checker: 工具调用回调 ``checker(name, params) -> ToolResult``
    :param extra_moves: 本轮已规划的转移（用于累计校验）
    :return: 目标车辆 ID，没有可用车辆时返回 None
    """
    moving = [orders[order_id] for order_id in order_ids if order_id in orders]
    if not moving:
        return None
    for assignment in assignments:
        vehicle_id = str(assignment.get("vehicle_id", ""))
        if vehicle_id == source_vehicle:
            continue
        vehicle = vehicles.get(vehicle_id)
        if not vehicle:
            continue
        # 目标车辆已承接的订单 + 待转移订单一起校验，避免改派后再次超载
        existing = [
            orders[str(order_id)]
            for order_id in assignment.get("order_ids", [])
            if str(order_id) in orders
        ]
        for move in extra_moves or []:
            if move["to_vehicle"] == vehicle_id:
                existing.extend(
                    orders[order_id] for order_id in move["order_ids"] if order_id in orders
                )
        result = checker(
            "vrp.check_reassign",
            {
                "vehicle_id": vehicle_id,
                "capacity_kg": float(vehicle.get("capacity_kg", 0.0) or 0.0),
                "speed_kmh": float(vehicle.get("speed_kmh", 30.0) or 30.0),
                "start_node": str(vehicle.get("start_node", "")),
                "orders": existing + moving,
                "buffer_min": settings.time_window_buffer_min,
                "start_hour": settings.shift_start_hour,
            },
        )
        if result.ok and result.value.get("feasible"):
            return vehicle_id
    return None


def plan_redistribution(
    assignments: list[dict],
    vehicles: dict[str, dict],
    orders: dict[str, dict],
    source_vehicle: str,
    order_ids: list[str],
    checker,
) -> list[dict]:
    """把源车辆的订单逐条贪心分配给可接收的车辆。

    :param assignments: 分派方案
    :param vehicles: 车辆池
    :param orders: 订单表
    :param source_vehicle: 源车辆 ID
    :param order_ids: 待转移订单
    :param checker: 工具调用回调
    :return: 转移方案列表 ``[{"to_vehicle": ..., "order_ids": [...]}]``
    """
    moves: list[dict] = []
    for order_id in order_ids:
        if order_id not in orders:
            continue
        target = find_target(
            assignments, vehicles, orders, source_vehicle, [order_id], checker, extra_moves=moves
        )
        if target is None:
            continue
        for move in moves:
            if move["to_vehicle"] == target:
                move["order_ids"].append(str(order_id))
                break
        else:
            moves.append({"to_vehicle": target, "order_ids": [str(order_id)]})
    return moves


def _source_orders(assignments: list[dict], vehicle_id: str) -> list[str]:
    """取某辆车当前承接的订单。

    :param assignments: 分派方案
    :param vehicle_id: 车辆 ID
    :return: 订单 ID 列表
    """
    for item in assignments:
        if str(item.get("vehicle_id", "")) == vehicle_id:
            return [str(order_id) for order_id in item.get("order_ids", [])]
    return []


def _reassign_decision(
    anomaly: dict,
    assignments: list[dict],
    vehicles: dict[str, dict],
    orders: dict[str, dict],
    checker,
    label: str,
    order_ids: list[str] | None = None,
) -> dict:
    """构造"改派"类处置决策。

    :param anomaly: 异常事件
    :param assignments: 分派方案
    :param vehicles: 车辆池
    :param orders: 订单表
    :param checker: 工具调用回调
    :param label: 理由里的场景描述
    :param order_ids: 指定转移订单，缺省取该车全部订单
    :return: 决策字典
    """
    vehicle_id = str(anomaly.get("target_id", ""))
    moving = order_ids if order_ids is not None else _source_orders(assignments, vehicle_id)
    if not moving:
        return {
            "action_type": "notify",
            "params": {"vehicle_id": vehicle_id},
            "rationale": f"车辆 {vehicle_id} {label}但没有待转移订单，先通知客户",
        }
    moves = plan_redistribution(assignments, vehicles, orders, vehicle_id, moving, checker)
    if not moves:
        return {
            "action_type": "escalate",
            "params": {"vehicle_id": vehicle_id},
            "rationale": f"车辆 {vehicle_id} {label}且没有其他车辆可以承接 {len(moving)} 条订单，需人工调度",
        }
    targets = "、".join(move["to_vehicle"] for move in moves)
    return {
        "action_type": "reassign",
        "params": {
            "from_vehicle": vehicle_id,
            "to_vehicle": moves[0]["to_vehicle"],
            "order_ids": [order_id for move in moves for order_id in move["order_ids"]],
            "moves": moves,
        },
        "rationale": (
            f"车辆 {vehicle_id} {label}，将其承接的 {len(moving)} 条订单改派给车辆 {targets}，"
            f"改派后载重不超过额定容量"
        ),
    }


def decide_action(
    anomaly: dict,
    assignments: list[dict],
    vehicles: dict[str, dict],
    orders: dict[str, dict],
    checker,
) -> dict:
    """根据异常类型决定处置动作。

    :param anomaly: 异常事件
    :param assignments: 分派方案
    :param vehicles: 车辆池
    :param orders: 订单表
    :param checker: 工具调用回调
    :return: 决策字典（action_type / params / rationale）
    """
    anomaly_type = str(anomaly.get("type", ""))
    vehicle_id = str(anomaly.get("target_id", ""))
    if anomaly_type == "vehicle_breakdown":
        return _reassign_decision(
            anomaly, assignments, vehicles, orders, checker, "发生故障，"
        )
    if anomaly_type == "delay":
        return _reassign_decision(
            anomaly, assignments, vehicles, orders, checker, "预计送达时间超出订单时间窗，"
        )
    if anomaly_type == "overload":
        moving = _source_orders(assignments, vehicle_id)[-1:]
        return _reassign_decision(
            anomaly, assignments, vehicles, orders, checker, "装载超出额定载重，", order_ids=moving
        )
    if anomaly_type == "capacity_surge":
        return {
            "action_type": "notify",
            "params": {"vehicle_id": vehicle_id},
            "rationale": f"车辆 {vehicle_id} 装载率接近上限，暂停接受新的插单并通知相关客户",
        }
    if anomaly_type == "insert_order":
        return {
            "action_type": "reroute",
            "params": {"vehicle_id": vehicle_id},
            "rationale": f"车辆 {vehicle_id} 收到临时插单，重新规划配送顺序并重新估算到达时间",
        }
    return {
        "action_type": "notify",
        "params": {"vehicle_id": vehicle_id},
        "rationale": "异常影响范围可控，先行通知客户",
    }


__all__ = ["find_target", "plan_redistribution", "decide_action"]
