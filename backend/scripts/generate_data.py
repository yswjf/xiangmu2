"""合成数据生成：路网、订单、车辆、异常模板、评测场景。

固定随机种子，生成后不再变动，保证评测数字可复现。

用法::

    python backend/scripts/generate_data.py
"""
from __future__ import annotations

import csv
import json
import math
import random
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_DIR / "data"

SEED = 42

#: 25 个节点名（互不为子串，便于按名称回填节点 ID）
NODE_NAMES: tuple[str, ...] = (
    "城东物流园",
    "城西配送中心",
    "滨江路仓",
    "高新园仓",
    "城南中转站",
    "城北中转站",
    "火车站货场",
    "机场货运站",
    "大学城仓",
    "开发区仓",
    "老城区中转站",
    "西湖路仓",
    "人民路仓",
    "建设路中转站",
    "望江路仓",
    "江北中转站",
    "环城西路仓",
    "光明路中转站",
    "工业园东仓",
    "工业园西仓",
    "南山路仓",
    "北辰路中转站",
    "沿江大道仓",
    "青云路中转站",
    "高铁站货场",
)

#: 作为取货点的仓节点下标
WAREHOUSE_INDEXES: tuple[int, ...] = (0, 2, 3, 4, 8, 9, 11, 12, 14, 18, 19, 20, 22)

#: 客户称谓
CUSTOMER_TITLES: tuple[str, ...] = ("工", "经理", "总", "老板", "主管", "主任")
SURNAMES: tuple[str, ...] = ("王", "李", "张", "刘", "陈", "杨", "黄", "赵", "周", "吴", "徐", "孙")

#: 司机姓名
DRIVERS: tuple[str, ...] = ("张师傅", "李师傅", "王师傅", "刘师傅", "陈师傅", "赵师傅", "周师傅", "吴师傅")

RAW_TEXT_TEMPLATES: tuple[str, ...] = (
    "{customer}，{pickup}那边有 {weight} 公斤的件，送到 {delivery}，{deadline}前送到就行。",
    "{customer}，麻烦从{pickup}拉 {weight} 公斤的货，送至{delivery}，{deadline}之前要到位{urgency}。",
    "{customer}你好，{pickup}的 {weight} 公斤订单，送到{delivery}，不早于{start}，{deadline}前送到。",
)


def _hour_phrase(hour: float) -> str:
    """把小时数转成中文时刻短语。

    :param hour: 小时（可含 0.5）
    :return: 例如 ``下午三点`` / ``晚上八点半``
    """
    hour = float(hour)
    whole = int(hour)
    half = (hour - whole) >= 0.5
    if 5.5 <= hour < 11.5:
        period = "上午"
    elif 11.5 <= hour < 13.5:
        period = "中午"
    elif 13.5 <= hour < 18.0:
        period = "下午"
    else:
        period = "晚上"
    if period == "中午":
        number = {0: "十二", 1: "一"}.get(whole % 12, str(whole % 12))
    else:
        number = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六",
                  7: "七", 8: "八", 9: "九", 10: "十", 11: "十一"}.get(whole % 12, str(whole % 12))
    return f"{period}{number}点" + ("半" if half else "")


def build_road_network(rng: random.Random) -> dict:
    """生成连通的无向带权路网。

    :param rng: 随机数发生器
    :return: 路网字典
    """
    count = len(NODE_NAMES)
    nodes: list[dict] = []
    for index, name in enumerate(NODE_NAMES):
        row, col = divmod(index, 5)
        nodes.append(
            {
                "id": f"N{index + 1:02d}",
                "name": name,
                "x": round(col * 22.0 + rng.uniform(-3.0, 3.0), 2),
                "y": round(row * 22.0 + rng.uniform(-3.0, 3.0), 2),
                "type": "warehouse" if index in WAREHOUSE_INDEXES else "point",
            }
        )

    edges: dict[tuple[int, int], int] = {}

    def add_edge(a: int, b: int) -> None:
        if a == b:
            return
        key = (min(a, b), max(a, b))
        if key in edges:
            return
        na, nb = nodes[a], nodes[b]
        weight = max(1, int(round(math.hypot(na["x"] - nb["x"], na["y"] - nb["y"]))))
        edges[key] = weight

    # 网格相邻边
    for index in range(count):
        row, col = divmod(index, 5)
        if col < 4:
            add_edge(index, index + 1)
        if row < 4:
            add_edge(index, index + 5)
    # 少量对角线与长边，丰富路径选择
    for index in range(count):
        row, col = divmod(index, 5)
        if row < 4 and col < 4 and rng.random() < 0.35:
            add_edge(index, index + 6)
        if row < 4 and col > 0 and rng.random() < 0.25:
            add_edge(index, index + 4)
    # 兜底：补齐所有孤立节点，保证连通
    for index in range(count):
        if not any(index in key for key in edges):
            add_edge(index, 0)

    edge_list = [
        {"from": nodes[a]["id"], "to": nodes[b]["id"], "distance": weight}
        for (a, b), weight in sorted(edges.items())
    ]
    return {"nodes": nodes, "edges": edge_list}


