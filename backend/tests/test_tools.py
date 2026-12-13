"""工具层单元测试：验证数值计算的正确性（不依赖数据库与模型）。"""
from __future__ import annotations

import math

from app.schemas.tools import CapacityParams, EtaEstimateParams, GroundingParams, StopSpec
from app.tools import rules as rules_tool
from app.tools import validators
from app.tools.cost import calc_cost
from app.tools.eta import estimate_route, format_hour
from app.tools.graph import RoadNetwork
from app.tools.vrp import (
    GreedyTwoOptSolver,
    repair_lateness,
    schedule_lateness,
    two_opt,
)

#: 用于精确断言的小配送网络：A-B-C-D
SMALL_GRAPH = {
    "nodes": [
        {"id": "A", "name": "甲仓", "x": 0, "y": 0},
        {"id": "B", "name": "乙仓", "x": 10, "y": 0},
        {"id": "C", "name": "丙仓", "x": 20, "y": 0},
        {"id": "D", "name": "丁仓", "x": 25, "y": 0},
    ],
    "edges": [
        {"from": "A", "to": "B", "distance": 10},
        {"from": "B", "to": "C", "distance": 10},
        {"from": "A", "to": "C", "distance": 25},
        {"from": "C", "to": "D", "distance": 5},
    ],
}


# ---------- 配送网络与最短路 ----------


def test_shortest_path_prefers_cheaper_multi_hop_route():
    network = RoadNetwork(SMALL_GRAPH)
    path, distance = network.shortest_path("A", "C")
    assert distance == 20
    assert path == ["A", "B", "C"]


def test_distance_is_symmetric_and_zero_on_self():
    network = RoadNetwork(SMALL_GRAPH)
    assert network.distance("A", "D") == 25
    assert network.distance("D", "A") == 25
    assert network.distance("A", "A") == 0


def test_unknown_node_distance_is_negative():
    network = RoadNetwork(SMALL_GRAPH)
    assert network.distance("A", "ZZ") == -1


def test_distance_matrix_is_symmetric():
    network = RoadNetwork(SMALL_GRAPH)
    matrix = network.distance_matrix(["A", "B", "C", "D"])
    for source in matrix:
        for target in matrix[source]:
            assert matrix[source][target] == matrix[target][source]


def test_real_network_is_connected():
    from app.tools.graph import get_network

    network = get_network()
    assert len(network.nodes) >= 20
    matrix = network.distance_matrix(list(network.nodes))
    for source, row in matrix.items():
        for target, value in row.items():
            assert value >= 0, f"{source}->{target} 不连通"


# ---------- VRP 求解 ----------


def test_greedy_solver_returns_all_stops_once():
    network = RoadNetwork(SMALL_GRAPH)
    solver = GreedyTwoOptSolver()
    stops = ["D", "C", "B"]
    sequence = solver.solve("A", list(stops), network.distance)
    assert sorted(sequence) == sorted(stops)
    assert len(sequence) == len(set(sequence))


def test_two_opt_does_not_change_the_stop_set():
    network = RoadNetwork(SMALL_GRAPH)
    sequence = ["B", "D", "C"]
    optimized = two_opt(sequence, "A", network.distance)
    assert sorted(optimized) == sorted(sequence)


def test_two_opt_shortens_tour_length():
    network = RoadNetwork(SMALL_GRAPH)

    def tour(seq: list[str]) -> int:
        total = network.distance("A", seq[0])
        for i in range(len(seq) - 1):
            total += network.distance(seq[i], seq[i + 1])
        return total + network.distance(seq[-1], "A")

    before = tour(["B", "D", "C"])
    after = tour(two_opt(["B", "D", "C"], "A", network.distance))
    assert after <= before


def test_two_opt_finds_optimal_for_small_instance():
    network = RoadNetwork(SMALL_GRAPH)
    optimized = two_opt(["D", "C", "B"], "A", network.distance)
    # A-B-C-D-A 的总长为 10+10+5+25=50，优于其他排列
    total = network.distance("A", optimized[0])
    for i in range(len(optimized) - 1):
        total += network.distance(optimized[i], optimized[i + 1])
    total += network.distance(optimized[-1], "A")
    assert total == 50


