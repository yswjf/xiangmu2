"""API v1 路由聚合：统一挂载各业务模块的路由。"""
from __future__ import annotations

import importlib

from fastapi import APIRouter

from app.core.logging import get_logger

logger = get_logger(__name__)

#: 需要聚合的路由模块，按契约顺序排列
ROUTER_MODULES: tuple[tuple[str, str], ...] = (
    ("app.api.v1.health", "router"),
    ("app.api.v1.scenario", "router"),
    ("app.api.v1.dispatch", "router"),
    ("app.api.v1.anomaly", "router"),
    ("app.api.v1.human", "router"),
    ("app.api.v1.eval", "router"),
    ("app.api.v1.case", "router"),
)

api_router = APIRouter()


def _include_routers() -> None:
    """逐个加载并挂载路由模块。

    单个模块加载失败时记录错误日志并继续挂载其余模块，避免个别模块异常
    导致整个应用无法启动。
    """
    for module_path, attr in ROUTER_MODULES:
        try:
            module = importlib.import_module(module_path)
            api_router.include_router(getattr(module, attr))
        except Exception as exc:  # noqa: BLE001 - 记录后继续，保证其余路由可用
            logger.exception("路由模块加载失败 %s: %s", module_path, exc)


_include_routers()

__all__ = ["api_router"]
