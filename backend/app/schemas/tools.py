"""工具参数契约（Pydantic v2）。

所有工具的入参都在这里声明，注册表会据此做强校验，校验失败的结构化错误
直接返回给 Agent，不会进入大模型。
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class GraphPathParams(BaseModel):
    """最短路查询参数。"""

    from_node: str = Field(min_length=1, description="起点节点 ID")
    to_node: str = Field(min_length=1, description="终点节点 ID")


class GraphDistanceParams(BaseModel):
    """距离矩阵查询参数。"""

    nodes: list[str] = Field(default_factory=list, description="节点 ID 列表")


class VrpSolveParams(BaseModel):
    """路径求解参数。"""

    start_node: str = Field(min_length=1, description="起点节点 ID")
    stops: list[str] = Field(default_factory=list, description="站点标识序列（可以是站点槽位）")
    stop_nodes: list[str] = Field(
        default_factory=list,
        description="与 stops 一一对应的真实节点 ID；为空时把 stops 当作节点 ID",
    )
    solver: str = Field(default="greedy_2opt", description="求解器名称（可插拔）")
    precedence_pairs: list[list[str]] = Field(
        default_factory=list,
        description="先后约束；每一对 [前, 后] 表示「后」必须排在「前」之后（如出库揽收早于派送）",
    )
    stop_tw_end: list[float] = Field(
        default_factory=list,
        description="与 stops 一一对应的派送时间窗上限（小时，24 小时制小数）；为空则不做时间窗约束",
    )
    speed_kmh: float = Field(default=0.0, description="配送员速度（km/h），用于推算到达时刻")
    service_min: float = Field(default=0.0, description="单站点作业时长（分钟）")
    start_hour: float = Field(default=0.0, description="出班时刻（小时）")


class VrpReassignParams(BaseModel):
    """改派可行性校验参数。"""

    courier_id: str = Field(default="", description="目标配送员 ID")
    capacity_kg: float = Field(default=0.0, description="配送员额定载重")
    speed_kmh: float = Field(default=0.0, description="配送员速度")
    start_node: str = Field(default="", description="配送员起始节点")
    orders: list[dict] = Field(default_factory=list, description="订单列表，含 pickup/delivery/weight/tw_end")
    buffer_min: float = Field(default=0.0, description="时间窗缓冲（分钟）")
    start_hour: float = Field(default=8.0, description="出班时刻（小时）")


class StopSpec(BaseModel):
    """路线上的一个站点。"""

    node: str = Field(min_length=1, description="节点 ID")
    order_id: str = Field(default="", description="订单 ID")
    kind: str = Field(default="delivery", description="站点类型：pickup / delivery")
    tw_end: float = Field(default=0.0, description="时间窗上限（小时）")
    service_min: float = Field(default=10.0, description="站点服务时长（分钟）")


class EtaEstimateParams(BaseModel):
    """ETA 估算参数。"""

    courier_id: str = Field(default="", description="配送员 ID")
    speed_kmh: float = Field(gt=0, description="配送员速度（km/h）")
    start_node: str = Field(min_length=1, description="配送员起始节点")
    stops: list[StopSpec] = Field(default_factory=list, description="按行驶顺序排列的站点")
    start_hour: float = Field(default=8.0, description="出发时刻（小时）")


class CostParams(BaseModel):
    """成本核算参数。"""

    distance_km: float = Field(ge=0, description="行驶里程（km）")
    duration_h: float = Field(ge=0, description="行驶工时（小时）")
    load_kg: float = Field(ge=0, description="揽收重量（kg）")
    anomaly_count: int = Field(default=0, description="异常次数")


class RulesCheckParams(BaseModel):
    """异常规则检查参数。"""

    courier: dict = Field(default_factory=dict, description="配送员信息")
    route: dict = Field(default_factory=dict, description="路线信息")
    estimate: dict = Field(default_factory=dict, description="ETA 估算结果")
    injected: dict = Field(default_factory=dict, description="注入的异常（可为空）")


class CapacityParams(BaseModel):
    """载重校验参数。"""

    courier_id: str = Field(default="", description="配送员 ID")
    capacity_kg: float = Field(ge=0, description="额定载重")
    load_kg: float = Field(ge=0, description="实际揽收")


class WindowParams(BaseModel):
    """时间窗校验参数。"""

    stops: list[dict] = Field(default_factory=list, description="站点列表，含 order_id/arrival_hour/tw_end")
    buffer_min: float = Field(default=0.0, description="允许超出时间窗的宽限（分钟）")


class GroundingParams(BaseModel):
    """数值接地校验参数。"""

    text: str = Field(default="", description="待校验文本")
    grounded: list[float] = Field(default_factory=list, description="允许出现的数值集合")
    identifiers: list[str] = Field(default_factory=list, description="已知标识符（先剔除再抽数字）")


__all__ = [
    "GraphPathParams",
    "GraphDistanceParams",
    "VrpSolveParams",
    "VrpReassignParams",
    "StopSpec",
    "EtaEstimateParams",
    "CostParams",
    "RulesCheckParams",
    "CapacityParams",
    "WindowParams",
    "GroundingParams",
]