# ---------- ETA ----------


def test_eta_accumulates_distance_speed_and_service_time():
    stops = [
        StopSpec(node="B", order_id="O1", kind="pickup", service_min=10),
        StopSpec(node="C", order_id="O1", kind="delivery", tw_end=20.0, service_min=10),
    ]
    result = estimate_route(
        EtaEstimateParams(
            courier_id="C01",
            speed_kmh=30.0,
            start_node="A",
            stops=stops,
            start_hour=8.0,
        ),
        network=RoadNetwork(SMALL_GRAPH),
    )
    # A->B 10km / 30km/h = 0.3333h -> 8:20
    assert math.isclose(result["stops"][0]["arrival_hour"], 8 + 10 / 30, abs_tol=0.001)
    # B 站服务 10 分钟后再走 10km -> 8:20 + 10 分钟 + 20 分钟 = 8:50
    assert math.isclose(result["stops"][1]["arrival_hour"], 8 + 10 / 30 + 10 / 60 + 10 / 30, abs_tol=0.001)
    assert result["total_distance_km"] == 20
    assert result["late_count"] == 0


def test_eta_flags_late_delivery():
    stops = [
        StopSpec(node="B", order_id="O1", kind="pickup", service_min=10),
        StopSpec(node="C", order_id="O1", kind="delivery", tw_end=8.5, service_min=10),
    ]
    result = estimate_route(
        EtaEstimateParams(
            courier_id="C01",
            speed_kmh=30.0,
            start_node="A",
            stops=stops,
            start_hour=8.0,
        ),
        network=RoadNetwork(SMALL_GRAPH),
    )
    assert result["late_count"] == 1
    assert result["max_late_min"] > 0


def test_format_hour():
    assert format_hour(8.5) == "08:30"
    assert format_hour(14.0) == "14:00"


# ---------- 成本 ----------


def test_cost_breakdown_matches_formula():
    result = calc_cost(distance_km=100.0, duration_h=2.0, load_kg=500.0, anomaly_count=1)
    assert math.isclose(result["distance_cost"], 100.0 * 2.4, rel_tol=1e-9)
    assert math.isclose(result["labor_cost"], 2.0 * 45.0, rel_tol=1e-9)
    assert math.isclose(result["penalty"], 120.0, rel_tol=1e-9)
    assert math.isclose(result["total"], 240.0 + 90.0 + 120.0, rel_tol=1e-9)


# ---------- 校验器 ----------


def test_check_capacity_flags_overload():
    ok = validators.check_capacity(1000.0, 800.0)
    assert ok["ok"] is True
    bad = validators.check_capacity(1000.0, 1200.0)
    assert bad["ok"] is False
    assert "超过上限" in bad["violation"]


def test_check_capacity_respects_buffer():
    result = validators.check_capacity(1000.0, 990.0, buffer_kg=50.0)
    assert result["ok"] is False
    assert result["limit_kg"] == 950.0


def test_check_window_detects_violations():
    stops = [
        {"order_id": "O1", "arrival_hour": 9.0, "tw_end": 8.0},
        {"order_id": "O2", "arrival_hour": 7.0, "tw_end": 8.0},
    ]
    result = validators.check_window(stops, buffer_min=0)
    assert result["ok"] is False
    assert result["violation_count"] == 1
    assert result["violations"][0]["order_id"] == "O1"


def test_check_window_buffer_absorbs_small_delay():
    stops = [{"order_id": "O1", "arrival_hour": 8.1, "tw_end": 8.0}]
    assert validators.check_window(stops, buffer_min=15)["ok"] is True


def test_extract_numbers_ignores_identifiers_dates_and_times():
    text = "配送员 C03 从 N12 出发，2026-12-04 09:30 送达，载重 750 公斤。"
    numbers = validators.extract_numbers(text, ["C03", "N12"])
    assert numbers == [750.0]


def test_grounding_check_accepts_known_values():
    result = validators.grounding_check("本次运输 120 公里，耗时 3 小时。", [120.0, 3.0])
    assert result["ok"] is True
    assert result["checked"] == 2


