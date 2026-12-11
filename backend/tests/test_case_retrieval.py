"""历史案例检索的相关性测试。

检索用的是字符 n-gram 哈希向量（无模型依赖），因此"能不能召回"完全取决于
查询词与中文语料的用词是否重合。这里用一组固定的黄金查询验证：
每类异常用中文说法查询，都必须能召回该类型下的案例。
"""
from __future__ import annotations

from app.core.prompts import ANOMALY_LABELS
from app.services.case_library import CaseLibrary, load_cases

#: 异常类型 -> 期望召回的案例 id（黄金答案）
GOLDEN_QUERIES: dict[str, str] = {
    "delivery_delay": "HC-001",
    "courier_breakdown": "HC-004",
    "overload": "HC-007",
    "warehouse_surge": "HC-009",
    "rush_order": "HC-011",
}


def _library() -> CaseLibrary:
    """构造一个走本地内存检索的案例库（不连 pgvector）。"""
    library = CaseLibrary()
    library._backend = "local"
    library._engine = None
    # load_cases() 会为每条案例预计算哈希向量；直接用原始常量会没有向量、相似度恒为 0
    library._cases = load_cases()
    return library


def test_golden_queries_retrieve_expected_case():
    """每类异常用中文标签查询，都能召回该类型的案例。"""
    library = _library()
    for anomaly_type, expected_id in GOLDEN_QUERIES.items():
        label = ANOMALY_LABELS[anomaly_type]
        results = library.search(label, anomaly_type, 3)
        ids = [item["id"] for item in results]
        assert expected_id in ids, f"{anomaly_type} 查询未召回 {expected_id}，实际 {ids}"


def test_english_enum_query_is_not_used():
    """英文枚举直接拿去检索会失去意义——查询词必须是中文。

    这条测试锁住 Resolver 的查询构造方式：案例语料是中文，
    英文枚举与中文语料的 n-gram 几乎不重合，相似度趋近 0。
    """
    library = _library()
    label = ANOMALY_LABELS["courier_breakdown"]
    chinese = library.search(label, "courier_breakdown", 3)
    english = library.search("courier_breakdown", "courier_breakdown", 3)
    assert chinese, "中文查询应当有结果"
    # 中文查询的相关性应当明显好于英文枚举
    assert max(item["score"] for item in chinese) > max(
        item["score"] for item in english
    ) + 0.05


def test_search_respects_anomaly_type_filter():
    """按异常类型过滤后，结果不应混入其它类型。"""
    library = _library()
    results = library.search("配送车辆临时故障", "courier_breakdown", 5)
    assert results
    for item in results:
        assert item["anomaly_type"] == "courier_breakdown"


def test_search_returns_scores_in_descending_order():
    """结果按相似度降序返回。"""
    library = _library()
    results = library.search("配送车辆延误", "delivery_delay", 5)
    scores = [item["score"] for item in results]
    assert scores == sorted(scores, reverse=True)
