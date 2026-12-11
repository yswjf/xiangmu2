"""异常规则引擎：阈值全部来自 ``config.py``，判定过程不涉及大模型。

异常类型：delay（延误）、courier_breakdown（配送员故障）、overload（超载）、
warehouse_surge（出库产能见顶）、rush_order（临时加单）。
"""
from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.harness.tool_registry import tool
from app.schemas.tools import RulesCheckParams

logger = get_logger(__name__)

#: 全部异常类型
ANOMALY_TYPES: tuple[str, ...] = (
    "delivery_delay",
    "courier_breakdown",
    "overload",
    "warehouse_surge",
    "rush_order",
)


def _severity_by_late(late_min: float) -> str:
    """按超时分钟数确定严重程度。

    :param late_min: 超时分钟数
    :return: high / medium / low
    """
    if late_min >= 120:
        return "high"
    if late_min >= 45:
        return "medium"
    return "low"


def check_rules(courier: dict, route: dict, estimate: dict, injected: dict | None = None) -> list[dict]:
    """对照实时状态识别异常。

    :param courier: 配送员信息（capacity_kg、load_kg 等）
    :param route: 路线信息（order_ids 等）
    :param estimate: ETA 估算结果
    :param injected: 注入的异常（模拟真实故障/加单）
    :return: 异常事件列表
    """
    events: list[dict] = []
    capacity = float(courier.get("capacity_kg", 0.0))
    load = float(courier.get("load_kg", 0.0))
    courier_id = courier.get("id", "")

    if capacity > 0:
        ratio = load / capacity
        if ratio > settings.overload_ratio:
            events.append(
                {
                    "type": "overload",
                    "target_id": courier_id,
                    "severity": "high",
                    "details": {
                        "load_kg": round(load, 1),
                        "capacity_kg": round(capacity, 1),
                        "ratio": round(ratio, 3),
                        "threshold": settings.overload_ratio,
                    },
                }
            )
        elif ratio >= settings.surge_ratio:
            events.append(
                {
                    "type": "warehouse_surge",
                    "target_id": courier_id,
                    "severity": "medium",
                    "details": {
                        "load_kg": round(load, 1),
                        "capacity_kg": round(capacity, 1),
                        "ratio": round(ratio, 3),
                        "threshold": settings.surge_ratio,
                    },
                }
            )

    max_late = float(estimate.get("max_late_min", 0.0) or 0.0)
    if max_late > settings.delay_threshold_min:
        late_stops = [
            {
                "order_id": item.get("order_id"),
                "node": item.get("node"),
                "arrival_text": item.get("arrival_text"),
                "late_min": item.get("late_min"),
            }
            for item in (estimate.get("late_stops") or [])
        ]
        events.append(
            {
                "type": "delivery_delay",
                "target_id": courier_id,
                "severity": _severity_by_late(max_late),
                "details": {
                    "max_late_min": max_late,
                    "threshold": settings.delay_threshold_min,
                    "late_stops": late_stops,
                },
            }
        )

    injected = injected or {}
    injected_type = str(injected.get("type", "") or "")
    if injected_type and injected_type not in ANOMALY_TYPES:
        logger.warning("忽略未知异常类型: %s", injected_type)
    elif injected_type:
        severity = str(injected.get("severity") or _default_severity(injected_type))
        events.append(
            {
                "type": injected_type,
                "target_id": str(injected.get("target") or courier_id),
                "severity": severity,
                "details": {
                    "injected": True,
                    "params": injected.get("params") or {},
                    "order_ids": route.get("order_ids", []),
                    "courier_id": courier_id,
                },
            }
        )
    return events


def _default_severity(anomaly_type: str) -> str:
    """返回异常类型的默认严重程度。

    :param anomaly_type: 异常类型
    :return: 严重程度
    """
    return {
        "delivery_delay": "medium",
        "courier_breakdown": "high",
        "overload": "high",
        "warehouse_surge": "medium",
        "rush_order": "low",
    }.get(anomaly_type, "medium")


@tool(
    name="rules.check",
    description="对照配送员载重、路线时间窗与注入事件识别异常",
    params_model=RulesCheckParams,
)
def check(params: RulesCheckParams) -> dict:
    """异常规则检查工具。

    :param params: 检查参数
    :return: 异常事件列表
    """
    events = check_rules(params.courier, params.route, params.estimate, params.injected)
    return {"events": events, "event_count": len(events)}


__all__ = ["ANOMALY_TYPES", "check_rules", "check"]