def test_grounding_check_rejects_fabricated_value():
    result = validators.grounding_check("本次运输 999 公里。", [120.0, 3.0])
    assert result["ok"] is False
    assert result["violations"][0]["value"] == 999.0


def test_grounding_check_tolerates_rounding():
    assert validators.grounding_check("约 12.3 公里", [12.34])["ok"] is True


def test_grounding_check_rejects_near_miss_value():
    # 999 与 1000 相差 1，不能因为"接近"就放行
    assert validators.grounding_check("运载 999 公斤", [1000.0])["ok"] is False
    assert validators.grounding_check("运载 1000 公斤", [1000.0])["ok"] is True


def test_check_identifiers_flags_fake_ids():
    result = validators.check_identifiers("由 C99 负责 N88 的订单", ["C01", "N12"])
    assert result["ok"] is False
    assert "C99" in result["unknown_identifiers"]
    assert "N88" in result["unknown_identifiers"]


def test_check_identifiers_accepts_real_ids():
    result = validators.check_identifiers("由 V01 前往 N12", ["C01", "N12"])
    assert result["ok"] is True


# ---------- 异常规则 ----------


def test_rules_detect_overload():
    events = rules_tool.check_rules(
        {"id": "C01", "capacity_kg": 1000.0, "load_kg": 1300.0}, {}, {}
    )
    assert any(event["type"] == "overload" for event in events)


def test_rules_detect_capacity_surge():
    events = rules_tool.check_rules(
        {"id": "C01", "capacity_kg": 1000.0, "load_kg": 950.0}, {}, {}
    )
    types = [event["type"] for event in events]
    assert "warehouse_surge" in types
    assert "overload" not in types


def test_rules_detect_delay_from_estimate():
    estimate = {"max_late_min": 45.0, "late_stops": [{"order_id": "O1", "late_min": 45.0}]}
    events = rules_tool.check_rules({"id": "C01", "capacity_kg": 1000.0, "load_kg": 100.0}, {}, estimate)
    delay = next(event for event in events if event["type"] == "delivery_delay")
    assert delay["severity"] == "medium"


def test_rules_include_injected_event():
    events = rules_tool.check_rules(
        {"id": "C02", "capacity_kg": 1000.0, "load_kg": 100.0},
        {"order_ids": ["O1"]},
        {},
        {"type": "courier_breakdown", "target": "C02", "params": {}},
    )
    breakdown = next(event for event in events if event["type"] == "courier_breakdown")
    assert breakdown["severity"] == "high"
    assert breakdown["details"]["injected"] is True


# ---------- 工具注册表 ----------


def test_tool_registry_whitelist_and_validation():
    from app.harness.tool_registry import TOOL_REGISTRY
    from app.tools import cost  # noqa: F401  触发注册

    names = TOOL_REGISTRY.names()
    assert "vrp.solve" in names
    assert "validators.check_capacity" in names

    bad = TOOL_REGISTRY.call("not.a.tool", {})
    assert bad.ok is False
    assert "工具不存在" in bad.error

    invalid = TOOL_REGISTRY.call("validators.check_capacity", {"capacity_kg": -5})
    assert invalid.ok is False
    assert "参数校验失败" in invalid.error

    good = TOOL_REGISTRY.call(
        "validators.check_capacity", CapacityParams(courier_id="C01", capacity_kg=1000, load_kg=900).model_dump()
    )
    assert good.ok is True
    assert good.value["ok"] is True


def test_tool_registry_records_calls():
    from app.harness.tool_registry import TOOL_REGISTRY
    from app.tools import cost  # noqa: F401  触发注册

    recorded: list = []
    TOOL_REGISTRY.call(
        "cost.calc",
        {"distance_km": 10, "duration_h": 1, "load_kg": 100},
        recorder=recorded.append,
    )
    assert len(recorded) == 1
    assert recorded[0].name == "cost.calc"
    assert recorded[0].ok is True


# ---------- 历史案例库（向量检索） ----------


def test_hash_embedding_is_deterministic_and_normalized():
    from app.services.embedding import cosine_similarity, hash_embedding

    left = hash_embedding("配送员抛锚需要改派订单")
    right = hash_embedding("配送员抛锚需要改派订单")
    assert left == right
    assert len(left) == 512
    assert math.isclose(cosine_similarity(left, right), 1.0, rel_tol=1e-9)
    assert math.isclose(sum(value * value for value in left), 1.0, rel_tol=1e-6)


