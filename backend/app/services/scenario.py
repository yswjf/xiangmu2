"""场景揽收：合成数据生成、CSV / JSON 读取与场景装配。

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
#: 前 13 个是发货仓 / 前置仓（可出库），后 12 个是收货小区（末端派送点）
NODE_NAMES: tuple[str, ...] = (
    "城东仓配中心", "城西仓配中心", "滨江路前置仓", "高新园前置仓", "城南前置仓",
    "城北前置仓", "大学城前置仓", "开发区前置仓", "老城区前置仓", "西湖路前置仓",
    "人民路前置仓", "建设路前置仓", "望江路前置仓",
    "阳光花园小区", "碧水云天花园", "翠湖新村", "金桂华苑", "锦绣家园",
    "青禾公寓", "星河湾小区", "万象家园", "幸福里小区", "长安雅苑",
    "枫林花园", "蓝湾新村",
)

#: 作为发货仓（可出库）的节点下标
WAREHOUSE_INDEXES: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)

#: 买家称谓
CUSTOMER_TITLES: tuple[str, ...] = ("女士", "先生", "小姐", "老师", "同学")
SURNAMES: tuple[str, ...] = ("王", "李", "张", "刘", "陈", "杨", "黄", "赵", "周", "吴", "徐", "孙")

#: 配送员姓名
COURIERS: tuple[str, ...] = ("张伟", "李娜", "王强", "刘洋", "陈磊", "赵敏", "周涛", "吴静", "徐勇", "孙鹏")

#: 买家留言模板（口语化，用于检验订单解析 Agent）
RAW_TEXT_TEMPLATES: tuple[str, ...] = (
    "{customer}，{pickup}那边有 {weight} 公斤的件，送到 {delivery}，{urgency}{deadline}前送到就行。",
    "{customer}，麻烦从{pickup}出库 {weight} 公斤的货，送至{delivery}，{deadline}之前要送达{urgency_tail}。",
    "{customer}你好，{pickup}的 {weight} 公斤订单，配送到{delivery}，不早于{start}，{urgency}{deadline}前送达。",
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
    couriers: list[dict] = field(default_factory=list)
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
    """生成连通的无向带权配送网络。

    :param rng: 随机数发生器
    :return: 配送网络字典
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
    :param road: 配送网络
    :param count: 订单数量
    :return: 订单列表
    """
    names = {node["id"]: node["name"] for node in road["nodes"]}
    node_ids = list(names)
    warehouses = [node["id"] for node in road["nodes"] if node["type"] == "warehouse"]
    # 末端派送点：收货小区（与发货仓互斥，保证"先出库后派送"的两端一定不同）
    points = [node["id"] for node in road["nodes"] if node["type"] != "warehouse"]
    orders: list[dict] = []
    for index in range(count):
        pickup = rng.choice(warehouses)
        delivery = rng.choice(points)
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
                "id": f"SO-{index + 1:04d}",
                "customer": customer,
                "fulfillment_node": pickup,
                "delivery_node": delivery,
                "weight_kg": weight,
                "tw_start": tw_start,
                "tw_end": tw_end,
                "priority": priority,
                "raw_text": raw_text,
            }
        )
    return orders


def generate_couriers(rng: random.Random, road: dict, count: int) -> list[dict]:
    """生成配送员。

    :param rng: 随机数发生器
    :param road: 配送网络
    :param count: 配送员数量
    :return: 配送员列表
    """
    node_ids = [node["id"] for node in road["nodes"]]
    return [
        {
            "id": f"C{index + 1:02d}",
            "capacity_kg": float(rng.randrange(1000, 3001, 100)),
            "speed_kmh": float(rng.randrange(30, 61)),
            "start_node": rng.choice(node_ids),
            "courier_name": COURIERS[index % len(COURIERS)],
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
    """读取配送网络字典。

    :param path: 配送网络文件路径
    :return: 配送网络字典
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
            "fulfillment_node": row["fulfillment_node"],
            "delivery_node": row["delivery_node"],
            "weight_kg": float(row["weight_kg"]),
            "tw_start": float(row["tw_start"]),
            "tw_end": float(row["tw_end"]),
            "priority": row["priority"],
            "raw_text": row["raw_text"],
        }
        for row in rows
    ]


