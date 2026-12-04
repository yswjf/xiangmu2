"""数据库引擎与会话（本地 SQLite，零配置）。"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.logging import get_logger
from app.models import Base

logger = get_logger(__name__)

#: SQLite 不允许跨线程复用连接，而调度运行在后台线程里，因此关闭同线程校验
engine = create_engine(
    settings.sqlalchemy_url,
    future=True,
    connect_args={"check_same_thread": False} if settings.sqlalchemy_url.startswith("sqlite") else {},
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    class_=Session,
)


def get_db() -> Iterator[Session]:
    """FastAPI 依赖：提供一个数据库会话。

    :return: 会话生成器
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """建表（幂等）。"""
    if settings.sqlalchemy_url.startswith("sqlite"):
        Path(settings.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    logger.info("数据库初始化完成: %s", settings.sqlalchemy_url)


def session_factory() -> Session:
    """新建一个独立会话（后台线程 / SSE 生成器使用）。

    :return: 数据库会话
    """
    return SessionLocal()


__all__ = ["engine", "SessionLocal", "Base", "get_db", "init_db", "session_factory"]
