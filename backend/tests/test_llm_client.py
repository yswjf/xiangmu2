"""大模型客户端的离线单元测试（不发起网络请求）。

覆盖 JSON 解析容错与重试分流这两块：真实模型接入后最常见的两个故障点
就是「输出带围栏 / 夹杂说明」和「输出被 max_tokens 截断」。
"""
from __future__ import annotations

from app.core.llm import LLMClient, LLMHTTPError


def test_parse_json_plain_object():
    assert LLMClient.parse_json('{"a": 1}') == {"a": 1}


def test_parse_json_from_code_fence():
    raw = '```json\n{"a": 1}\n```'
    assert LLMClient.parse_json(raw) == {"a": 1}


def test_parse_json_with_surrounding_prose():
    raw = '好的，结果如下：{"a": 1} 希望有帮助。'
    assert LLMClient.parse_json(raw) == {"a": 1}


def test_parse_json_picks_first_object_when_multiple():
    """模型输出多个对象时，取第一个合法对象，而不是把首尾一起吞掉。"""
    raw = '{"a": 1} 另外补充 {"b": 2}'
    assert LLMClient.parse_json(raw) == {"a": 1}


def test_parse_json_handles_nested_braces():
    raw = '{"orders": [{"id": "O1", "meta": {"k": "v"}}]}'
    assert LLMClient.parse_json(raw)["orders"][0]["meta"] == {"k": "v"}


def test_parse_json_repairs_truncated_array():
    """输出撞上 max_tokens 被截断时，抢救出已完整的数组元素。"""
    truncated = (
        '{"orders": [{"id": "ORD-0001", "weight_kg": 790}, '
        '{"id": "ORD-0002", "weight_kg": 110}, '
        '{"id": "ORD-0003", "weig'
    )
    result = LLMClient.parse_json(truncated)
    assert list(result.keys()) == ["orders"]
    assert len(result["orders"]) == 2
    assert result["orders"][0]["id"] == "ORD-0001"
    assert result["orders"][1]["weight_kg"] == 110


def test_parse_json_returns_empty_on_garbage():
    assert LLMClient.parse_json("完全不是 JSON") == {}
    assert LLMClient.parse_json("") == {}


def test_http_error_classifies_retryable_status():
    assert LLMHTTPError(429, "rate limited").retryable is True
    assert LLMHTTPError(500, "server error").retryable is True
    assert LLMHTTPError(503, "unavailable").retryable is True


def test_http_error_marks_permanent_status_non_retryable():
    assert LLMHTTPError(401, "unauthorized").retryable is False
    assert LLMHTTPError(403, "forbidden").retryable is False
    assert LLMHTTPError(400, "bad request").retryable is False


def test_backoff_grows_exponentially():
    """退避时间应随重试次数增长（带抖动，故只断言下界）。"""
    first = LLMClient._backoff(0)
    third = LLMClient._backoff(2)
    assert third > first
    assert third <= 20.0 + 5.0
