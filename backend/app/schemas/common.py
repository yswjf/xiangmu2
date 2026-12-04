"""通用响应契约。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class OperationResult(BaseModel):
    """通用操作结果。"""

    ok: bool = True
    message: str = ""
    data: dict = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """统一错误响应。"""

    code: str = "error"
    message: str = ""
    detail: str = ""


__all__ = ["OperationResult", "ErrorResponse"]
