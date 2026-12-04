"""单 Agent 基线链路（``HARNESS_ENABLED=false``）。

一次结构化调用直接产出完整方案与报告，不经过工具注册表、黑板、守卫与人工审批。
用于与 Harness 链路做对照实验：无 Key 时返回确定性占位方案，有 Key 时调用同一个模型。
"""
from __future__ import annotations

import json
import time

from app.core.logging import get_logger
from app.harness.context import HarnessContext
from app.harness.supervisor import RunOutcome
from app.services.scenario import ScenarioData
from app.tools import parser, validators

logger = get_logger(__name__)

SYSTEM_PROMPT = (
    "你是物流调度主管。请一次性给出完整调度方案，只返回 JSON："
    '{"assignments": [{"vehicle_id": "...", "order_ids": ["..."]}], "report": "复盘说明"}。'
    "请在 report 中给出里程、时长、成本等关键数字。"
)


def _naive_plan(scenario: ScenarioData, orders: list[dict], vehicles: list[dict]) -> dict:
    """构造单 Agent 直出的朴素方案（演示模式占位）。

    只按载重做简单贪心，不做路径与时间窗计算——这正是没有工具与守卫的代价。

    :param scenario: 场景
    :param orders: 订单
    :param vehicles: 车辆
    :return: 方案字典
    """
    assignments: list[dict] = []
    loads: dict[str, float] = {}
    for vehicle in vehicles:
        loads[str(vehicle.get("id", "V01"))] = 0.0
    for order in orders:
        weight = float(order.get("weight_kg", 0.0) or 0.0)
        chosen = ""
        for vehicle in vehicles:
            vehicle_id = str(vehicle.get("id", "V01"))
            capacity = float(vehicle.get("capacity_kg", 0.0) or 0.0)
            if loads.get(vehicle_id, 0.0) + weight <= capacity:
                chosen = vehicle_id
                break
        if not chosen and vehicles:
            chosen = str(vehicles[0].get("id", "V01"))
        if not chosen:
            continue
        loads[chosen] = loads.get(chosen, 0.0) + weight
        for item in assignments:
            if item["vehicle_id"] == chosen:
                item["order_ids"].append(str(order.get("id")))
                break
        else:
            assignments.append({"vehicle_id": chosen, "order_ids": [str(order.get("id"))]})
    return {"assignments": assignments, "report": ""}


def _naive_report(orders: list[dict], vehicles: list[dict]) -> str:
    """构造朴素复盘文本（演示模式占位）。

    :param orders: 订单
    :param vehicles: 车辆
    :return: 报告文本
    """
    total_weight = sum(float(item.get("weight_kg", 0.0) or 0.0) for item in orders)
    return (
        f"本次共安排 {len(orders)} 条订单、{len(vehicles)} 台车参与配送，"
        f"累计货物 {total_weight} 公斤，预计整体配送效率良好、客户满意。"
    )


def run_single_agent(ctx: HarnessContext, scenario: ScenarioData) -> RunOutcome:
    """执行单 Agent 直出链路。

    :param ctx: Harness 上下文（仅用于轨迹记录与模型调用）
    :param scenario: 场景数据
    :return: 运行结果
    """
    started = time.perf_counter()
    nodes = scenario.nodes()
    raw_orders = [{"id": str(item.get("id")), "raw_text": str(item.get("raw_text", ""))} for item in scenario.orders]
    orders = parser.parse_orders(raw_orders, nodes)
    vehicles = scenario.vehicles

    mock_content = json.dumps(_naive_plan(scenario, orders, vehicles), ensure_ascii=False)
    plan = ctx.llm_json(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({"orders": orders, "vehicles": vehicles}, ensure_ascii=False)},
        ],
        mock_content=mock_content,
    )
    assignments = plan.get("assignments") or []

    # 用同一套确定性校验器检查方案（这正是 Harness 里 Guardrails 做的事）
    grouped: dict[str, list[str]] = {}
    for item in assignments:
        grouped.setdefault(str(item.get("vehicle_id", "")), []).extend(
            str(order_id) for order_id in (item.get("order_ids") or [])
        )
    weights = {str(item["id"]): float(item.get("weight_kg", 0.0) or 0.0) for item in orders}
    capacity_map = {str(item.get("id")): float(item.get("capacity_kg", 0.0) or 0.0) for item in vehicles}
    violations: list[str] = []
    for vehicle_id, order_ids in grouped.items():
        load = sum(weights.get(order_id, 0.0) for order_id in order_ids)
        result = validators.check_capacity(capacity_map.get(vehicle_id, 0.0), load)
        if not result["ok"]:
            violations.append(f"车辆 {vehicle_id} {result['violation']}")
    unknown_vehicles = [vid for vid in grouped if vid not in capacity_map]
    violations.extend(f"引用了不存在的车辆 {vid}" for vid in unknown_vehicles)

    report_text = str(plan.get("report") or "")
    if not report_text:
        report_text = ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"orders": orders}, ensure_ascii=False)},
            ],
            mock_content=_naive_report(orders, vehicles),
        )
    if not report_text:
        report_text = _naive_report(orders, vehicles)

    grounded = list(weights.values()) + list(capacity_map.values()) + [float(len(orders)), float(len(vehicles))]
    grounding = validators.grounding_check(report_text, grounded)

    ctx.tracer.step(
        agent="single_agent",
        action="single_pass_plan",
        state="SINGLE",
        input_summary=f"订单 {len(orders)} 条，车辆 {len(vehicles)} 辆",
        output_summary=f"一次性方案：{len(grouped)} 台车承接，违规 {len(violations)} 项",
        tool_calls=[],
        guardrail={"ok": not violations, "violations": violations},
        latency_ms=int((time.perf_counter() - started) * 1000),
        prompt_tokens=ctx.prompt_tokens,
        completion_tokens=ctx.completion_tokens,
        llm_mock=ctx.llm_mock,
    )

    report = {
        "title": "物流调度复盘报告（单 Agent 基线）",
        "summary": report_text,
        "overview": {
            "order_count": len(orders),
            "vehicle_count": len(vehicles),
            "assigned_count": len(grouped),
            "violation_count": len(violations),
        },
        "routes": [],
        "anomalies": [],
        "actions": [
            {
                "action_type": "reassign",
                "status": "executed",
                "rationale": "单 Agent 直出：方案一次性生成并直接执行，未经人工确认",
            }
        ],
        "customer_messages": [],
    }
    outcome = RunOutcome(
        run_id=ctx.run_id,
        status="done",
        state="DONE",
        steps=1,
        replans=0,
        report=report,
        error="",
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    outcome.report["_metrics"] = {
        "violations": violations,
        "grounding": grounding,
        "grounded_numbers": grounded,
    }
    logger.info(
        "单 Agent 基线完成：%s 台车承接，违规 %s 项，数值接地 %s",
        len(grouped),
        len(violations),
        grounding["ratio"],
    )
    return outcome


__all__ = ["run_single_agent"]
