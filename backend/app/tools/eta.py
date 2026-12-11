"""ETA 估算：距离 / 速度 + 站点服务时长，并判定时间窗违约。

所有时间与里程均由代码计算，大模型只负责解释。
"""
from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.harness.tool_registry import tool
from app.schemas.tools import EtaEstimateParams
from app.tools.graph import get_network

logger = get_logger(__name__)


def format_hour(hour: float) -> str:
    """把小时数格式化为 ``HH:MM``。

    :param hour: 小时（可含小数）
    :return: 形如 ``14:30`` 的时间字符串
    """
    total_minutes = int(round(float(hour) * 60))
    day_offset = total_minutes // (24 * 60)
    minutes = total_minutes % (24 * 60)
    stamp = f"{minutes // 60:02d}:{minutes % 60:02d}"
    return f"{stamp}" if day_offset == 0 else f"{stamp}(+{day_offset})"


def estimate_route(params: EtaEstimateParams, network=None) -> dict:
    """按行驶顺序计算每个站点的到达时刻。

    :param params: 估算参数
    :param network: 可选的配送网络对象，缺省使用全局配送网络
    :return: 站点到达时刻、里程与违约情况
    """
    network = network or get_network()
    cursor = params.start_hour
    previous = params.start_node
    stops: list[dict] = []
    total_distance = 0.0
    total_service = 0.0
    late_stops: list[dict] = []

    for index, stop in enumerate(params.stops):
        leg = max(0, network.distance(previous, stop.node))
        travel_hours = leg / params.speed_kmh if params.speed_kmh > 0 else 0.0
        arrival = cursor + travel_hours
        late_min = 0.0
        if stop.kind == "delivery" and stop.tw_end > 0:
            late_min = max(0.0, (arrival - stop.tw_end) * 60.0)
        item = {
            "index": index,
            "node": stop.node,
            "node_name": network.node_name(stop.node),
            "order_id": stop.order_id,
            "kind": stop.kind,
            "leg_distance_km": leg,
            "arrival_hour": round(arrival, 3),
            "arrival_text": format_hour(arrival),
            "tw_end": stop.tw_end,
            "late_min": round(late_min, 1),
        }
        if late_min > 0:
            item["late"] = True
            late_stops.append(item)
        stops.append(item)
        total_distance += leg
        total_service += stop.service_min
        cursor = arrival + stop.service_min / 60.0
        previous = stop.node

    duration_h = total_distance / params.speed_kmh if params.speed_kmh > 0 else 0.0
    return {
        "courier_id": params.courier_id,
        "start_node": params.start_node,
        "stops": stops,
        "total_distance_km": round(total_distance, 2),
        "total_duration_h": round(duration_h, 3),
        "total_service_h": round(total_service / 60.0, 3),
        "finish_hour": round(cursor, 3),
        "finish_text": format_hour(cursor),
        "late_stops": late_stops,
        "late_count": len(late_stops),
        "max_late_min": max((item["late_min"] for item in late_stops), default=0.0),
    }


@tool(
    name="eta.estimate",
    description="根据路线与配送员速度计算每个站点的到达时刻、里程与时间窗违约",
    params_model=EtaEstimateParams,
)
def estimate(params: EtaEstimateParams) -> dict:
    """ETA 估算工具。

    :param params: 估算参数
    :return: 估算结果
    """
    return estimate_route(params)


def merge_arrivals(routes: list[dict], estimates: list[dict]) -> list[dict]:
    """把到达时刻合并回路线，供时间窗守卫校验。

    :param routes: 路线列表
    :param estimates: 估算结果列表
    :return: 带到达时刻的路线列表
    """
    arrival_map = {
        str(item.get("courier_id")): {
            str(stop.get("order_id")) + ":" + str(stop.get("kind")): stop
            for stop in item.get("stops", [])
        }
        for item in estimates
        if item.get("courier_id") != "TOTAL"
    }
    merged: list[dict] = []
    for route in routes:
        lookups = arrival_map.get(str(route.get("courier_id")), {})
        stops = []
        for stop in route.get("stops", []):
            key = str(stop.get("order_id")) + ":" + str(stop.get("kind"))
            arrival = lookups.get(key, {})
            stops.append(
                {
                    "order_id": stop.get("order_id", ""),
                    "node": stop.get("node", ""),
                    "kind": stop.get("kind", ""),
                    "tw_end": stop.get("tw_end", 0.0),
                    "arrival_hour": float(arrival.get("arrival_hour", 0.0) or 0.0),
                    "late_min": float(arrival.get("late_min", 0.0) or 0.0),
                }
            )
        merged.append({"courier_id": route.get("courier_id", ""), "stops": stops})
    return merged


def build_stops(route: dict) -> list[dict]:
    """把路线里的站点转换成 ETA 工具的入参。

    :param route: 路线字典
    :return: 站点参数列表
    """
    return [
        {
            "node": str(stop.get("node", "")),
            "order_id": str(stop.get("order_id", "")),
            "kind": str(stop.get("kind", "delivery")),
            "tw_end": float(stop.get("tw_end", 0.0) or 0.0),
            "service_min": settings.service_time_min,
        }
        for stop in route.get("stops", [])
    ]


__all__ = [
    "build_stops","estimate_route", "estimate", "format_hour", "merge_arrivals"]
