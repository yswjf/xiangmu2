"""评测接口：执行评测并返回指标。"""
from __future__ import annotations

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.services.evaluation import BASELINE, HARNESS, run_evaluation, write_report

logger = get_logger(__name__)

router = APIRouter(prefix="/eval", tags=["评测"])


class EvalRunRequest(BaseModel):
    """评测运行请求。"""

    chains: list[str] = Field(default_factory=lambda: [HARNESS, BASELINE], description="要跑的链路")
    write_report: bool = Field(default=True, description="是否写出 Markdown 报告")


#: 最近一次评测结果（进程内缓存）
LATEST: dict = {}


@router.post("/run", summary="执行评测")
def run_eval(payload: EvalRunRequest = EvalRunRequest()) -> dict:
    """在固定场景上跑评测并返回指标。

    :param payload: 评测参数
    :return: 评测结果
    """
    chains = tuple(payload.chains) if payload.chains else (HARNESS,)
    result = run_evaluation(chains)
    path = write_report(result) if payload.write_report else ""
    LATEST.clear()
    LATEST.update(result)
    logger.info("评测完成：%s", path or "（未写报告）")
    return {
        "generated_at": result["generated_at"],
        "scenario_count": result["scenario_count"],
        "elapsed_ms": result["elapsed_ms"],
        "llm_mock": result["llm_mock"],
        "report_path": path,
        "chains": {
            name: {
                "scenarios": metrics.scenarios,
                "success_rate": metrics.success_rate,
                "tool_accuracy": metrics.tool_accuracy,
                "grounding": metrics.grounding,
                "compliance": metrics.compliance,
                "avg_steps": metrics.avg_steps,
                "replan_rate": metrics.replan_rate,
                "avg_duration_ms": metrics.avg_duration_ms,
                "approval_rate": metrics.approval_rate,
            }
            for name, metrics in result["chains"].items()
        },
    }


@router.get("/latest", summary="最近一次评测结果")
def latest() -> dict:
    """返回最近一次评测的指标。

    :return: 指标字典
    """
    return LATEST or {"message": "尚未执行评测"}


__all__ = ["router", "run_eval", "latest"]
