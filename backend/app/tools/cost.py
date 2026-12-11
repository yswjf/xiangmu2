"""成本核算：里程成本 + 工时成本 + 异常罚金，全部由代码计算。"""
from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.harness.tool_registry import tool
from app.schemas.tools import CostParams

logger = get_logger(__name__)


def calc_cost(distance_km: float, duration_h: float, load_kg: float, anomaly_count: int = 0) -> dict:
    """计算一次调度的成本构成。

    :param distance_km: 行驶里程（km）
    :param duration_h: 行驶工时（小时）
    :param load_kg: 揽收重量（kg）
    :param anomaly_count: 异常次数
    :return: 成本分项
    """
    distance_cost = round(distance_km * settings.cost_per_km, 2)
    labor_cost = round(duration_h * settings.cost_per_hour, 2)
    penalty = round(anomaly_count * settings.anomaly_penalty, 2)
    return {
        "distance_km": round(distance_km, 2),
        "duration_h": round(duration_h, 3),
        "load_kg": round(load_kg, 1),
        "distance_cost": distance_cost,
        "labor_cost": labor_cost,
        "penalty": penalty,
        "total": round(distance_cost + labor_cost + penalty, 2),
        "unit": "元",
    }


@tool(
    name="cost.calc",
    description="按里程、工时与异常次数核算本次调度的成本",
    params_model=CostParams,
)
def calc(params: CostParams) -> dict:
    """成本核算工具。

    :param params: 成本参数
    :return: 成本分项
    """
    return calc_cost(params.distance_km, params.duration_h, params.load_kg, params.anomaly_count)


__all__ = ["calc_cost", "calc"]
