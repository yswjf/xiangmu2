"""FastAPI 应用入口。"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.v1 import api_router
from app.core.config import settings
from app.core.db import init_db
from app.core.logging import get_logger

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：启动时初始化数据库。"""
    try:
        init_db()
    except Exception as exc:  # noqa: BLE001 - 初始化失败不应阻止进程启动
        logger.exception("数据库初始化失败: %s", exc)
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="多智能体编排框架（Agent Harness）驱动的智慧电商调度与异常闭环处置系统",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix=settings.api_prefix)

# 静态前端：挂载在根路径，业务接口（/api/v1）已在挂载前注册，优先级更高
web_dir = Path(settings.web_dir)
if web_dir.exists():
    app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    logger.info("静态前端目录已挂载: %s", web_dir)
else:
    logger.warning("静态前端目录不存在，未挂载: %s", web_dir)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.host, port=settings.port)
