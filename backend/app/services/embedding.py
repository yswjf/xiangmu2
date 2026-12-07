"""哈希向量嵌入（无需模型依赖的确定性文本向量化）。

采用字符 n-gram 哈希 + L2 归一化：
- 完全确定性（同一文本永远得到同一向量），评测可复现；
- 不依赖 torch / sentence-transformers，容器镜像保持轻量；
- 与 pgvector 的余弦距离（``<=>``）语义一致，本地回退与 pgvector 检索结果同口径。
"""
from __future__ import annotations

import hashlib
import math
import re

from app.core.logging import get_logger

logger = get_logger(__name__)

#: 默认向量维度
DEFAULT_DIM = 512

#: 归一化时剔除的标点与空白
CLEAN_RE = re.compile(r"[\s，。、；：！？,.;:!?（）()【】\[\]“”\"'‘’\-_/\\|]+")


def normalize(text: str) -> str:
    """文本归一化。

    :param text: 原始文本
    :return: 去除标点与空白、转为小写的文本
    """
    return CLEAN_RE.sub("", (text or "").lower())


def hash_embedding(text: str, dim: int = DEFAULT_DIM) -> list[float]:
    """把文本编码成固定维度的稠密向量。

    :param text: 原始文本
    :param dim: 向量维度
    :return: L2 归一化后的向量
    """
    vector = [0.0] * dim
    cleaned = normalize(text)
    if not cleaned:
        return vector
    grams = [cleaned[index : index + 2] for index in range(len(cleaned) - 1)] or [cleaned]
    for gram in grams:
        digest = hashlib.md5(gram.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm > 0:
        vector = [value / norm for value in vector]
    return vector


def cosine_similarity(left: list[float], right: list[float]) -> float:
    """计算两个向量的余弦相似度。

    :param left: 向量一
    :param right: 向量二
    :return: 相似度（-1 ~ 1）
    """
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


__all__ = ["DEFAULT_DIM", "normalize", "hash_embedding", "cosine_similarity"]
