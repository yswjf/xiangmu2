"""历史案例检索工具：把相似历史处置案例提供给 Resolver 参考。"""
from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.harness.tool_registry import tool
from app.services.case_library import get_case_library

logger = get_logger(__name__)


class CaseSearchParams(BaseModel):
    """历史案例检索参数。"""

    query: str = Field(default="", description="检索文本（异常描述 / 订单 / 配送员信息）")
    anomaly_type: str = Field(default="", description="异常类型过滤，留空则不限")
    limit: int = Field(default=3, ge=1, le=10, description="返回条数")


@tool(
    name="case.search",
    description="检索历史同类异常案例，复用既有处置经验",
    params_model=CaseSearchParams,
)
def search_cases(params: CaseSearchParams) -> dict:
    """历史案例检索工具。

    :param params: 检索参数
    :return: 相似案例列表
    """
    library = get_case_library()
    cases = library.search(params.query, params.anomaly_type, params.limit)
    return {
        "backend": library.backend,
        "query": params.query,
        "anomaly_type": params.anomaly_type,
        "count": len(cases),
        "cases": [
            {
                "id": item["id"],
                "title": item["title"],
                "anomaly_type": item["anomaly_type"],
                "summary": item["summary"],
                "action": item["action"],
                "score": item["score"],
                "occurred_at": item["occurred_at"],
            }
            for item in cases
        ],
    }


__all__ = ["CaseSearchParams", "search_cases"]
