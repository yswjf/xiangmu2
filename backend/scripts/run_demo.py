"""本地演示脚本：跑一次完整调度 + 异常闭环，并打印执行轨迹。

用法::

    python backend/scripts/run_demo.py                # 默认场景（无异常）
    python backend/scripts/run_demo.py --scenario S07 # 指定评测场景
    python backend/scripts/run_demo.py --approve      # 自动批准待审批动作
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.db import init_db  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.services.run_manager import RUN_MANAGER  # noqa: E402
from app.services.scenario import (  # noqa: E402
    build_scenario,
    load_default_scenario,
    load_scenarios,
)


def main() -> None:
    """执行一次演示调度。"""
    parser = argparse.ArgumentParser(description="电商多智能体调度演示")
    parser.add_argument("--scenario", default="", help="评测场景 ID，例如 S07")
    parser.add_argument("--approve", action="store_true", help="自动批准待审批动作")
    parser.add_argument("--timeout", type=float, default=120.0, help="等待超时（秒）")
    args = parser.parse_args()

    setup_logging()
    init_db()

    if args.scenario:
        scenario = next(
            (item for item in load_scenarios() if str(item.get("id")) == args.scenario), None
        )
        if scenario is None:
            print(f"未找到场景 {args.scenario}")
            return
        data = build_scenario(scenario)
    else:
        data = load_default_scenario()

    print(f"场景：{data.name or data.id}（订单 {len(data.orders)} 条，配送员 {len(data.couriers)} 位）")
    if data.anomaly:
        print(f"注入异常：{data.anomaly.get('type')} -> {data.anomaly.get('target')}")

    handle = RUN_MANAGER.create_run(data)
    print(f"run_id = {handle.run_id}")

    index = 0
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        events = RUN_MANAGER.wait_events(handle.run_id, index, timeout=1.0)
        for event in events:
            index += 1
            self_type = event.get("type")
            if self_type == "trace":
                print(
                    f"[{event.get('step_no'):>2}] {event.get('agent'):<16} {event.get('action'):<18} "
                    f"{event.get('latency_ms'):>5}ms  {event.get('output_summary', '')[:70]}"
                )
            elif self_type == "awaiting_human":
                print(f"     ⏸ 等待人工确认：{event.get('action_type')} —— {event.get('rationale')}")
                if args.approve:
                    RUN_MANAGER.approve(handle.run_id, str(event.get("action_id")), "演示审批人")
                    print("     ✅ 已自动批准")
            elif self_type == "human_decision":
                print(f"     🧑 人工决策：{event.get('decision')}（{event.get('approved_by')}）")
            elif self_type == "replan":
                print(f"     🔁 动态重规划：{event.get('reason')}")
            elif self_type == "error":
                print(f"     ❌ 错误：{event.get('message')}")
            elif self_type == "done":
                print(
                    f"     ✅ 运行结束：status={event.get('status')} steps={event.get('steps')} "
                    f"replans={event.get('replans')} {event.get('duration_ms')}ms"
                )
        if handle.status in {"done", "failed"} and index >= len(handle.events):
            break

    if handle.outcome:
        report = handle.outcome.report or {}
        overview = report.get("overview", {})
        print("\n=== 复盘报告 ===")
        print(report.get("summary", ""))
        print(f"订单 {overview.get('order_count')} 条 / 配送员 {overview.get('courier_count')} 台 / "
              f"里程 {overview.get('total_distance_km')} 公里 / 成本 {overview.get('total_cost')} 元 / "
              f"异常 {overview.get('anomaly_count')} 条")


if __name__ == "__main__":
    main()
