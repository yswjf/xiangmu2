"""历史案例库接口：相似案例检索。"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.services.case_library import get_case_library, load_cases

logger = get_logger(__name__)

router = APIRouter(prefix="/cases", tags=["历史案例"])


class CaseSearchRequest(BaseModel):
    """历史案例检索请求。"""

    query: str = Field(default="", description="检索文本")
    anomaly_type: str = Field(default="", description="异常类型过滤，留空则不限")
    limit: int = Field(default=3, ge=1, le=10, description="返回条数")


class CaseOut(BaseModel):
    """历史案例。"""

    id: str
    title: str = ""
    anomaly_type: str = ""
    summary: str = ""
    action: str = ""
    occurred_at: str = ""
    score: float = 0.0
    backend: str = "local"


@router.get("", response_model=list[CaseOut], summary="历史案例列表")
def list_cases(
    anomaly_type: str = Query(default="", description="异常类型过滤"),
    limit: int = Query(default=20, ge=1, le=100, description="返回条数"),
) -> list[dict]:
    """列出历史案例。

    :param anomaly_type: 异常类型过滤
    :param limit: 返回条数
    :return: 案例列表
    """
    cases = load_cases()
    if anomaly_type:
        cases = [item for item in cases if item.get("anomaly_type") == anomaly_type]
    return [
        {
            "id": item.get("id", ""),
            "title": item.get("title", ""),
            "anomaly_type": item.get("anomaly_type", ""),
            "summary": item.get("summary", ""),
            "action": item.get("action", ""),
            "occurred_at": item.get("occurred_at", ""),
            "score": 0.0,
            "backend": "local",
        }
        for item in cases[:limit]
    ]


@router.post("/search", response_model=list[CaseOut], summary="相似历史案例检索")
def search_cases(payload: CaseSearchRequest) -> list[dict]:
    """按语义相似度检索历史案例。

    :param payload: 检索参数
    :return: 相似案例列表
    """
    library = get_case_library()
    return library.search(payload.query, payload.anomaly_type, payload.limit)


@router.get("/backend", summary="案例库后端状态")
def backend() -> dict:
    """返回案例库当前使用的检索后端。

    :return: 后端信息
    """
    library = get_case_library()
    return {
        "backend": library.backend,
        "case_count": len(load_cases()),
        "embedding_dim": library.dim,
        "pgvector_configured": bool(library.url),
    }


__all__ = ["router", "list_cases", "search_cases", "backend"]
