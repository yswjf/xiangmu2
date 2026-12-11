"""健康检查接口：数据库与大模型状态。"""
from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from app.core.config import settings
from app.core.db import engine
from app.core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["健康检查"])


def _check_database() -> bool:
    """探测数据库连通性。

    :return: 数据库可用返回 True
    """
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001 - 健康检查不应因探测失败而报错
        logger.warning("数据库探测失败: %s", exc)
        return False


@router.get("/health", summary="健康检查")
def health() -> dict:
    """返回服务各依赖组件的运行状态。

    :return: 状态字典
    """
    db_ok = _check_database()
    return {
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "llm": "configured" if settings.resolved_llm_api_key else "mock",
        "harness_enabled": settings.harness_enabled,
        "solver": settings.solver_name,
        "version": f"{settings.app_name} {settings.app_env}",
    }
