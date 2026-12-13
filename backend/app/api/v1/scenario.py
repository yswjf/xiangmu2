"""场景接口：场景列表、揽收与重置。"""
from __future__ import annotations

from fastapi import APIRouter, status
from pydantic import BaseModel, Field
from sqlalchemy import delete

from app.core.db import session_factory
from app.core.logging import get_logger
from app.models import AnomalyEvent, Order, ResolutionAction, Route, Run, Scenario, TraceStep, Courier
from app.schemas.dispatch import ScenarioOut
from app.services.scenario import (
    build_scenario,
    load_default_scenario,
    load_scenarios,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/scenarios", tags=["场景"])


class LoadScenarioRequest(BaseModel):
    """揽收场景请求。"""

    scenario_id: str = Field(default="default", description="场景 ID")


@router.get("", response_model=list[ScenarioOut], summary="场景列表")
def list_scenarios() -> list[ScenarioOut]:
    """列出全部可用的评测场景。

    :return: 场景列表
    """
    result: list[ScenarioOut] = []
    for item in load_scenarios():
        config = item.get("config") or {}
        result.append(
            ScenarioOut(
                id=str(item.get("id", "")),
                name=str(item.get("name", "")),
                kind=str(item.get("kind", "normal")),
                description=str(item.get("description", "")),
                order_count=int(config.get("order_count", 0)),
                courier_count=int(config.get("courier_count", 0)),
                anomaly=config.get("anomaly"),
            )
        )
    default = load_default_scenario()
    result.append(
        ScenarioOut(
            id="default",
            name=default.name,
            kind="normal",
            description=default.description,
            order_count=len(default.orders),
            courier_count=len(default.couriers),
            anomaly=None,
        )
    )
    return result


@router.post("/load", summary="揽收场景到数据库")
def load_scenario(payload: LoadScenarioRequest) -> dict:
    """把场景数据写入 SQLite（订单 / 配送员 / 场景定义）。

    :param payload: 场景 ID
    :return: 处理结果
    """
    scenario_id = payload.scenario_id or "default"
    if scenario_id == "default":
        data = load_default_scenario()
    else:
        item = next((x for x in load_scenarios() if str(x.get("id")) == scenario_id), None)
        if item is None:
            data = load_default_scenario()
        else:
            data = build_scenario(item)

    with session_factory() as session:
        session.execute(delete(Order).where(Order.id.like("seed-%")))
        session.execute(delete(Courier).where(Courier.id.like("seed-%")))
        for order in data.orders:
            session.add(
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
            session.add(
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
                config={"order_count": len(data.orders), "courier_count": len(data.couriers),
                        "anomaly": data.anomaly},
            )
        )
        session.commit()
    logger.info("场景已揽收：%s（订单 %s 条，配送员 %s 位）", data.id, len(data.orders), len(data.couriers))
    return {
        "ok": True,
        "scenario_id": data.id,
        "order_count": len(data.orders),
        "courier_count": len(data.couriers),
    }


@router.post("/reset", summary="重置业务数据")
def reset() -> dict:
    """清空运行、订单、配送员、路线、异常、动作与轨迹表。

    :return: 处理结果
    """
    with session_factory() as session:
        for model in (TraceStep, ResolutionAction, AnomalyEvent, Route, Order, Courier, Run):
            session.execute(delete(model))
        session.commit()
    logger.info("业务数据已重置")
    return {"ok": True, "message": "业务数据已清空"}


__all__ = ["router", "list_scenarios", "load_scenario", "reset"]
