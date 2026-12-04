"""人在回路接口：待审批动作查询与批准 / 驳回。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from app.core.logging import get_logger
from app.schemas.dispatch import HumanDecisionRequest
from app.services.run_manager import RUN_MANAGER

logger = get_logger(__name__)

router = APIRouter(prefix="/human", tags=["人在回路"])


@router.get("/pending", summary="待审批动作列表")
def list_pending(run_id: str = Query(default="", description="运行 ID")) -> list[dict]:
    """列出某个运行中等待人工确认的动作。

    :param run_id: 运行 ID
    :return: 待审批动作列表
    """
    if not run_id:
        return []
    handle = RUN_MANAGER.get(run_id)
    if handle is None or handle.context is None:
        return []
    actions = handle.context.read("actions") or []
    return [item for item in actions if item.get("status") == "pending"]


@router.post("/approve", summary="批准处置动作")
def approve(payload: HumanDecisionRequest) -> dict:
    """批准一条待审批动作，Supervisor 随即继续后续步骤。

    :param payload: 审批参数
    :return: 处理结果
    :raises HTTPException: 运行不存在时抛出 404
    """
    if RUN_MANAGER.get(payload.run_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行不存在")
    result = RUN_MANAGER.approve(payload.run_id, payload.action_id, payload.approved_by)
    logger.info("人工批准 run=%s action=%s by=%s", payload.run_id, payload.action_id, payload.approved_by)
    return result


@router.post("/reject", summary="驳回处置动作")
def reject(payload: HumanDecisionRequest) -> dict:
    """驳回一条待审批动作，Resolver 会重新决策。

    :param payload: 审批参数
    :return: 处理结果
    :raises HTTPException: 运行不存在时抛出 404
    """
    if RUN_MANAGER.get(payload.run_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行不存在")
    result = RUN_MANAGER.reject(
        payload.run_id, payload.action_id, payload.approved_by, payload.reason
    )
    logger.info("人工驳回 run=%s action=%s reason=%s", payload.run_id, payload.action_id, payload.reason)
    return result


__all__ = ["router", "list_pending", "approve", "reject"]
