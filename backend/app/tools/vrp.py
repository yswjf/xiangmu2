"""VRP 路径求解：贪心插入 + 2-opt，求解器可插拔。

当前实现 ``greedy_2opt``；后续接入 OR-Tools 只需实现同样的 ``Solver`` 协议
并注册到 :data:`SOLVERS`，上层 Agent 与评测逻辑不受影响。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from app.core.logging import get_logger
from app.harness.tool_registry import tool
from app.schemas.tools import EtaEstimateParams, StopSpec, VrpReassignParams, VrpSolveParams
from app.tools.eta import estimate_route
from app.tools.graph import get_network

logger = get_logger(__name__)

DistanceFn = Callable[[str, str], int]


class Solver(Protocol):
    """路径求解器协议。"""

    name: str

    def solve(self, start_node: str, stops: list[str], distance: DistanceFn) -> list[str]:
        """给出站点访问顺序。

        :param start_node: 起点节点
        :param stops: 待访问站点
        :param distance: 距离查询函数
        :return: 站点访问顺序
        """
        ...


def _tour_length(sequence: list[str], start_node: str, distance: DistanceFn) -> int:
    """计算回路总长度（起点在两端各出现一次）。

    :param sequence: 中间站点顺序
    :param start_node: 起点
    :param distance: 距离查询函数
    :return: 总长度
    """
    if not sequence:
        return 0
    total = distance(start_node, sequence[0])
    for index in range(len(sequence) - 1):
        total += distance(sequence[index], sequence[index + 1])
    total += distance(sequence[-1], start_node)
    return total


class GreedyTwoOptSolver:
    """贪心插入构造初始解 + 2-opt 局部优化。"""

    name = "greedy_2opt"

    def solve(self, start_node: str, stops: list[str], distance: DistanceFn) -> list[str]:
        """求解访问顺序。

        :param start_node: 起点节点
        :param stops: 待访问站点
        :param distance: 距离查询函数
        :return: 站点访问顺序
        """
        remaining = list(stops)
        sequence: list[str] = []
        while remaining:
            best_index = 0
            best_position = 0
            best_cost = None
            for index, stop in enumerate(remaining):
                for position in range(len(sequence) + 1):
                    before = sequence[position - 1] if position > 0 else start_node
                    after = sequence[position] if position < len(sequence) else start_node
                    cost = distance(before, stop) + distance(stop, after) - distance(before, after)
                    if best_cost is None or cost < best_cost:
                        best_cost = cost
                        best_index = index
                        best_position = position
            sequence.insert(best_position, remaining.pop(best_index))
        return two_opt(sequence, start_node, distance)


def two_opt(sequence: list[str], start_node: str, distance: DistanceFn) -> list[str]:
    """2-opt 局部优化：反转任意区间以缩短回路长度。

    :param sequence: 站点顺序
    :param start_node: 起点
    :param distance: 距离查询函数
    :return: 优化后的顺序
    """
    best = list(sequence)
    best_length = _tour_length(best, start_node, distance)
    improved = True
    while improved:
        improved = False
        for i in range(len(best) - 1):
            for j in range(i + 1, len(best)):
                candidate = best[:i] + best[i : j + 1][::-1] + best[j + 1 :]
                length = _tour_length(candidate, start_node, distance)
                if length < best_length:
                    best, best_length = candidate, length
                    improved = True
    return best


#: 求解器注册表
SOLVERS: dict[str, Solver] = {}


def register_solver(solver: Solver) -> None:
    """注册一个求解器。

    :param solver: 求解器实例
    """
    SOLVERS[solver.name] = solver


def get_solver(name: str | None = None) -> Solver:
    """按名字取求解器。

    :param name: 求解器名，缺省取 ``greedy_2opt``
    :return: 求解器实例
    :raises KeyError: 求解器不存在
    """
    key = name or "greedy_2opt"
    if key not in SOLVERS:
        raise KeyError(f"求解器不存在：{key}（可用：{', '.join(sorted(SOLVERS))}）")
    return SOLVERS[key]


register_solver(GreedyTwoOptSolver())


@tool(
    name="vrp.solve",
    description="为单车规划配送顺序（可插拔求解器，当前为贪心插入 + 2-opt）",
    params_model=VrpSolveParams,
)
def solve(params: VrpSolveParams) -> dict:
    """路径求解工具。

    :param params: 求解参数
    :return: 站点顺序与总里程
    """
    network = get_network()
    solver = get_solver(params.solver)
    slots = list(params.stops)
    node_of: dict[str, str] = {}
    if params.stop_nodes and len(params.stop_nodes) == len(slots):
        node_of = dict(zip(slots, params.stop_nodes))

    def slot_distance(a: str, b: str) -> int:
        return network.distance(node_of.get(a, a), node_of.get(b, b))

    sequence = solver.solve(params.start_node, slots, slot_distance)
    return {
        "solver": solver.name,
        "start_node": params.start_node,
        "stops": sequence,
        "total_distance_km": _tour_length(sequence, params.start_node, slot_distance),
    }


@tool(
    name="vrp.check_reassign",
    description="校验把若干订单改派给某辆车是否满足载重与时间窗约束",
    params_model=VrpReassignParams,
)
def check_reassign(params: VrpReassignParams, network=None) -> dict:
    """改派可行性校验工具。

    :param params: 改派参数
    :param network: 可选的路网对象，缺省使用全局路网
    :return: 可行性与违规原因
    """
    network = network or get_network()
    orders = params.orders
    load = sum(float(order.get("weight_kg", 0.0)) for order in orders)

    stops: list[StopSpec] = []
    for order in orders:
        stops.append(
            StopSpec(
                node=order.get("pickup_node", ""),
                order_id=order.get("id", ""),
                kind="pickup",
                tw_end=0.0,
                service_min=10.0,
            )
        )
        stops.append(
            StopSpec(
                node=order.get("delivery_node", ""),
                order_id=order.get("id", ""),
                kind="delivery",
                tw_end=float(order.get("tw_end", 0.0)),
                service_min=10.0,
            )
        )
    stops = [stop for stop in stops if stop.node]

    estimate = estimate_route(
        EtaEstimateParams(
            vehicle_id=params.vehicle_id,
            speed_kmh=params.speed_kmh or 30.0,
            start_node=params.start_node,
            stops=stops,
            start_hour=params.start_hour,
        ),
        network=network,
    )

    violations: list[str] = []
    if load > params.capacity_kg:
        violations.append(f"装载 {load:.0f}kg 超过车辆 {params.vehicle_id} 额定载重 {params.capacity_kg:.0f}kg")
    late = estimate.get("late_stops") or []
    for item in late:
        violations.append(
            f"订单 {item.get('order_id')} 预计 {item.get('arrival_text')} 到达，超出时间窗 {item.get('late_min')} 分钟"
        )
    return {
        "vehicle_id": params.vehicle_id,
        "feasible": not violations,
        "load_kg": round(load, 1),
        "capacity_kg": params.capacity_kg,
        "order_count": len(orders),
        "total_distance_km": estimate.get("total_distance_km", 0.0),
        "total_duration_h": estimate.get("total_duration_h", 0.0),
        "late_count": estimate.get("late_count", 0),
        "violations": violations,
    }


__all__ = [
    "Solver",
    "GreedyTwoOptSolver",
    "two_opt",
    "SOLVERS",
    "register_solver",
    "get_solver",
    "solve",
    "check_reassign",
]