def build_orders(rng: random.Random, road: dict, count: int) -> list[dict]:
    """生成订单（含口语化 raw_text）。

    :param rng: 随机数发生器
    :param road: 路网
    :param count: 订单数量
    :return: 订单列表
    """
    names = {node["id"]: node["name"] for node in road["nodes"]}
    node_ids = list(names)
    warehouses = [node["id"] for node in road["nodes"] if node["type"] == "warehouse"]
    orders: list[dict] = []
    for index in range(count):
        pickup = rng.choice(warehouses)
        delivery = rng.choice(node_ids)
        while delivery == pickup:
            delivery = rng.choice(node_ids)
        weight = float(rng.randrange(50, 801, 10))
        tw_start = float(rng.randrange(8, 13))
        tw_end = min(22.0, tw_start + float(rng.randrange(5, 10)))
        priority = "urgent" if rng.random() < 0.22 else "normal"
        customer = rng.choice(SURNAMES) + rng.choice(CUSTOMER_TITLES)
        deadline = _hour_phrase(tw_end)
        start = _hour_phrase(tw_start)
        urgency = "，这单加急" if priority == "urgent" else ""
        template = RAW_TEXT_TEMPLATES[index % len(RAW_TEXT_TEMPLATES)]
        raw_text = template.format(
            customer=customer,
            pickup=names[pickup],
            delivery=names[delivery],
            weight=int(weight),
            deadline=deadline,
            start=start,
            urgency=urgency,
        )
        orders.append(
            {
                "id": f"ORD-{index + 1:04d}",
                "customer": customer,
                "pickup_node": pickup,
                "delivery_node": delivery,
                "weight_kg": weight,
                "tw_start": tw_start,
                "tw_end": tw_end,
                "priority": priority,
                "raw_text": raw_text,
            }
        )
    return orders


def build_vehicles(rng: random.Random, road: dict, count: int) -> list[dict]:
    """生成车辆。

    :param rng: 随机数发生器
    :param road: 路网
    :param count: 车辆数量
    :return: 车辆列表
    """
    node_ids = [node["id"] for node in road["nodes"]]
    vehicles: list[dict] = []
    for index in range(count):
        vehicles.append(
            {
                "id": f"V{index + 1:02d}",
                "capacity_kg": float(rng.randrange(1000, 3001, 100)),
                "speed_kmh": float(rng.randrange(30, 61)),
                "start_node": rng.choice(node_ids),
                "driver": DRIVERS[index % len(DRIVERS)],
                "status": "idle",
            }
        )
    return vehicles


ANOMALY_TEMPLATES: tuple[dict, ...] = (
    {
        "type": "delay",
        "name": "配送延误",
        "severity": "medium",
        "description": "车辆实际到达时间超出订单时间窗，需要改派或通知客户。",
        "thresholds": {"delay_min": 20},
        "suggested_actions": ["notify", "reassign"],
        "default_rationale": "到达时间已超出时间窗，先通知客户并评估改派可行性。",
    },
    {
        "type": "vehicle_breakdown",
        "name": "车辆故障",
        "severity": "high",
        "description": "车辆中途抛锚，剩余订单需要重新分配。",
        "thresholds": {"affected_orders_min": 1},
        "suggested_actions": ["reassign", "escalate"],
        "default_rationale": "车辆无法继续执行，需把未完成订单改派给其他车辆。",
    },
    {
        "type": "overload",
        "name": "装载超载",
        "severity": "high",
        "description": "分配给车辆的货物总重超过车辆额定载重，属于硬约束违规。",
        "thresholds": {"ratio": 1.0},
        "suggested_actions": ["reassign", "split"],
        "default_rationale": "装载超出额定载重，必须拆单或改派。",
    },
    {
        "type": "capacity_surge",
        "name": "仓库爆仓",
        "severity": "medium",
        "description": "车辆装载率接近上限，继续插单将直接超载。",
        "thresholds": {"ratio": 0.9},
        "suggested_actions": ["split", "notify"],
        "default_rationale": "装载率接近上限，插单需拆单或延后处理。",
    },
    {
        "type": "insert_order",
        "name": "临时插单",
        "severity": "low",
        "description": "调度过程中新增订单，需要插入现有路线。",
        "thresholds": {"max_insert": 3},
        "suggested_actions": ["reroute", "notify"],
        "default_rationale": "新增订单可插入现有路线，需重算 ETA 与成本。",
    },
)

