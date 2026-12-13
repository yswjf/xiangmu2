"""ORM 实体定义。

所有业务表（运行、订单、配送员、路线、异常、处置动作、轨迹、检查点、场景）都定义在这里，
使用 SQLAlchemy 2.x 的 ``Mapped[]`` / ``mapped_column()`` 类型化写法。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """所有 ORM 类的基类。"""


class Run(Base):
    """一次调度运行。"""

    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    scenario_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    harness_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    state: Mapped[str] = mapped_column(String(32), default="INIT")
    error: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Order(Base):
    """电商订单（含解析结果与买家原始留言）。"""

    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), default="", index=True)
    customer: Mapped[str] = mapped_column(String(64), default="")
    fulfillment_node: Mapped[str] = mapped_column(String(32), default="")
    delivery_node: Mapped[str] = mapped_column(String(32), default="")
    weight_kg: Mapped[float] = mapped_column(Float, default=0.0)
    tw_start: Mapped[float] = mapped_column(Float, default=0.0)
    tw_end: Mapped[float] = mapped_column(Float, default=0.0)
    priority: Mapped[str] = mapped_column(String(16), default="normal")
    raw_text: Mapped[str] = mapped_column(Text, default="")
    parse_source: Mapped[str] = mapped_column(String(16), default="rule")
    status: Mapped[str] = mapped_column(String(24), default="pending")


class Courier(Base):
    """配送员（载重与速度是硬约束来源）。"""

    __tablename__ = "couriers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), default="", index=True)
    capacity_kg: Mapped[float] = mapped_column(Float, default=0.0)
    speed_kmh: Mapped[float] = mapped_column(Float, default=0.0)
    start_node: Mapped[str] = mapped_column(String(32), default="")
    courier_name: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(24), default="idle")


class Route(Base):
    """配送路线（数值全部由工具计算）。"""

    __tablename__ = "routes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), default="", index=True)
    courier_id: Mapped[str] = mapped_column(String(32), default="", index=True)
    ordered_nodes: Mapped[list] = mapped_column(JSON, default=list)
    stops: Mapped[list] = mapped_column(JSON, default=list)
    total_distance: Mapped[float] = mapped_column(Float, default=0.0)
    total_duration: Mapped[float] = mapped_column(Float, default=0.0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    solver: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AnomalyEvent(Base):
    """异常事件。"""

    __tablename__ = "anomaly_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), default="", index=True)
    type: Mapped[str] = mapped_column(String(32), default="", index=True)
    target_id: Mapped[str] = mapped_column(String(32), default="")
    severity: Mapped[str] = mapped_column(String(16), default="medium")
    detected_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="open")


class ResolutionAction(Base):
    """异常处置动作（reassign / escalate 等需人工确认）。"""

    __tablename__ = "resolution_actions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), default="", index=True)
    event_id: Mapped[str] = mapped_column(String(32), default="", index=True)
    action_type: Mapped[str] = mapped_column(String(24), default="")
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    rationale: Mapped[str] = mapped_column(Text, default="")
    customer_message: Mapped[str] = mapped_column(Text, default="")
    approved_by: Mapped[str] = mapped_column(String(64), default="")
    reject_reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TraceStep(Base):
    """执行轨迹的一步（评测与前端可视化的核心数据）。"""

    __tablename__ = "trace_steps"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), default="", index=True)
    step_no: Mapped[int] = mapped_column(Integer, default=0, index=True)
    agent: Mapped[str] = mapped_column(String(48), default="")
    action: Mapped[str] = mapped_column(String(64), default="")
    state: Mapped[str] = mapped_column(String(32), default="")
    input_summary: Mapped[str] = mapped_column(Text, default="")
    output_summary: Mapped[str] = mapped_column(Text, default="")
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)
    guardrail: Mapped[dict] = mapped_column(JSON, default=dict)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    llm_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Checkpoint(Base):
    """状态机检查点，用于断点续跑。"""

    __tablename__ = "checkpoints"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), default="", index=True)
    step_no: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(32), default="")
    blackboard: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Scenario(Base):
    """评测场景定义。"""

    __tablename__ = "scenarios"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(24), default="normal")
    description: Mapped[str] = mapped_column(Text, default="")
    seed: Mapped[int] = mapped_column(Integer, default=42)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


__all__ = [
    "Base",
    "Run",
    "Order",
    "Courier",
    "Route",
    "AnomalyEvent",
    "ResolutionAction",
    "TraceStep",
    "Checkpoint",
    "Scenario",
]
