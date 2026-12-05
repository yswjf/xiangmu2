"""场景装载：合成数据生成、CSV / JSON 读取与场景装配。

数据生成逻辑集中在这里，命令行脚本与评测脚本共用同一份实现，保证可复现。
"""
from __future__ import annotations

import csv
import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.tools.graph import RoadNetwork

logger = get_logger(__name__)

#: 默认随机种子
DEFAULT_SEED = 42

#: 数据目录
DATA_DIR = Path(settings.data_dir)

#: 数据生成种子
SEED = 42

#: 25 个节点名（互不为子串，便于按名称回填节点 ID）
NODE_NAMES: tuple[str, ...] = (
    "城东物流园", "城西配送中心", "滨江路仓", "高新园仓", "城南中转站",
    "城北中转站", "火车站货场", "机场货运站", "大学城仓", "开发区仓",
    "老城区中转站", "西湖路仓", "人民路仓", "建设路中转站", "望江路仓",
    "江北中转站", "环城西路仓", "光明路中转站", "工业园东仓", "工业园西仓",
    "南山路仓", "北辰路中转站", "沿江大道仓", "青云路中转站", "高铁站货场",
)

#: 作为取货点的仓节点下标
WAREHOUSE_INDEXES: tuple[int, ...] = (0, 2, 3, 4, 8, 9, 11, 12, 14, 18, 19, 20, 22)

#: 客户称谓
CUSTOMER_TITLES: tuple[str, ...] = ("工", "经理", "总", "老板", "主管", "主任")
SURNAMES: tuple[str, ...] = ("王", "李", "张", "刘", "陈", "杨", "黄", "赵", "周", "吴", "徐", "孙")

#: 司机姓名
DRIVERS: tuple[str, ...] = ("张师傅", "李师傅", "王师傅", "刘师傅", "陈师傅", "赵师傅", "周师傅", "吴师傅")

#: 订单口语模板
RAW_TEXT_TEMPLATES: tuple[str, ...] = (
    "{customer}，{pickup}那边有 {weight} 公斤的件，送到 {delivery}，{urgency}{deadline}前送到就行。",
    "{customer}，麻烦从{pickup}拉 {weight} 公斤的货，送至{delivery}，{deadline}之前要到位{urgency_tail}。",
    "{customer}你好，{pickup}的 {weight} 公斤订单，送到{delivery}，不早于{start}，{urgency}{deadline}前送到。",
)


@dataclass
class ScenarioData:
    """一个场景的完整输入。"""

    id: str
    name: str = ""
    kind: str = "normal"
    description: str = ""
    seed: int = DEFAULT_SEED
    orders: list[dict] = field(default_factory=list)
    vehicles: list[dict] = field(default_factory=list)
    network: RoadNetwork | None = None
    anomaly: dict | None = None

    def nodes(self) -> dict[str, dict]:
        """返回节点信息表。

        :return: ``{节点 ID: {id, name, ...}}``
        """
        if self.network is None:
            return {}
        return {
            node_id: {
                "id": node_id,
                "name": node.name,
                "type": node.type,
                "x": node.x,
                "y": node.y,
            }
            for node_id, node in self.network.nodes.items()
        }


# ---------- 生成 ----------


def hour_phrase(hour: float) -> str:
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


def generate_network(rng: random.Random) -> dict:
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
                "x": round(col * 16.0 + rng.uniform(-2.0, 2.0), 2),
                "y": round(row * 16.0 + rng.uniform(-2.0, 2.0), 2),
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

    for index in range(count):
        row, col = divmod(index, 5)
        if col < 4:
            add_edge(index, index + 1)
        if row < 4:
            add_edge(index, index + 5)
    for index in range(count):
        row, col = divmod(index, 5)
        if row < 4 and col < 4 and rng.random() < 0.35:
            add_edge(index, index + 6)
        if row < 4 and col > 0 and rng.random() < 0.25:
            add_edge(index, index + 4)
    for index in range(count):
        if not any(index in key for key in edges):
            add_edge(index, 0)

    edge_list = [
        {"from": nodes[a]["id"], "to": nodes[b]["id"], "distance": weight}
        for (a, b), weight in sorted(edges.items())
    ]
    return {"nodes": nodes, "edges": edge_list}


