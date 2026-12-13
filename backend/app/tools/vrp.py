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

    def solve(
        self,
        start_node: str,
        stops: list[str],
        distance: DistanceFn,
        precedence: dict[str, str] | None = None,
    ) -> list[str]:
        """给出站点访问顺序。

        :param start_node: 起点节点
        :param stops: 待访问站点
        :param distance: 距离查询函数
        :param precedence: 先后约束映射，``{后继槽位: 前驱槽位}``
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
    """贪心插入构造初始解 + 2-opt 局部优化（支持先后约束）。

    先后约束（如"先出库揽收后派送"）在两个阶段都被强制满足：
    贪心插入只尝试满足约束的插入位置，2-opt 会跳过破坏约束的反转。
    """

    name = "greedy_2opt"

    def solve(
        self,
        start_node: str,
        stops: list[str],
        distance: DistanceFn,
        precedence: dict[str, str] | None = None,
    ) -> list[str]:
        """求解访问顺序。

        :param start_node: 起点节点
        :param stops: 待访问站点
        :param distance: 距离查询函数
        :param precedence: 先后约束映射，``{后继槽位: 前驱槽位}``
        :return: 站点访问顺序
        """
        precedence = precedence or {}
        remaining = list(stops)
        sequence: list[str] = []
        while remaining:
            best_index = 0
            best_position = 0
            best_cost = None
            for index, stop in enumerate(remaining):
                for position in range(len(sequence) + 1):
                    if not _insertion_respects_precedence(
                        sequence, position, stop, precedence
                    ):
                        continue
                    before = sequence[position - 1] if position > 0 else start_node
                    after = sequence[position] if position < len(sequence) else start_node
                    cost = distance(before, stop) + distance(stop, after) - distance(before, after)
                    if best_cost is None or cost < best_cost:
                        best_cost = cost
                        best_index = index
                        best_position = position
            if best_cost is None:
                # 所有插入位置都违反先后约束（约束成环）：放弃该站点，
                # 交由调用方的守卫环节暴露为异常，而不是静默产出非法顺序。
                logger.warning("站点 %s 无满足先后约束的插入位置，已跳过", remaining[best_index])
                remaining.pop(best_index)
                continue
            sequence.insert(best_position, remaining.pop(best_index))
        return two_opt(sequence, start_node, distance, precedence)


def _insertion_respects_precedence(
    sequence: list[str], position: int, stop: str, precedence: dict[str, str]
) -> bool:
    """判断把 ``stop`` 插入到 ``sequence`` 的第 ``position`` 位是否满足先后约束。

    需要同时满足两点：
    1. ``stop`` 的前驱（若有）必须已经出现在序列中，且位于插入位置之前；
    2. 以 ``stop`` 为前驱的后继（若有）不能已经出现在插入位置之前。

    :param sequence: 当前已排定的站点序列
    :param position: 插入位置（0 表示插到最前）
    :param stop: 待插入站点
    :param precedence: 先后约束映射，``{后继: 前驱}``
    :return: 是否满足约束
    """
    if not precedence:
        return True

    predecessor = precedence.get(stop)
    if predecessor is not None:
        if predecessor not in sequence:
            # 前驱还没排定，暂不能插入
            return False
        if sequence.index(predecessor) >= position:
            return False

    for successor, pred in precedence.items():
        if pred != stop:
            continue
        if successor in sequence and sequence.index(successor) < position:
            # 后继已经在前面，插入后就会破坏"前在先后"的约束
            return False
    return True


def respects_precedence(sequence: list[str], precedence: dict[str, str]) -> bool:
    """校验整个序列是否满足先后约束。

    :param sequence: 站点序列
    :param precedence: 先后约束映射，``{后继: 前驱}``
    :return: 全部约束是否满足
    """
    if not precedence:
        return True
    position = {stop: index for index, stop in enumerate(sequence)}
    for successor, predecessor in precedence.items():
        if successor not in position or predecessor not in position:
            return False
        if position[successor] < position[predecessor]:
            return False
    return True


def schedule_lateness(
    sequence: list[str],
    start_node: str,
    distance: DistanceFn,
    tw_end_of: dict[str, float],
    speed_kmh: float,
    service_min: float,
    start_hour: float,
) -> tuple[float, int]:
    """按给定顺序推算到达时刻，返回总超时分钟数与超时站点数。

    与 :mod:`app.tools.eta` 使用同一套算术（行驶时间 + 站点作业时长），
    但这里是纯函数、不经过工具注册表，供求解器在搜索过程中反复调用。

    :param sequence: 站点序列
    :param start_node: 起点
    :param distance: 距离查询函数
    :param tw_end_of: 站点 -> 时间窗上限（小时）；取不到或非正数表示该站点不受限
    :param speed_kmh: 配送员速度（km/h）
    :param service_min: 单站点作业时长（分钟）
    :param start_hour: 出班时刻（小时）
    :return: ``(总超时分钟数, 超时站点数)``
    """
    if not sequence or speed_kmh <= 0:
        return 0.0, 0
    cursor = start_hour
    previous = start_node
    total_late = 0.0
    late_count = 0
    for stop in sequence:
        leg = max(0, distance(previous, stop))
        arrival = cursor + leg / speed_kmh
        deadline = tw_end_of.get(stop, 0.0)
        if deadline > 0 and arrival > deadline:
            total_late += (arrival - deadline) * 60.0
            late_count += 1
        cursor = arrival + service_min / 60.0
        previous = stop
    return round(total_late, 3), late_count


def repair_lateness(
    sequence: list[str],
    start_node: str,
    distance: DistanceFn,
    tw_end_of: dict[str, float],
    speed_kmh: float,
    service_min: float,
    start_hour: float,
    precedence: dict[str, str] | None = None,
    max_rounds: int = 6,
) -> list[str]:
    """在保持先后约束的前提下，用局部移动消除超时。

    以「总超时分钟数」为目标做下降式搜索：不断尝试把某个站点移到别的位置，
    只要总超时下降就接受该移动。纯距离最优的 2-opt 不考虑时间窗，
    这一步把时间窗纳入求解，避免产出物理上无法按时送达的路线。

    :param sequence: 初始站点序列
    :param start_node: 起点
    :param distance: 距离查询函数
    :param tw_end_of: 站点 -> 时间窗上限（小时）
    :param speed_kmh: 配送员速度（km/h）
    :param service_min: 单站点作业时长（分钟）
    :param start_hour: 出班时刻（小时）
    :param precedence: 先后约束映射，``{后继: 前驱}``
    :param max_rounds: 最大迭代轮数
    :return: 优化后的站点序列
    """
    precedence = precedence or {}
    if not tw_end_of or speed_kmh <= 0:
        return list(sequence)
    best = list(sequence)
    best_late, _ = schedule_lateness(
        best, start_node, distance, tw_end_of, speed_kmh, service_min, start_hour
    )
    for _ in range(max_rounds):
        improved = False
        for source in range(len(best)):
            for target in range(len(best)):
                if source == target:
                    continue
                candidate = list(best)
                item = candidate.pop(source)
                candidate.insert(target, item)
                if not respects_precedence(candidate, precedence):
                    continue
                late, _ = schedule_lateness(
                    candidate, start_node, distance, tw_end_of, speed_kmh, service_min, start_hour
                )
                if late < best_late - 1e-6:
                    best, best_late = candidate, late
                    improved = True
        if not improved:
            break
    return best


def two_opt(
    sequence: list[str],
    start_node: str,
    distance: DistanceFn,
    precedence: dict[str, str] | None = None,
) -> list[str]:
    """2-opt 局部优化：反转任意区间以缩短回路长度。

    反转会破坏先后约束的候选解会被跳过。

    :param sequence: 站点顺序
    :param start_node: 起点
    :param distance: 距离查询函数
    :param precedence: 先后约束映射，``{后继: 前驱}``
    :return: 优化后的顺序
    """
    precedence = precedence or {}
    best = list(sequence)
    best_length = _tour_length(best, start_node, distance)
    improved = True
    while improved:
        improved = False
        for i in range(len(best) - 1):
            for j in range(i + 1, len(best)):
                candidate = best[:i] + best[i : j + 1][::-1] + best[j + 1 :]
                if not respects_precedence(candidate, precedence):
                    continue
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

    # 先后约束：[{前, 后}] -> {后: 前}
    precedence: dict[str, str] = {}
    for pair in params.precedence_pairs or []:
        if len(pair) == 2 and pair[0] and pair[1]:
            precedence[pair[1]] = pair[0]

    def slot_distance(a: str, b: str) -> int:
        return network.distance(node_of.get(a, a), node_of.get(b, b))

    # 时间窗：只有派送槽位有截止时刻，出库揽收槽位不受限
    tw_end_of: dict[str, float] = {}
    if params.stop_tw_end and len(params.stop_tw_end) == len(slots):
        for slot, deadline in zip(slots, params.stop_tw_end):
            if deadline and deadline > 0:
                tw_end_of[slot] = float(deadline)

    sequence = solver.solve(params.start_node, slots, slot_distance, precedence)

    # 时间窗修复：纯距离最优的 2-opt 不考虑时间窗，这里再做一轮以超时为目标的
    # 局部搜索，把超时降到最低（仍然保持先后约束）。
    late_min_before, late_count_before = schedule_lateness(
        sequence,
        params.start_node,
        slot_distance,
        tw_end_of,
        params.speed_kmh,
        params.service_min,
        params.start_hour,
    )
    sequence = repair_lateness(
        sequence,
        params.start_node,
        slot_distance,
        tw_end_of,
        params.speed_kmh,
        params.service_min,
        params.start_hour,
        precedence,
    )
    late_min_after, late_count_after = schedule_lateness(
        sequence,
        params.start_node,
        slot_distance,
        tw_end_of,
        params.speed_kmh,
        params.service_min,
        params.start_hour,
    )

    return {
        "solver": solver.name,
        "start_node": params.start_node,
        "stops": sequence,
        "total_distance_km": _tour_length(sequence, params.start_node, slot_distance),
        "precedence_violations": sorted(
            f"{pred}->{succ}"
            for succ, pred in precedence.items()
            if succ in sequence
            and pred in sequence
            and sequence.index(succ) < sequence.index(pred)
        ),
        "late_count": late_count_after,
        "max_late_min": round(late_min_after, 1),
        "late_min_before_repair": round(late_min_before, 1),
        "late_count_before_repair": late_count_before,
    }


@tool(
    name="vrp.check_reassign",
    description="校验把若干订单改派给某位配送员是否满足载重与时间窗约束",
    params_model=VrpReassignParams,
)
def check_reassign(params: VrpReassignParams, network=None) -> dict:
    """改派可行性校验工具。

    :param params: 改派参数
    :param network: 可选的配送网络对象，缺省使用全局配送网络
    :return: 可行性与违规原因
    """
    network = network or get_network()
    orders = params.orders
    load = sum(float(order.get("weight_kg", 0.0)) for order in orders)

    stops: list[StopSpec] = []
    for order in orders:
        stops.append(
            StopSpec(
                node=order.get("fulfillment_node", ""),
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
            courier_id=params.courier_id,
            speed_kmh=params.speed_kmh or 30.0,
            start_node=params.start_node,
            stops=stops,
            start_hour=params.start_hour,
        ),
        network=network,
    )

    violations: list[str] = []
    if load > params.capacity_kg:
        violations.append(f"揽收 {load:.0f}kg 超过配送员 {params.courier_id} 额定载重 {params.capacity_kg:.0f}kg")
    late = estimate.get("late_stops") or []
    for item in late:
        violations.append(
            f"订单 {item.get('order_id')} 预计 {item.get('arrival_text')} 到达，超出时间窗 {item.get('late_min')} 分钟"
        )
    return {
        "courier_id": params.courier_id,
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