def test_hash_embedding_differs_for_different_text():
    from app.services.embedding import cosine_similarity, hash_embedding

    left = hash_embedding("配送员抛锚需要改派订单")
    right = hash_embedding("仓库出库产能见顶需要暂缓加单")
    assert cosine_similarity(left, right) < 0.9


def test_case_search_tool_returns_ranked_similar_cases():
    from app.tools import cases  # noqa: F401  触发注册

    from app.harness.tool_registry import TOOL_REGISTRY

    result = TOOL_REGISTRY.call(
        "case.search", {"query": "配送员半路抛锚", "anomaly_type": "courier_breakdown", "limit": 3}
    )
    assert result.ok is True
    cases = result.value["cases"]
    assert cases
    assert all(item["anomaly_type"] == "courier_breakdown" for item in cases)
    scores = [item["score"] for item in cases]
    assert scores == sorted(scores, reverse=True)


def test_case_search_tool_rejects_bad_params():
    from app.tools import cases  # noqa: F401  触发注册

    from app.harness.tool_registry import TOOL_REGISTRY

    result = TOOL_REGISTRY.call("case.search", {"limit": 99})
    assert result.ok is False
    assert "参数校验失败" in result.error


def test_historical_case_texts_have_no_digits():
    """历史案例标题与摘要不能含数字，否则会破坏报告的数值接地性。"""
    from app.services.scenario import HISTORICAL_CASES

    assert HISTORICAL_CASES
    for item in HISTORICAL_CASES:
        assert not any(char.isdigit() for char in item["title"]), item["title"]
        assert not any(char.isdigit() for char in item["summary"]), item["summary"]


# ---------- 路径求解：先后约束与时间窗 ----------


def test_solver_respects_pickup_before_delivery():
    """求解器必须保证"先出库揽收、后派送"。

    这是本项目曾经存在的真实缺陷：纯按距离插入站点会产出物理上
    无法执行的路线（车还没装货就要签收）。
    """
    network = RoadNetwork(SMALL_GRAPH)
    solver = GreedyTwoOptSolver()
    slots = ["O1:P", "O1:D"]
    precedence = {"O1:D": "O1:P"}
    sequence = solver.solve("A", slots, network.distance, precedence)
    assert sequence.index("O1:P") < sequence.index("O1:D")


def test_solver_respects_precedence_on_random_instances():
    """在真实配送网络与真实场景上，所有订单都必须先出库揽收后派送。"""
    from app.services.scenario import SCENARIOS, build_scenario
    from app.tools.dispatch import assign_orders
    from app.tools.graph import get_network

    network = get_network()
    solver = GreedyTwoOptSolver()
    checked = 0
    for definition in SCENARIOS:
        scenario = build_scenario(definition)
        result = assign_orders(scenario.orders, scenario.couriers, network)
        orders = {str(item["id"]): item for item in scenario.orders}
        for assignment in result["assignments"]:
            couriers = [
                item for item in scenario.couriers if item["id"] == assignment["courier_id"]
            ]
            if not couriers:
                continue
            slots: list[str] = []
            precedence: dict[str, str] = {}
            for order_id in assignment["order_ids"]:
                if order_id not in orders:
                    continue
                slots.append(f"{order_id}:P")
                slots.append(f"{order_id}:D")
                precedence[f"{order_id}:D"] = f"{order_id}:P"
            if not slots:
                continue
            sequence = solver.solve(
                couriers[0]["start_node"], slots, network.distance, precedence
            )
            for order_id in assignment["order_ids"]:
                pickup = f"{order_id}:P"
                delivery = f"{order_id}:D"
                if pickup not in sequence or delivery not in sequence:
                    continue
                checked += 1
                assert sequence.index(pickup) < sequence.index(delivery), (
                    f"{scenario.id} {order_id} 先派送后出库揽收"
                )
    assert checked > 0, "应当至少检查到一组订单对"