def generate_orders(rng: random.Random, road: dict, count: int) -> list[dict]:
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
        template = RAW_TEXT_TEMPLATES[index % len(RAW_TEXT_TEMPLATES)]
        raw_text = template.format(
            customer=customer,
            pickup=names[pickup],
            delivery=names[delivery],
            weight=int(weight),
            deadline=hour_phrase(tw_end),
            start=hour_phrase(tw_start),
            urgency="这单加急，" if priority == "urgent" else "",
            urgency_tail="，这单加急" if priority == "urgent" else "",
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


def generate_vehicles(rng: random.Random, road: dict, count: int) -> list[dict]:
    """生成车辆。

    :param rng: 随机数发生器
    :param road: 路网
    :param count: 车辆数量
    :return: 车辆列表
    """
    node_ids = [node["id"] for node in road["nodes"]]
    return [
        {
            "id": f"V{index + 1:02d}",
            "capacity_kg": float(rng.randrange(1000, 3001, 100)),
            "speed_kmh": float(rng.randrange(30, 61)),
            "start_node": rng.choice(node_ids),
            "driver": DRIVERS[index % len(DRIVERS)],
            "status": "idle",
        }
        for index in range(count)
    ]


# ---------- 读取 ----------


def data_path(name: str) -> Path:
    """返回数据目录下的文件路径。

    :param name: 文件名
    :return: 路径
    """
    return Path(settings.data_dir) / name


def load_network_dict(path: str | Path | None = None) -> dict:
    """读取路网字典。

    :param path: 路网文件路径
    :return: 路网字典
    """
    target = Path(path) if path else data_path("road_network.json")
    return json.loads(target.read_text(encoding="utf-8"))


def load_orders_csv(path: str | Path | None = None) -> list[dict]:
    """读取订单 CSV。

    :param path: CSV 路径
    :return: 订单列表
    """
    target = Path(path) if path else data_path("orders.csv")
    with target.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return [
        {
            "id": row["id"],
            "customer": row["customer"],
            "pickup_node": row["pickup_node"],
            "delivery_node": row["delivery_node"],
            "weight_kg": float(row["weight_kg"]),
            "tw_start": float(row["tw_start"]),
            "tw_end": float(row["tw_end"]),
            "priority": row["priority"],
            "raw_text": row["raw_text"],
        }
        for row in rows
    ]


def load_vehicles_csv(path: str | Path | None = None) -> list[dict]:
    """读取车辆 CSV。

    :param path: CSV 路径
    :return: 车辆列表
    """
    target = Path(path) if path else data_path("vehicles.csv")
    with target.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return [
        {
            "id": row["id"],
            "capacity_kg": float(row["capacity_kg"]),
            "speed_kmh": float(row["speed_kmh"]),
            "start_node": row["start_node"],
            "driver": row["driver"],
            "status": row.get("status", "idle"),
        }
        for row in rows
    ]


def load_anomaly_templates(path: str | Path | None = None) -> list[dict]:
    """读取异常模板。

    :param path: JSON 路径
    :return: 模板列表
    """
    target = Path(path) if path else data_path("anomalies.json")
    data = json.loads(target.read_text(encoding="utf-8"))
    return list(data.get("templates", []))


def load_scenarios(path: str | Path | None = None) -> list[dict]:
    """读取评测场景定义。

    :param path: JSON 路径
    :return: 场景列表
    """
    target = Path(path) if path else data_path(settings.eval_scenarios_file)
    data = json.loads(target.read_text(encoding="utf-8"))
    return list(data.get("scenarios", []))


def anomaly_template(anomaly_type: str, templates: list[dict] | None = None) -> dict:
    """按类型取异常模板。

    :param anomaly_type: 异常类型
    :param templates: 模板列表，缺省读取文件
    :return: 模板字典
    """
    items = templates if templates is not None else load_anomaly_templates()
    for item in items:
        if item.get("type") == anomaly_type:
            return item
    return {}


# ---------- 场景装配 ----------


def build_scenario(scenario: dict, network: RoadNetwork | None = None) -> ScenarioData:
    """按场景定义生成数据（固定种子，可复现）。

    :param scenario: 场景定义
    :param network: 可选的路网对象，缺省读取路网文件
    :return: 场景数据
    """
    config = scenario.get("config") or {}
    seed = int(scenario.get("seed", DEFAULT_SEED))
    rng = random.Random(seed)
    net_dict = load_network_dict()
    net = network or RoadNetwork(net_dict)
    orders = generate_orders(rng, net_dict, int(config.get("order_count", 30)))
    vehicles = generate_vehicles(rng, net_dict, int(config.get("vehicle_count", 10)))
    return ScenarioData(
        id=str(scenario.get("id", "S00")),
        name=str(scenario.get("name", "")),
        kind=str(scenario.get("kind", "normal")),
        description=str(scenario.get("description", "")),
        seed=seed,
        orders=orders,
        vehicles=vehicles,
        network=net,
        anomaly=config.get("anomaly"),
    )


def load_default_scenario(network: RoadNetwork | None = None) -> ScenarioData:
    """装载默认演示场景（读取 data/ 下的 CSV）。

    :param network: 可选的路网对象
    :return: 场景数据
    """
    net = network or RoadNetwork(load_network_dict())
    return ScenarioData(
        id="default",
        name="默认演示场景",
        kind="normal",
        description="读取 data/orders.csv 与 data/vehicles.csv 的演示数据",
        seed=DEFAULT_SEED,
        orders=load_orders_csv(),
        vehicles=load_vehicles_csv(),
        network=net,
        anomaly=None,
    )


def scenario_from_payload(payload: dict) -> ScenarioData:
    """按接口请求装配场景。

    :param payload: 请求体（scenario_id / order_count / vehicle_count / anomaly）
    :return: 场景数据
    """
    scenario_id = str(payload.get("scenario_id") or "").strip()
    if scenario_id and scenario_id != "default":
        for item in load_scenarios():
            if item.get("id") == scenario_id:
                merged = dict(item)
                config = dict(merged.get("config") or {})
                # 只有显式传入的正数才覆盖场景默认规模
                overrides = {
                    key: value
                    for key, value in payload.items()
                    if key in {"order_count", "vehicle_count"} and int(value or 0) > 0
                }
                config.update(overrides)
                merged["config"] = config
                if payload.get("anomaly"):
                    merged["config"]["anomaly"] = payload["anomaly"]
                return build_scenario(merged)
    default = load_default_scenario()
    if int(payload.get("order_count") or 0) > 0:
        default.orders = default.orders[: int(payload["order_count"])]
    if int(payload.get("vehicle_count") or 0) > 0:
        default.vehicles = default.vehicles[: int(payload["vehicle_count"])]
    if payload.get("anomaly"):
        default.anomaly = payload["anomaly"]
    return default


def to_payload(value: Any) -> Any:
    """把对象转成可 JSON 化的结构。

    :param value: 任意对象
    :return: 可 JSON 化结构
    """
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, dict):
        return {key: to_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_payload(item) for item in value]
    return value


#: 异常模板定义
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

#: 10 个固定评测场景（5 正常 + 5 异常）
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


__all__ = [
    "ScenarioData",
    "NODE_NAMES",
    "WAREHOUSE_INDEXES",
    "DEFAULT_SEED",
    "DATA_DIR",
    "SEED",
    "ANOMALY_TEMPLATES",
    "SCENARIOS",
    "hour_phrase",
    "generate_network",
    "generate_orders",
    "generate_vehicles",
    "load_network_dict",
    "load_orders_csv",
    "load_vehicles_csv",
    "load_anomaly_templates",
    "load_scenarios",
    "anomaly_template",
    "build_scenario",
    "load_default_scenario",
    "scenario_from_payload",
    "to_payload",
]