def load_couriers_csv(path: str | Path | None = None) -> list[dict]:
    """读取配送员 CSV。

    :param path: CSV 路径
    :return: 配送员列表
    """
    target = Path(path) if path else data_path("couriers.csv")
    with target.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return [
        {
            "id": row["id"],
            "capacity_kg": float(row["capacity_kg"]),
            "speed_kmh": float(row["speed_kmh"]),
            "start_node": row["start_node"],
            "courier_name": row["courier_name"],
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
    :param network: 可选的配送网络对象，缺省读取配送网络文件
    :return: 场景数据
    """
    config = scenario.get("config") or {}
    seed = int(scenario.get("seed", DEFAULT_SEED))
    rng = random.Random(seed)
    net_dict = load_network_dict()
    net = network or RoadNetwork(net_dict)
    orders = generate_orders(rng, net_dict, int(config.get("order_count", 30)))
    couriers = generate_couriers(rng, net_dict, int(config.get("courier_count", 10)))
    return ScenarioData(
        id=str(scenario.get("id", "S00")),
        name=str(scenario.get("name", "")),
        kind=str(scenario.get("kind", "normal")),
        description=str(scenario.get("description", "")),
        seed=seed,
        orders=orders,
        couriers=couriers,
        network=net,
        anomaly=config.get("anomaly"),
    )


def load_default_scenario(network: RoadNetwork | None = None) -> ScenarioData:
    """揽收默认演示场景（读取 data/ 下的 CSV）。

    :param network: 可选的配送网络对象
    :return: 场景数据
    """
    net = network or RoadNetwork(load_network_dict())
    return ScenarioData(
        id="default",
        name="默认演示场景",
        kind="normal",
        description="读取 data/orders.csv 与 data/couriers.csv 的演示数据",
        seed=DEFAULT_SEED,
        orders=load_orders_csv(),
        couriers=load_couriers_csv(),
        network=net,
        anomaly=None,
    )


def scenario_from_payload(payload: dict) -> ScenarioData:
    """按接口请求装配场景。

    :param payload: 请求体（scenario_id / order_count / courier_count / anomaly）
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
                    if key in {"order_count", "courier_count"} and int(value or 0) > 0
                }
                config.update(overrides)
                merged["config"] = config
                if payload.get("anomaly"):
                    merged["config"]["anomaly"] = payload["anomaly"]
                return build_scenario(merged)
    default = load_default_scenario()
    if int(payload.get("order_count") or 0) > 0:
        default.orders = default.orders[: int(payload["order_count"])]
    if int(payload.get("courier_count") or 0) > 0:
        default.couriers = default.couriers[: int(payload["courier_count"])]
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


#: 历史异常案例（用于向量检索复用；标题与摘要中不出现数字，避免影响数值接地校验）
HISTORICAL_CASES: tuple[dict, ...] = (
    {
        "id": "HC-001",
        "title": "晚高峰核心商圈拥堵导致整段派送超时",
        "anomaly_type": "delivery_delay",
        "summary": "晚高峰商圈道路拥堵，配送员集中晚到，买家投诉集中；处置做法是先通知买家并把临近时效的订单改派到外围线路。",
        "content": "晚高峰商圈道路拥堵，配送员集中晚到。调度侧先把临近时效的订单识别出来，改派给起终点在外围的配送员，其余订单按原路线继续并主动告知买家新的送达时间。事后复盘发现该时段需要预留更多缓冲。",
        "action": "notify + reassign",
        "occurred_at": "2026-03-11",
    },
    {
        "id": "HC-002",
        "title": "前置仓出库延迟引发的连锁超时",
        "anomaly_type": "delivery_delay",
        "summary": "上游前置仓出库延迟，配送员到仓后空跑等待；处置做法是让配送员跳过该发货点，直接处理后续可取订单。",
        "content": "前置仓出库延迟导致配送员到场等待。调度侧把该发货点标记为暂缓，先派单执行后续可以自提的订单，延迟订单转由下一班次承接，并同步给买家新的时间预期。",
        "action": "reroute + notify",
        "occurred_at": "2026-05-06",
    },
    {
        "id": "HC-003",
        "title": "恶劣天气导致区域性配送延迟",
        "anomaly_type": "delivery_delay",
        "summary": "降雨导致道路通行速度下降，多条线路同时变慢；处置做法是统一延长时效承诺并优先保障加急订单。",
        "content": "降雨导致区域配送整体变慢。调度侧按订单优先级重新排序，把加急订单集中到受影响较小的线路上，其余订单统一顺延承诺时间并提前通知买家，避免逐单临时改派造成混乱。",
        "action": "notify",
        "occurred_at": "2026-06-21",
    },
    {
        "id": "HC-004",
        "title": "配送员半路抛锚导致订单滞留",
        "anomaly_type": "courier_breakdown",
        "summary": "配送途中配送员抛锚，未完成订单滞留车上；处置做法是就近调度同线路配送员接管，并把交接情况同步给买家。",
        "content": "配送途中配送员抛锚，未完成订单全部滞留。调度侧按未完成订单的发货仓与收货点重新聚类，优先选择同方向且有余量的配送员接管，完成后向买家说明新的承运人员与到达时间。",
        "action": "reassign",
        "occurred_at": "2026-04-02",
    },
    {
        "id": "HC-005",
        "title": "配送电动车故障无法继续派送",
        "anomaly_type": "courier_breakdown",
        "summary": "配送电动车故障停在路边；处置做法是先保障已揽收订单的交付，再安排就近配送员接驳剩余订单。",
        "content": "配送电动车故障无法继续派送。调度侧先把已揽收的订单转给就近的配送员，保证先完成交付；未揽收的订单顺延到下一班次，并同步客服准备统一话术。",
        "action": "reassign + notify",
        "occurred_at": "2026-07-19",
    },
    {
        "id": "HC-006",
        "title": "揽收重量超限被仓配中心拦截",
        "anomaly_type": "overload",
        "summary": "配送员揽收超限被仓配中心拦截；处置做法是把超限订单拆出改派，并重新核算受影响配送员的载重。",
        "content": "配送员揽收超限被仓配中心拦截，无法出场。调度侧把超出部分订单拆出，优先改派给载重余量充足的配送员，并重新核算所有受影响配送员的载重与路线，确保不再出现连锁超限。",
        "action": "split + reassign",
        "occurred_at": "2026-02-27",
    },
    {
        "id": "HC-007",
        "title": "临时追加大件商品导致揽收失衡",
        "anomaly_type": "overload",
        "summary": "临时追加的大件商品让某位配送员的揽收失衡；处置做法是把大件订单单独拆出并安排专门配送员。",
        "content": "临时追加的大件商品让某位配送员的揽收失衡。调度侧把大件订单单独拆出，安排载重余量最大的配送员单独承运，其余订单保持原计划，避免因为一个大件打乱整条线路。",
        "action": "split",
        "occurred_at": "2026-08-14",
    },
    {
        "id": "HC-008",
        "title": "出库高峰导致多单揽收逼近上限",
        "anomaly_type": "warehouse_surge",
        "summary": "出库高峰多位配送员的揽收逼近上限；处置做法是暂缓加单并把订单引到下一班次。",
        "content": "出库高峰导致多位配送员的揽收逼近上限，继续装车就会超限。调度侧暂缓接收加单，把新订单引到下一班次，同时向买家说明排期变化，避免现场临时加塞造成超载。",
        "action": "notify",
        "occurred_at": "2026-09-03",
    },
    {
        "id": "HC-009",
        "title": "大促期间出库产能见顶需要分流",
        "anomaly_type": "warehouse_surge",
        "summary": "大促期间出库产能见顶；处置做法是把临近区域的订单分流给其它仓的配送团队。",
        "content": "大促期间出库产能见顶，发货能力接近上限。调度侧把临近区域的订单分流给其它仓的配送团队，用运力换时效，同时与仓库约定分流出库节奏，避免配送员到场后空等。",
        "action": "split + notify",
        "occurred_at": "2026-11-05",
    },
    {
        "id": "HC-010",
        "title": "直播间临时追加订单需要插入路线",
        "anomaly_type": "rush_order",
        "summary": "直播间临时追加订单要求当日送达；处置做法是插入到同线路配送员并重算到达时间。",
        "content": "直播间临时追加订单要求当日送达。调度侧把该订单插入同线路配送员的路线中，重新计算沿途到达时间并向商家确认；如果插入后会导致原订单超时，则改为次日配送并说明原因。",
        "action": "reroute",
        "occurred_at": "2026-03-28",
    },
    {
        "id": "HC-011",
        "title": "临时加单与既有订单时效窗冲突",
        "anomaly_type": "rush_order",
        "summary": "加单与既有订单的时效窗冲突；处置做法是拆出加单独立配送，保证原承诺不受影响。",
        "content": "临时加单与既有订单的时效窗发生冲突。调度侧把加单拆出来交给有余量的配送员独立配送，保持原有订单的承诺不变，并分别通知两个买家新的安排。",
        "action": "split + notify",
        "occurred_at": "2026-10-09",
    },
    {
        "id": "HC-012",
        "title": "极端天气统一取消派送并统一改期",
        "anomaly_type": "rush_order",
        "summary": "极端天气导致无法派送；处置做法是统一取消并统一改期，不做零散改派。",
        "content": "极端天气导致道路无法通行，继续零散改派只会增加风险。调度侧统一取消当日派送并统一改期到天气好转后的首个班次，向买家说明原因并提供改期选项。",
        "action": "escalate + notify",
        "occurred_at": "2026-12-01",
    },
)

#: 异常模板定义
ANOMALY_TEMPLATES: tuple[dict, ...] = (
    {
        "type": "delivery_delay",
        "name": "配送超时",
        "severity": "medium",
        "description": "预计送达时间超出订单承诺时效，需要改派或通知买家。",
        "thresholds": {"delay_min": 20},
        "suggested_actions": ["notify", "reassign"],
        "default_rationale": "到达时间已超出承诺时效，先通知买家并评估改派可行性。",
    },
    {
        "type": "courier_breakdown",
        "name": "配送员运力中断",
        "severity": "high",
        "description": "配送员途中配送员故障或临时缺勤，剩余订单需要重新分配。",
        "thresholds": {"affected_orders_min": 1},
        "suggested_actions": ["reassign", "escalate"],
        "default_rationale": "运力无法继续执行，需把未完成订单改派给其他配送员。",
    },
    {
        "type": "overload",
        "name": "揽收超载",
        "severity": "high",
        "description": "分配给配送员的包裹总重超过额定载重，属于硬约束违规。",
        "thresholds": {"ratio": 1.0},
        "suggested_actions": ["reassign", "split"],
        "default_rationale": "揽收量超出额定载重，必须拆单或改派。",
    },
    {
        "type": "warehouse_surge",
        "name": "出库产能见顶",
        "severity": "medium",
        "description": "配送员揽收率接近上限，继续加单将直接超载。",
        "thresholds": {"ratio": 0.9},
        "suggested_actions": ["split", "notify"],
        "default_rationale": "揽收率接近上限，加单需拆单或延后处理。",
    },
    {
        "type": "rush_order",
        "name": "大促临时加单",
        "severity": "low",
        "description": "履约过程中新增订单，需要插入现有配送路线。",
        "thresholds": {"max_insert": 3},
        "suggested_actions": ["reroute", "notify"],
        "default_rationale": "新增订单可插入现有路线，需重算 ETA 与成本。",
    },
)

#: 10 个固定评测场景（5 正常 + 5 异常）
SCENARIOS: tuple[dict, ...] = (
    {"id": "S01", "name": "日常早班波次", "kind": "normal", "seed": 1001,
     "description": "24 单 8 配送员，无异常，验证解析与派单主链路。",
     "config": {"order_count": 24, "courier_count": 8, "anomaly": None}},
    {"id": "S02", "name": "日常午班波次", "kind": "normal", "seed": 1002,
     "description": "30 单 9 配送员，无异常，验证路线与成本核算。",
     "config": {"order_count": 30, "courier_count": 9, "anomaly": None}},
    {"id": "S03", "name": "日常全班波次", "kind": "normal", "seed": 1003,
     "description": "36 单 10 配送员，无异常，验证规模上限下的步数与耗时。",
     "config": {"order_count": 36, "courier_count": 10, "anomaly": None}},
    {"id": "S04", "name": "小规模加急单", "kind": "normal", "seed": 1004,
     "description": "20 单 8 配送员，高比例加急单，验证优先级处理。",
     "config": {"order_count": 20, "courier_count": 8, "anomaly": None}},
    {"id": "S05", "name": "宽时效波次", "kind": "normal", "seed": 1005,
     "description": "28 单 10 配送员，承诺时效宽松，验证时效守卫不误报。",
     "config": {"order_count": 28, "courier_count": 10, "anomaly": None}},
    {"id": "S06", "name": "配送超时补救", "kind": "anomaly", "seed": 2001,
     "description": "注入配送超时，验证通知与改派决策。",
     "config": {"order_count": 30, "courier_count": 9,
                "anomaly": {"type": "delivery_delay", "target": "C01", "params": {"delay_min": 45}}}},
    {"id": "S07", "name": "配送员运力中断处置", "kind": "anomaly", "seed": 2002,
     "description": "注入配送员运力中断，验证人工审批与动态重规划。",
     "config": {"order_count": 30, "courier_count": 9,
                "anomaly": {"type": "courier_breakdown", "target": "C02", "params": {}}}},
    {"id": "S08", "name": "揽收超载处置", "kind": "anomaly", "seed": 2003,
     "description": "注入揽收超载，验证载重守卫拦截与拆单/改派。",
     "config": {"order_count": 32, "courier_count": 8,
                "anomaly": {"type": "overload", "target": "C03", "params": {"extra_kg": 600}}}},
    {"id": "S09", "name": "大促出库产能见顶处置", "kind": "anomaly", "seed": 2004,
     "description": "注入出库产能见顶，验证揽收率守卫与拆单决策。",
     "config": {"order_count": 34, "courier_count": 8,
                "anomaly": {"type": "warehouse_surge", "target": "C04", "params": {"ratio": 0.95}}}},
    {"id": "S10", "name": "大促临时加单处置", "kind": "anomaly", "seed": 2005,
     "description": "注入大促临时加单，验证路线插入与重新估算。",
     "config": {"order_count": 28, "courier_count": 9,
                "anomaly": {"type": "rush_order", "target": "C05", "params": {"order_count": 1}}}},
)


__all__ = [
    "ScenarioData",
    "NODE_NAMES",
    "WAREHOUSE_INDEXES",
    "DEFAULT_SEED",
    "DATA_DIR",
    "SEED",
    "ANOMALY_TEMPLATES",
    "HISTORICAL_CASES",
    "SCENARIOS",
    "hour_phrase",
    "generate_network",
    "generate_orders",
    "generate_couriers",
    "load_network_dict",
    "load_orders_csv",
    "load_couriers_csv",
    "load_anomaly_templates",
    "load_scenarios",
    "anomaly_template",
    "build_scenario",
    "load_default_scenario",
    "scenario_from_payload",
    "to_payload",
]