SCENARIOS: tuple[dict, ...] = (
    {"id": "S01", "name": "常规早班调度", "kind": "normal", "seed": 1001,
     "description": "24 单 8 车，无异常，验证解析与派单主链路。",
     "config": {"order_count": 24, "vehicle_count": 8, "anomaly": None}},
    {"id": "S02", "name": "常规午班调度", "kind": "normal", "seed": 1002,
     "description": "30 单 9 车，无异常，验证路径与成本核算。",
     "config": {"order_count": 30, "vehicle_count": 9, "anomaly": None}},
    {"id": "S03", "name": "常规全班调度", "kind": "normal", "seed": 1003,
     "description": "36 单 10 车，无异常，验证规模上限下的步数与耗时。",
     "config": {"order_count": 36, "vehicle_count": 10, "anomaly": None}},
    {"id": "S04", "name": "小规模急单", "kind": "normal", "seed": 1004,
     "description": "20 单 8 车，高比例加急单，验证优先级处理。",
     "config": {"order_count": 20, "vehicle_count": 8, "anomaly": None}},
    {"id": "S05", "name": "宽时间窗调度", "kind": "normal", "seed": 1005,
     "description": "28 单 10 车，时间窗宽松，验证时间窗守卫不误报。",
     "config": {"order_count": 28, "vehicle_count": 10, "anomaly": None}},
    {"id": "S06", "name": "配送延误处置", "kind": "anomaly", "seed": 2001,
     "description": "注入配送延误，验证通知与改派决策。",
     "config": {"order_count": 30, "vehicle_count": 9,
                "anomaly": {"type": "delay", "target": "V01", "params": {"delay_min": 45}}}},
    {"id": "S07", "name": "车辆故障处置", "kind": "anomaly", "seed": 2002,
     "description": "注入车辆故障，验证人工审批与动态重规划。",
     "config": {"order_count": 30, "vehicle_count": 9,
                "anomaly": {"type": "vehicle_breakdown", "target": "V02", "params": {}}}},
    {"id": "S08", "name": "装载超载处置", "kind": "anomaly", "seed": 2003,
     "description": "注入超载，验证载重守卫拦截与拆单/改派。",
     "config": {"order_count": 32, "vehicle_count": 8,
                "anomaly": {"type": "overload", "target": "V03", "params": {"extra_kg": 600}}}},
    {"id": "S09", "name": "仓库爆仓处置", "kind": "anomaly", "seed": 2004,
     "description": "注入爆仓，验证装载率守卫与拆单决策。",
     "config": {"order_count": 34, "vehicle_count": 8,
                "anomaly": {"type": "capacity_surge", "target": "V04", "params": {"ratio": 0.95}}}},
    {"id": "S10", "name": "临时插单处置", "kind": "anomaly", "seed": 2005,
     "description": "注入临时插单，验证路线插入与重新估算。",
     "config": {"order_count": 28, "vehicle_count": 9,
                "anomaly": {"type": "insert_order", "target": "V05", "params": {"order_count": 1}}}},
)


def write_orders(orders: list[dict]) -> None:
    """写出 orders.csv。

    :param orders: 订单列表
    """
    path = DATA_DIR / "orders.csv"
    fields = ["id", "customer", "pickup_node", "delivery_node", "weight_kg",
              "tw_start", "tw_end", "priority", "raw_text"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(orders)


def write_vehicles(vehicles: list[dict]) -> None:
    """写出 vehicles.csv。

    :param vehicles: 车辆列表
    """
    path = DATA_DIR / "vehicles.csv"
    fields = ["id", "capacity_kg", "speed_kmh", "start_node", "driver", "status"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(vehicles)


def main() -> None:
    """生成全部数据文件。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)

    road = build_road_network(rng)
    orders = build_orders(rng, road, 36)
    vehicles = build_vehicles(rng, road, 10)

    (DATA_DIR / "road_network.json").write_text(
        json.dumps(road, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_orders(orders)
    write_vehicles(vehicles)
    (DATA_DIR / "anomalies.json").write_text(
        json.dumps({"templates": list(ANOMALY_TEMPLATES)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (DATA_DIR / "scenarios.json").write_text(
        json.dumps({"scenarios": list(SCENARIOS)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"路网节点 {len(road['nodes'])} 个，边 {len(road['edges'])} 条 -> {DATA_DIR / 'road_network.json'}")
    print(f"订单 {len(orders)} 条 -> {DATA_DIR / 'orders.csv'}")
    print(f"车辆 {len(vehicles)} 辆 -> {DATA_DIR / 'vehicles.csv'}")
    print(f"异常模板 {len(ANOMALY_TEMPLATES)} 个 -> {DATA_DIR / 'anomalies.json'}")
    print(f"评测场景 {len(SCENARIOS)} 个 -> {DATA_DIR / 'scenarios.json'}")


if __name__ == "__main__":
    main()
