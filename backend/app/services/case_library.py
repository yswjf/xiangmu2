"""历史异常案例库：pgvector 向量检索（可降级为本地内存检索）。

- 配置了 ``CASE_PGVECTOR_URL`` 且可连接时，使用 pgvector 存���并做余弦相似度检索；
- 否则退回本地 JSON 案例库 + 哈希向量余弦检索（零依赖，演示与评测都可跑）。

两种后端返回结构完全一致，上层 Agent 与接口无感知。
"""
from __future__ import annotations

import json
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger
from app.services.embedding import DEFAULT_DIM, cosine_similarity, hash_embedding

logger = get_logger(__name__)


def case_path() -> Path:
    """历史案例数据文件路径。

    :return: 文件路径
    """
    return Path(settings.data_dir) / "historical_cases.json"


def load_cases() -> list[dict]:
    """读取历史案例（带向量缓存）。

    :return: 案例列表
    """
    path = case_path()
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = list(data.get("cases", []))
    for item in cases:
        item.setdefault("embedding", hash_embedding(item.get("content", ""), settings.case_embedding_dim))
    return cases


class CaseLibrary:
    """历史异常案例检索器。"""

    def __init__(self, url: str | None = None, dim: int | None = None) -> None:
        """构造案例库。

        :param url: pgvector 连接串，缺省取配置
        :param dim: 向量维度
        """
        self.url = url if url is not None else settings.case_pgvector_url
        self.dim = dim or settings.case_embedding_dim
        self._engine = None
        self._backend = "local"
        self._cases: list[dict] = []
        if self.url:
            self._engine = self._connect()
            if self._engine is not None:
                self._backend = "pgvector"

    # ---------- 后端 ----------

    def _connect(self):
        """尝试连接 pgvector。

        :return: SQLAlchemy 引擎，失败返回 None
        """
        try:
            from sqlalchemy import create_engine

            engine = create_engine(self.url, future=True, pool_pre_ping=True)
            with engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1")
            logger.info("历史案例库使用 pgvector 后端")
            return engine
        except Exception as exc:  # noqa: BLE001 - 不可用时退回本地检索
            logger.warning("pgvector 不可用，历史案例库退回本地模式：%s", exc)
            return None

    @property
    def backend(self) -> str:
        """当前后端名称。

        :return: ``pgvector`` 或 ``local``
        """
        return self._backend

    def ensure_schema(self) -> bool:
        """在 pgvector 中建表并灌入历史案例。

        :return: 是否成功（本地模式恒为 False）
        """
        if self._engine is None:
            return False
        try:
            from sqlalchemy import text

            with self._engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                conn.execute(
                    text(
                        f"""
                        CREATE TABLE IF NOT EXISTS historical_cases (
                            id TEXT PRIMARY KEY,
                            title TEXT NOT NULL,
                            anomaly_type TEXT NOT NULL,
                            summary TEXT,
                            content TEXT,
                            action TEXT,
                            occurred_at TEXT,
                            embedding vector({self.dim})
                        )
                        """
                    )
                )
                # 幂等灌数据：只插入缺失的 id，并更新已存在行的内容与向量。
                # 这里原本是「先 DELETE 全表再重新插入」——每次进程启动后第一次
                # 检索都会清空并重建整张表，生产上既浪费又危险（并发检索会看到空表）。
                for item in load_cases():
                    vector = item.get("embedding") or hash_embedding(item.get("content", ""), self.dim)
                    conn.execute(
                        text(
                            "INSERT INTO historical_cases "
                            "(id, title, anomaly_type, summary, content, action, occurred_at, embedding) "
                            "VALUES (:id, :title, :type, :summary, :content, :action, :occurred_at, CAST(:vec AS vector)) "
                            "ON CONFLICT (id) DO UPDATE SET "
                            "title = EXCLUDED.title, anomaly_type = EXCLUDED.anomaly_type, "
                            "summary = EXCLUDED.summary, content = EXCLUDED.content, "
                            "action = EXCLUDED.action, occurred_at = EXCLUDED.occurred_at, "
                            "embedding = EXCLUDED.embedding"
                        ),
                        {
                            "id": item.get("id", ""),
                            "title": item.get("title", ""),
                            "type": item.get("anomaly_type", ""),
                            "summary": item.get("summary", ""),
                            "content": item.get("content", ""),
                            "action": item.get("action", ""),
                            "occurred_at": item.get("occurred_at", ""),
                            "vec": "[" + ",".join(f"{value:.8f}" for value in vector) + "]",
                        },
                    )
            logger.info("历史案例已写入 pgvector：%s 条", len(load_cases()))
            return True
        except Exception as exc:  # noqa: BLE001 - 建表失败退回本地检索
            logger.warning("pgvector 初始化失败，退回本地模式：%s", exc)
            self._backend = "local"
            self._engine = None
            return False

    # ---------- 检索 ----------

    def search(self, query: str, anomaly_type: str = "", limit: int | None = None) -> list[dict]:
        """按语义相似度检索历史案例。

        :param query: 检索文本
        :param anomaly_type: 异常类型过滤（留空则不限）
        :param limit: 返回条数
        :return: 案例列表（含相似度）
        """
        top_k = limit or settings.case_top_k
        if self._backend == "pgvector":
            result = self._search_pg(query, anomaly_type, top_k)
            if result is not None:
                return result
        return self._search_local(query, anomaly_type, top_k)

    def _search_pg(self, query: str, anomaly_type: str, top_k: int) -> list[dict] | None:
        """pgvector 余弦检索。

        :param query: 检索文本
        :param anomaly_type: 异常类型过滤
        :param top_k: 返回条数
        :return: 案例列表，失败返回 None 以便退回本地检索
        """
        try:
            from sqlalchemy import text

            vector = hash_embedding(query, self.dim)
            payload = "[" + ",".join(f"{value:.8f}" for value in vector) + "]"
            sql = text(
                f"""
                SELECT id, title, anomaly_type, summary, content, action, occurred_at,
                       1 - (embedding <=> CAST(:vec AS vector)) AS score
                FROM historical_cases
                WHERE (:type = '' OR anomaly_type = :type)
                ORDER BY embedding <=> CAST(:vec AS vector)
                LIMIT :limit
                """
            )
            with self._engine.connect() as conn:
                rows = conn.execute(
                    sql, {"vec": payload, "type": anomaly_type, "limit": top_k}
                ).mappings().all()
            return [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "anomaly_type": row["anomaly_type"],
                    "summary": row["summary"] or "",
                    "content": row["content"] or "",
                    "action": row["action"] or "",
                    "occurred_at": row["occurred_at"] or "",
                    "score": round(float(row["score"]), 4),
                    "backend": "pgvector",
                }
                for row in rows
            ]
        except Exception as exc:  # noqa: BLE001 - 检索失败退回本地
            logger.warning("pgvector 检索失败，退回本地检索：%s", exc)
            return None

    def _search_local(self, query: str, anomaly_type: str, top_k: int) -> list[dict]:
        """本地内存余弦检索。

        :param query: 检索文本
        :param anomaly_type: 异常类型过滤
        :param top_k: 返回条数
        :return: 案例列表
        """
        if not self._cases:
            self._cases = load_cases()
        vector = hash_embedding(query, self.dim)
        scored: list[dict] = []
        for item in self._cases:
            if anomaly_type and item.get("anomaly_type") != anomaly_type:
                continue
            score = cosine_similarity(vector, item.get("embedding") or [])
            scored.append(
                {
                    "id": item.get("id", ""),
                    "title": item.get("title", ""),
                    "anomaly_type": item.get("anomaly_type", ""),
                    "summary": item.get("summary", ""),
                    "content": item.get("content", ""),
                    "action": item.get("action", ""),
                    "occurred_at": item.get("occurred_at", ""),
                    "score": round(float(score), 4),
                    "backend": "local",
                }
            )
        scored.sort(key=lambda row: row["score"], reverse=True)
        return scored[:top_k]


_LIBRARY: CaseLibrary | None = None


def get_case_library() -> CaseLibrary:
    """获取进程内案例库单例。

    :return: 案例库
    """
    global _LIBRARY
    if _LIBRARY is None:
        _LIBRARY = CaseLibrary()
        _LIBRARY.ensure_schema()
    return _LIBRARY


def reset_case_library() -> None:
    """清空案例库单例（测试用）。"""
    global _LIBRARY
    _LIBRARY = None


__all__ = [
    "CaseLibrary",
    "case_path",
    "load_cases",
    "get_case_library",
    "reset_case_library",
    "DEFAULT_DIM",
]
