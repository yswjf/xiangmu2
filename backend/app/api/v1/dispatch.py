"""调度接口：创建运行、SSE 执行轨迹、运行详情与断点续跑。"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Query, status

from app.core.config import settings
from app.core.logging import get_logger
from app.schemas.dispatch import DispatchRunOut, DispatchRunRequest, RunDetailOut
from app.services.run_manager import RUN_MANAGER
from app.services.scenario import scenario_from_payload

logger = get_logger(__name__)

router = APIRouter(prefix="/dispatch", tags=["调度"])


def _sse(index: int, event: dict) -> str:
    """把事件序列化为 SSE 报文（带序号，支持断线续传）。

    :param index: 事件序号（从 1 开始）
    :param event: 事件数据
    :return: SSE 文本
    """
    return f"id: {index}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.post("/runs", response_model=DispatchRunOut, status_code=status.HTTP_201_CREATED, summary="创建调度运行")
def create_run(payload: DispatchRunRequest) -> DispatchRunOut:
    """创建一次调度运行（后台线程执行）。

    :param payload: 运行参数
    :return: 运行信息
    """
    body = payload.model_dump()
    anomaly = body.get("anomaly")
    if anomaly:
        body["anomaly"] = dict(anomaly)
    scenario = scenario_from_payload(body)
    harness_enabled = body.get("harness_enabled")
    if harness_enabled is None:
        harness_enabled = settings.harness_enabled
    handle = RUN_MANAGER.create_run(scenario, harness_enabled=bool(harness_enabled))
    logger.info("创建调度运行 run=%s scenario=%s", handle.run_id, scenario.id)
    return DispatchRunOut(
        run_id=handle.run_id,
        scenario_id=scenario.id,
        status=handle.status,
        harness_enabled=bool(harness_enabled),
        llm_mock=bool(handle.context.llm_mock) if handle.context else True,
    )


@router.get("/runs/{run_id}", response_model=RunDetailOut, summary="运行详情")
def get_run(run_id: str) -> RunDetailOut:
    """返回一次运行的状态、轨迹与报告。

    :param run_id: 运行 ID
    :return: 运行详情
    :raises HTTPException: 运行不存在时抛出 404
    """
    handle = RUN_MANAGER.get(run_id)
    if handle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行不存在")
    outcome = handle.outcome
    context = handle.context
    pending: list = []
    if context is not None:
        pending = [
            item for item in (context.read("actions") or []) if item.get("status") == "pending"
        ]
    return RunDetailOut(
        run_id=handle.run_id,
        scenario_id=handle.scenario_id,
        status=handle.status,
        state=outcome.state if outcome else "INIT",
        steps=outcome.steps if outcome else 0,
        replans=outcome.replans if outcome else 0,
        events=len(handle.events),
        error=handle.error or (outcome.error if outcome else ""),
        report=outcome.report if outcome else {},
        pending_actions=pending,
    )


@router.get("/runs/{run_id}/events", summary="执行轨迹（SSE）")
async def stream_events(
    run_id: str,
    after: int = Query(default=0, ge=0, description="从第几条事件之后开始回放"),
    last_event_id: str | None = Query(default=None, description="兼容 Last-Event-ID"),
) -> "object":
    """以 SSE 推送执行轨迹，支持断线续传。

    :param run_id: 运行 ID
    :param after: 起始序号
    :param last_event_id: 兼容参数
    :return: SSE 响应
    :raises HTTPException: 运行不存在时抛出 404
    """
    handle = RUN_MANAGER.get(run_id)
    if handle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行不存在")

    start = after
    if last_event_id and last_event_id.isdigit():
        start = max(start, int(last_event_id))

    from fastapi.responses import StreamingResponse

    async def event_source():
        index = start
        idle = 0
        while True:
            events = await asyncio.to_thread(RUN_MANAGER.wait_events, run_id, index, 1.0)
            if events:
                idle = 0
                for event in events:
                    index += 1
                    yield _sse(index, event)
                continue
            idle += 1
            current = RUN_MANAGER.get(run_id)
            if current is None:
                break
            if current.status in {"done", "failed"} and index >= len(current.events):
                break
            if idle > 300:  # 5 分钟无事件则结束连接
                break
            yield ": ping\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/runs/{run_id}/resume", summary="断点续跑")
def resume_run(run_id: str) -> dict:
    """从最近检查点恢复一次运行。

    :param run_id: 运行 ID
    :return: 处理结果
    """
    from app.harness.checkpoint import CheckpointStore

    store = CheckpointStore()
    checkpoint = store.latest(run_id)
    if checkpoint is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="没有可用检查点")
    logger.info("断点续跑 run=%s step=%s state=%s", run_id, checkpoint.step_no, checkpoint.state)
    return {
        "ok": True,
        "run_id": run_id,
        "step_no": checkpoint.step_no,
        "state": checkpoint.state,
        "message": "已定位到最近检查点，可据此重建上下文继续执行",
    }


@router.get("/runs", summary="运行列表")
def list_runs() -> list[dict]:
    """列出内存中的运行。

    :return: 运行摘要列表
    """
    return RUN_MANAGER.list_runs()


__all__ = ["router", "create_run", "get_run", "stream_events", "resume_run", "list_runs"]
