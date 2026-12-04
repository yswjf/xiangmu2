"""异常接口：运行时注入异常与异常事件查询。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from app.core.logging import get_logger
from app.schemas.dispatch import AnomalyInjectRequest
from app.services.run_manager import RUN_MANAGER

logger = get_logger(__name__)

router = APIRouter(prefix="/anomaly", tags=["异常"])


@router.post("/inject", summary="注入异常")
def inject(payload: AnomalyInjectRequest) -> dict:
    """向进行中的运行注入异常。

    :param payload: 注入参数
    :return: 处理结果
    :raises HTTPException: 运行不存在时抛出 404
    """
    handle = RUN_MANAGER.get(payload.run_id)
    if handle is None or handle.context is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行不存在")
    plan = {
        "type": payload.type,
        "target": payload.target,
        "params": payload.params,
    }
    handle.context.write("anomaly_plan", plan, "supervisor")
    logger.info("注入异常 run=%s type=%s target=%s", payload.run_id, payload.type, payload.target)
    return {"ok": True, "run_id": payload.run_id, "anomaly": plan}


@router.get("", summary="异常事件列表")
def list_anomalies(run_id: str = Query(default="", description="运行 ID")) -> list[dict]:
    """列出某个运行识别到的异常与处置状态。

    :param run_id: 运行 ID
    :return: 异常列表
    """
    if not run_id:
        return []
    handle = RUN_MANAGER.get(run_id)
    if handle is None or handle.context is None:
        return []
    anomalies = handle.context.read("anomalies") or []
    actions = handle.context.read("actions") or []
    by_event: dict[str, list[dict]] = {}
    for action in actions:
        by_event.setdefault(str(action.get("event_id", "")), []).append(action)
    result: list[dict] = []
    for anomaly in anomalies:
        item = dict(anomaly)
        item["actions"] = by_event.get(str(anomaly.get("id", "")), [])
        result.append(item)
    return result


__all__ = ["router", "inject", "list_anomalies"]