def test_schedule_lateness_flags_late_delivery():
    """到达时刻晚于时间窗上限时，应统计为超时。"""
    network = RoadNetwork(SMALL_GRAPH)
    late, count = schedule_lateness(
        ["B", "C"], "A", network.distance, {"C": 8.2}, 30.0, 10.0, 8.0
    )
    assert count == 1
    assert late > 0


def test_repair_lateness_reduces_timeout():
    """时间窗修复应把超时降到更低。"""
    network = RoadNetwork(SMALL_GRAPH)
    # B 站截止 8.5 小时，先去 D 再回 B 必然迟到
    tw_end = {"B": 8.5, "D": 20.0}
    before, _ = schedule_lateness(
        ["D", "B"], "A", network.distance, tw_end, 30.0, 10.0, 8.0
    )
    repaired = repair_lateness(
        ["D", "B"], "A", network.distance, tw_end, 30.0, 10.0, 8.0
    )
    after, _ = schedule_lateness(
        repaired, "A", network.distance, tw_end, 30.0, 10.0, 8.0
    )
    assert after <= before
    assert repaired.index("B") < repaired.index("D")


def test_repair_lateness_keeps_precedence():
    """时间窗修复不得破坏先后约束。"""
    network = RoadNetwork(SMALL_GRAPH)
    slots = ["O1:P", "O1:D", "O2:P", "O2:D"]
    precedence = {"O1:D": "O1:P", "O2:D": "O2:P"}
    repaired = repair_lateness(
        slots,
        "A",
        network.distance,
        {"O1:D": 8.1, "O2:D": 20.0},
        30.0,
        10.0,
        8.0,
        precedence,
    )
    for successor, predecessor in precedence.items():
        assert repaired.index(predecessor) < repaired.index(successor)


def test_ecommerce_node_names_are_all_place_names():
    """全部 25 个网点名都要能被 PLACE_RE 命中。

    地点名守卫靠后缀正则识别"疑似地点名"，如果新语料的节点名不在后缀表里，
    这道守卫会对新数据静默失效（模型编造的地名不再被拦截）。
    """
    from app.services.scenario import NODE_NAMES

    for name in NODE_NAMES:
        assert validators.PLACE_RE.search(name), f"节点名未被 PLACE_RE 命中：{name}"


def test_ecommerce_identifier_pattern():
    """标识符正则要认得出节点 / 配送员 / 订单，且不误伤其它串。"""
    for token in ("N01", "N25", "C01", "C10", "SO-0001", "SO-000036"):
        assert validators.IDENTIFIER_RE.fullmatch(token), f"未识别标识符：{token}"
    for token in ("SOX-0001", "CC01", "N1", "ORD-0001"):
        assert not validators.IDENTIFIER_RE.fullmatch(token), f"误识别标识符：{token}"


def test_generic_places_are_not_flagged():
    """通用场所词不该被地点名守卫当成"编造的地名"。"""
    result = validators.check_identifiers("仓配中心已发货，前置仓在出库", ["N01"])
    assert result["unknown_places"] == [], result


def test_place_guard_does_not_flag_generic_phrases():
    """地点名守卫不能把自然语言里的普通说法当成"编造的地名"。

    真实模型跑出来的复盘文案里，"由于仓配中心已发出"这种句子非常常见；
    早期版本会因为正则截出"由于仓"而把整篇报告判成违规并打回重做。
    """
    known = ["N01", "N14", "城东仓配中心", "阳光花园小区"]
    for text in (
        "由于仓配中心已发出，包裹在途中。",
        "前置仓已出库，配送员正在派送。",
        "仓库备货正常。",
        "由于仓库出库延迟，订单顺延。",
    ):
        result = validators.check_identifiers(text, known)
        assert result["unknown_places"] == [], (text, result["unknown_places"])


def test_place_guard_still_catches_fabricated_neighborhood():
    """通用场所词放行，但不能把编造的小区名也一起放过。

    地点正则会把后缀前面的一串汉字一并吃掉（"送到了绿洲家园"），
    这没关系——要命的是它必须被拦下来，而不是被当成已知节点放过。
    """
    result = validators.check_identifiers("送到了绿洲家园南门", ["N01", "金桂华苑"])
    assert result["unknown_places"], "编造的小区名没有被拦下"
    assert "绿洲家园" in result["unknown_places"][0]
