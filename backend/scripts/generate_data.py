"""合成数据生成：配送网络、订单、配送员、异常模板、评测场景。

固定随机种子，生成后不再变动，保证评测数字可复现。

用法::

    python backend/scripts/generate_data.py
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.scenario import (  # noqa: E402  需要先补 sys.path
    ANOMALY_TEMPLATES,
    DATA_DIR,
    HISTORICAL_CASES,
    SCENARIOS,
    SEED,
    generate_network,
    generate_orders,
    generate_couriers,
)


def write_orders(orders: list[dict]) -> None:
    """写出 orders.csv。

    :param orders: 订单列表
    """
    path = DATA_DIR / "orders.csv"
    fields = ["id", "customer", "fulfillment_node", "delivery_node", "weight_kg",
              "tw_start", "tw_end", "priority", "raw_text"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(orders)


def write_couriers(couriers: list[dict]) -> None:
    """写出 couriers.csv。

    :param couriers: 配送员列表
    """
    path = DATA_DIR / "couriers.csv"
    fields = ["id", "capacity_kg", "speed_kmh", "start_node", "courier_name", "status"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(couriers)


def main() -> None:
    """生成全部数据文件。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)

    road = generate_network(rng)
    orders = generate_orders(rng, road, 36)
    couriers = generate_couriers(rng, road, 10)

    (DATA_DIR / "road_network.json").write_text(
        json.dumps(road, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_orders(orders)
    write_couriers(couriers)
    (DATA_DIR / "anomalies.json").write_text(
        json.dumps({"templates": list(ANOMALY_TEMPLATES)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (DATA_DIR / "scenarios.json").write_text(
        json.dumps({"scenarios": list(SCENARIOS)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (DATA_DIR / "historical_cases.json").write_text(
        json.dumps({"cases": list(HISTORICAL_CASES)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"网络节点 {len(road['nodes'])} 个，边 {len(road['edges'])} 条 -> {DATA_DIR / 'road_network.json'}")
    print(f"订单 {len(orders)} 条 -> {DATA_DIR / 'orders.csv'}")
    print(f"配送员 {len(couriers)} 位 -> {DATA_DIR / 'couriers.csv'}")
    print(f"异常模板 {len(ANOMALY_TEMPLATES)} 个 -> {DATA_DIR / 'anomalies.json'}")
    print(f"评测场景 {len(SCENARIOS)} 个 -> {DATA_DIR / 'scenarios.json'}")
    print(f"历史案例 {len(HISTORICAL_CASES)} 条 -> {DATA_DIR / 'historical_cases.json'}")


if __name__ == "__main__":
    main()
