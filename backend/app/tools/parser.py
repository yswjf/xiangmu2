"""买家留言的确定性抽取（无大模型参与的基础解析器）。

这是 OrderParser 的确定性底座：节点归属靠"先出现的是发货仓、后出现的是收货点"
的位置判定，数值靠正则抽取。模型只补充语义字段与规则解析失败时的兜底，
每条订单都会标记 ``parse_source``（``llm`` 或 ``rule``）。
"""
from __future__ import annotations

import re

from app.core.logging import get_logger

logger = get_logger(__name__)

#: 重量
WEIGHT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(公斤|千克|kg|KG|斤)")

#: 时刻短语
TIME_RE = re.compile(r"(上午|下午|中午|晚上)?\s*([零一二两三四五六七八九十]{1,3})\s*点(半)?")

#: 买家称谓
CUSTOMER_RE = re.compile(r"^\s*([一-龥]{1,3}(?:女士|先生|小姐|老师|同学))")

#: 时间窗缺省起点（小时）
DEFAULT_START_HOUR = 8.0

#: 加急关键词
URGENT_RE = re.compile(r"加急|紧急|急件|特急|尽快|特快")

#: 中文数字
CN_DIGITS: dict[str, int] = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def cn_to_int(text: str) -> int:
    """中文数字转整数。

    :param text: 中文数字
    :return: 数值，无法解析时返回 0
    """
    if not text:
        return 0
    if text == "十":
        return 10
    if "十" in text:
        head, tail = text.split("十", 1)
        tens = CN_DIGITS.get(head, 1) if head else 1
        ones = CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return CN_DIGITS.get(text, 0)


def period_hour(period: str, hour: int) -> int:
    """按时段把 12 小时制换算成 24 小时制。

    :param period: 时段（上午 / 下午 / 中午 / 晚上）
    :param hour: 12 小时制的小时
    :return: 24 小时制的小时
    """
    if period in {"下午", "晚上"} and hour < 12:
        return hour + 12
    if period == "上午" and hour == 12:
        return 0
    if period == "中午":
        # 中午十二点 = 12 点，中午一点 = 13 点
        return hour if hour >= 6 else hour + 12
    return hour


def extract_weight(text: str) -> float:
    """抽取重量（统一换算成 kg）。

    :param text: 原文
    :return: 重量（kg），未识别时返回 0
    """
    match = WEIGHT_RE.search(text or "")
    if not match:
        return 0.0
    value = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "斤":
        return round(value * 0.5, 1)
    return round(value, 1)


def extract_times(text: str) -> list[dict]:
    """抽取文本中的全部时刻短语。

    :param text: 原文
    :return: ``[{"hour": float, "position": int, "raw": str}]``
    """
    results: list[dict] = []
    for match in TIME_RE.finditer(text or ""):
        period, numeral, half = match.group(1) or "", match.group(2), match.group(3)
        hour = period_hour(period, cn_to_int(numeral))
        if hour <= 0:
            continue
        value = float(hour) + (0.5 if half else 0.0)
        results.append({"hour": value, "position": match.start(), "raw": match.group(0).strip()})
    return results


def extract_customer(text: str) -> str:
    """抽取客户称谓。

    :param text: 原文
    :return: 客户名，未识别时返回空串
    """
    match = CUSTOMER_RE.match(text or "")
    if match:
        return match.group(1)
    head = (text or "").split("，")[0].replace("你好", "").strip()
    return head if len(head) <= 6 else ""


def extract_nodes(text: str, nodes: dict[str, dict]) -> tuple[str, str]:
    """按节点名在文本中的出现顺序抽取发货仓与收货点。

    位置判定：买家留言里先出现的是发货仓，后出现的是收货点。

    :param text: 原文
    :param nodes: 节点表 ``{节点 ID: {id, name}}``
    :return: (发货仓节点 ID, 收货点节点 ID)
    """
    hits: list[tuple[int, str]] = []
    for node_id, node in (nodes or {}).items():
        name = str(node.get("name", ""))
        if not name:
            continue
        position = text.find(name)
        if position >= 0:
            hits.append((position, node_id))
    hits.sort()
    fulfillment = hits[0][1] if hits else ""
    delivery = hits[1][1] if len(hits) > 1 else ""
    return fulfillment, delivery


def parse_order_text(raw_text: str, nodes: dict[str, dict], order_id: str = "") -> dict:
    """解析一条买家留言。

    :param raw_text: 原文
    :param nodes: 节点表
    :param order_id: 订单 ID
    :return: 结构化订单
    """
    text = raw_text or ""
    times = extract_times(text)
    deadline = times[-1]["hour"] if times else 0.0
    # 只有文本里出现"不早于"时才可能拿到时间窗起点，否则按当班起始时间兜底
    start = times[0]["hour"] if times and "不早于" in text else DEFAULT_START_HOUR
    if deadline and start >= deadline:
        start = max(0.0, deadline - 2.0)
    fulfillment, delivery = extract_nodes(text, nodes)
    return {
        "id": order_id,
        "customer": extract_customer(text),
        "fulfillment_node": fulfillment,
        "delivery_node": delivery,
        "weight_kg": extract_weight(text),
        "tw_start": round(start, 2),
        "tw_end": round(deadline, 2),
        "priority": "urgent" if URGENT_RE.search(text) else "normal",
        "raw_text": text,
        "parse_source": "rule",
    }


def parse_orders(raw_orders: list[dict], nodes: dict[str, dict]) -> list[dict]:
    """批量解析口语订单。

    :param raw_orders: 原始订单列表（含 id 与 raw_text）
    :param nodes: 节点表
    :return: 结构化订单列表
    """
    return [
        parse_order_text(item.get("raw_text", ""), nodes, str(item.get("id", "")))
        for item in raw_orders
    ]


__all__ = [
    "cn_to_int",
    "period_hour",
    "extract_weight",
    "extract_times",
    "extract_customer",
    "extract_nodes",
    "parse_order_text",
    "parse_orders",
]
