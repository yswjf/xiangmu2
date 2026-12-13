"""调度与审批相关的接口契约。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class AnomalySpec(BaseModel):
    """注入异常描述。"""

    type: str = Field(min_length=1, description="异常类型：delay / courier_breakdown / overload / warehouse_surge / rush_order")
    target: str = Field(default="", description="目标配送员 ID")
    params: dict = Field(default_factory=dict, description="异常参数")


class DispatchRunRequest(BaseModel):
    """创建调度运行的请求。"""

    scenario_id: str = Field(default="default", description="场景 ID")
    order_count: int = Field(default=0, ge=0, description="覆盖订单数量")
    courier_count: int = Field(default=0, ge=0, description="覆盖配送员数量")
    anomaly: AnomalySpec | None = Field(default=None, description="注入异常")
    harness_enabled: bool | None = Field(default=None, description="是否走 Harness 编排（False 走单 Agent 基线）")


class DispatchRunOut(BaseModel):
    """创建运行的响应。"""

    run_id: str
    scenario_id: str = ""
    status: str = "pending"
    harness_enabled: bool = True
    llm_mock: bool = True


class RunDetailOut(BaseModel):
    """运行详情。"""

    run_id: str
    scenario_id: str = ""
    status: str = "pending"
    state: str = ""
    steps: int = 0
    replans: int = 0
    events: int = 0
    error: str = ""
    report: dict = Field(default_factory=dict)
    pending_actions: list = Field(default_factory=list)


class HumanDecisionRequest(BaseModel):
    """人工审批请求。"""

    run_id: str = Field(min_length=1, description="运行 ID")
    action_id: str = Field(default="", description="动作 ID")
    approved_by: str = Field(default="调度主管", description="审批人")
    reason: str = Field(default="", description="驳回理由")


class AnomalyInjectRequest(BaseModel):
    """运行时注入异常请求。"""

    run_id: str = Field(min_length=1, description="运行 ID")
    type: str = Field(min_length=1, description="异常类型")
    target: str = Field(default="", description="目标配送员 ID")
    params: dict = Field(default_factory=dict, description="异常参数")


class ScenarioOut(BaseModel):
    """场景信息。"""

    id: str
    name: str = ""
    kind: str = "normal"
    description: str = ""
    order_count: int = 0
    courier_count: int = 0
    anomaly: dict | None = None


__all__ = [
    "AnomalySpec",
    "DispatchRunRequest",
    "DispatchRunOut",
    "RunDetailOut",
    "HumanDecisionRequest",
    "AnomalyInjectRequest",
    "ScenarioOut",
]
