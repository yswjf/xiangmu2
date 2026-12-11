"""把场景数据写入 SQLite（订单 / 配送员 / 场景定义）。

用法::

    python backend/scripts/seed.py                 # 默认演示场景
    python backend/scripts/seed.py --scenario S07 # 指定场景
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.db import init_db, session_factory  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.models import Order, Scenario, Courier  # noqa: E402
from app.services.scenario import (  # noqa: E402
    build_scenario,
    load_default_scenario,
    load_scenarios,
)


def main() -> None:
    """揽收场景数据。"""
    parser = argparse.ArgumentParser(description="写入场景数据")
    parser.add_argument("--scenario", default="default", help="场景 ID")
    args = parser.parse_args()

    setup_logging()
    init_db()

    if args.scenario == "default":
        data = load_default_scenario()
    else:
        item = next((x for x in load_scenarios() if str(x.get("id")) == args.scenario), None)
        data = build_scenario(item) if item else load_default_scenario()

    with session_factory() as session:
        for order in data.orders:
            session.merge(
                Order(
                    id=f"seed-{order['id']}",
                    run_id="",
                    customer=order["customer"],
                    fulfillment_node=order["fulfillment_node"],
                    delivery_node=order["delivery_node"],
                    weight_kg=order["weight_kg"],
                    tw_start=order["tw_start"],
                    tw_end=order["tw_end"],
                    priority=order["priority"],
                    raw_text=order["raw_text"],
                    parse_source="rule",
                    status="pending",
                )
            )
        for courier in data.couriers:
            session.merge(
                Courier(
                    id=f"seed-{courier['id']}",
                    run_id="",
                    capacity_kg=courier["capacity_kg"],
                    speed_kmh=courier["speed_kmh"],
                    start_node=courier["start_node"],
                    courier_name=courier["courier_name"],
                    status="idle",
                )
            )
        session.merge(
            Scenario(
                id=data.id,
                name=data.name,
                kind=data.kind,
                description=data.description,
                seed=data.seed,
                config={
                    "order_count": len(data.orders),
                    "courier_count": len(data.couriers),
                    "anomaly": data.anomaly,
                },
            )
        )
        session.commit()
    print(f"场景 {data.id} 已写入：订单 {len(data.orders)} 条，配送员 {len(data.couriers)} 位")


if __name__ == "__main__":
    main()
