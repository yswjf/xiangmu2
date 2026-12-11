"""硬约束校验：载重、时间窗、标识符真实性与数值接地性。

这些校验是 Guardrails 的执行体，全部是确定性函数。
"""
from __future__ import annotations

import re

from app.core.logging import get_logger
from app.harness.tool_registry import tool
from app.schemas.tools import CapacityParams, GroundingParams, WindowParams

logger = get_logger(__name__)

#: 抽取数值
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")

#: 需要先剔除的时间与日期片段
DATE_RE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}")
TIME_RE = re.compile(r"\d{1,2}:\d{2}")

#: 标识符模式（节点 / 配送员 / 订单）——全项目唯一来源，黑板与守卫共用
IDENTIFIER_RE = re.compile(r"\b(?:N\d{2,3}|C\d{2,3}|SO-\d{3,6})\b")

#: 地点后缀（用于拦截编造的节点名）。长后缀在前：Python 正则是"左最先匹配"，
#: 同一位置按分支书写顺序命中而不是按最长命中，顺序写反会把"仓配中心"截成"城东仓"。
#:
#: 注意这里**不放单独的"仓"**：带了它，"由于仓库出库"会被截成"由于仓"并当成
#: 编造的地名（真实模型写的复盘里这种句子很常见）。所有发货仓节点统一以
#: "仓配中心"或"前置仓"结尾，既能被识别，又不会制造这种误报。
PLACE_SUFFIXES: tuple[str, ...] = (
    "仓配中心", "前置仓", "配送中心", "自提点", "驿站", "门店",
    "花园", "家园", "公寓", "新村", "小区", "苑",
)

#: 疑似地点名（用于拦截编造的节点名）
PLACE_RE = re.compile(r"[一-龥]{2,8}(?:" + "|".join(PLACE_SUFFIXES) + ")")

#: 通用场所词，不参与地点名校验
GENERIC_PLACES: frozenset[str] = frozenset(
    {"仓库", "仓配中心", "前置仓", "配送中心", "自提点", "驿站", "门店", "快递驿站"}
)


def check_capacity(capacity_kg: float, load_kg: float, buffer_kg: float = 0.0) -> dict:
    """校验载重是否超限。

    :param capacity_kg: 配送员额定载重
    :param load_kg: 实际揽收重量
    :param buffer_kg: 载重缓冲
    :return: 校验结果
    """
    limit = max(0.0, capacity_kg - buffer_kg)
    ok = load_kg <= limit + 1e-9
    return {
        "ok": ok,
        "load_kg": round(load_kg, 1),
        "capacity_kg": round(capacity_kg, 1),
        "limit_kg": round(limit, 1),
        "ratio": round(load_kg / capacity_kg, 3) if capacity_kg > 0 else 0.0,
        "violation": "" if ok else f"揽收 {load_kg:.0f}kg 超过上限 {limit:.0f}kg",
    }


def check_window(stops: list[dict], buffer_min: float = 0.0) -> dict:
    """校验时间窗是否被违反。

    :param stops: 站点列表，含 ``order_id`` / ``arrival_hour`` / ``tw_end``
    :param buffer_min: 允许超出时间窗的宽限（分钟）
    :return: 校验结果
    """
    violations: list[dict] = []
    for stop in stops:
        tw_end = float(stop.get("tw_end", 0.0) or 0.0)
        arrival = float(stop.get("arrival_hour", 0.0) or 0.0)
        if tw_end <= 0:
            continue
        late_min = (arrival - tw_end) * 60.0
        if late_min > buffer_min + 1e-9:
            violations.append(
                {
                    "order_id": stop.get("order_id", ""),
                    "node": stop.get("node", ""),
                    "late_min": round(late_min, 1),
                    "arrival_hour": round(arrival, 3),
                    "tw_end": tw_end,
                }
            )
    return {
        "ok": not violations,
        "violations": violations,
        "violation_count": len(violations),
        "buffer_min": buffer_min,
    }


def _number_tokens(text: str, identifiers: list[str] | None = None) -> list[tuple[float, int]]:
    """抽取数值及其小数位数（先剔除标识符、日期与时刻）。

    :param text: 待解析文本
    :param identifiers: 已知标识符，出现即整体剔除，避免把 ``C03`` 里的 03 当成数字
    :return: ``(数值, 小数位数)`` 列表
    """
    if not text:
        return []
    cleaned = text
    for identifier in identifiers or []:
        if identifier:
            cleaned = cleaned.replace(identifier, " ")
    cleaned = DATE_RE.sub(" ", cleaned)
    cleaned = TIME_RE.sub(" ", cleaned)
    tokens: list[tuple[float, int]] = []
    for match in NUMBER_RE.finditer(cleaned):
        raw = match.group(0)
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        tokens.append((float(raw), decimals))
    return tokens


def extract_numbers(text: str, identifiers: list[str] | None = None) -> list[float]:
    """从文本中抽取数值（先剔除标识符、日期与时刻）。

    :param text: 待解析文本
    :param identifiers: 已知标识符
    :return: 数值列表
    """
    return [value for value, _ in _number_tokens(text, identifiers)]


def grounding_check(
    text: str,
    grounded: list[float],
    identifiers: list[str] | None = None,
    abs_tolerance: float = 0.011,
) -> dict:
    """校验文本中的数值是否都能追溯到确定性工具输出。

    判定规则：文本里数字的小数位数决定了允许的舍入精度——文本写 ``12.3``
    则工具输出四舍五入到一位后必须等于 ``12.3``，写整数则四舍五入到整数后
    必须相等。这样既允许正常的显示舍入，又不会把 ``999`` 误判成 ``1000``。

    :param text: 待校验文本（报告或买家话术）
    :param grounded: 允许出现的数值集合
    :param identifiers: 已知标识符
    :param abs_tolerance: 绝对容差
    :return: 校验结果
    """
    tokens = _number_tokens(text, identifiers)
    allowed = [float(value) for value in grounded]
    violations: list[dict] = []
    matched = 0
    for value, decimals in tokens:
        hit = None
        for candidate in allowed:
            if abs(value - candidate) <= abs_tolerance:
                hit = candidate
                break
            if abs(round(candidate, decimals) - value) <= 1e-9:
                hit = candidate
                break
        if hit is None:
            violations.append({"value": value})
        else:
            matched += 1
    return {
        "ok": not violations,
        "checked": len(tokens),
        "grounded": matched,
        "ratio": round(matched / len(tokens), 4) if tokens else 1.0,
        "violations": violations,
    }


def check_identifiers(text: str, known_ids: list[str]) -> dict:
    """校验文本中出现的标识符与地点名是否真实存在。

    地点名的判定分三层放行，避免把自然语言里的普通说法当成"编造的地名"：

    1. 命中通用场所词（"仓配中心""前置仓"…）本身 —— 放过；
    2. 与某个已知节点名互相包含 —— 放过（模型可能多带了修饰词）；
    3. **包含**通用场所词（"由于仓配中心已发出"）—— 也放过。

    第 3 条是真实模型跑出来的：复盘文案里"由于仓配中心…"这种句子非常常见，
    没有它守卫会把整篇报告判成"编造地名"并打回重做。

    :param text: 待校验文本
    :param known_ids: 已知标识符集合
    :return: 校验结果
    """
    known = set(known_ids)
    used = set(IDENTIFIER_RE.findall(text or ""))
    unknown = sorted(item for item in used if item not in known)

    unknown_places: list[str] = []
    for match in PLACE_RE.findall(text or ""):
        if match in GENERIC_PLACES or match in known:
            continue
        if any(match in name or name in match for name in known):
            continue
        if any(word in match for word in GENERIC_PLACES):
            continue
        unknown_places.append(match)
    return {
        "ok": not unknown and not unknown_places,
        "unknown_identifiers": unknown,
        "unknown_places": sorted(set(unknown_places)),
    }


@tool(
    name="validators.check_capacity",
    description="校验揽收量是否超过额定载重",
    params_model=CapacityParams,
)
def validate_capacity(params: CapacityParams) -> dict:
    """载重校验工具。

    :param params: 校验参数
    :return: 校验结果
    """
    return check_capacity(params.capacity_kg, params.load_kg)


@tool(
    name="validators.check_window",
    description="校验路线上各订单是否在时间窗内完成",
    params_model=WindowParams,
)
def validate_window(params: WindowParams) -> dict:
    """时间窗校验工具。

    :param params: 校验参数
    :return: 校验结果
    """
    return check_window(params.stops, params.buffer_min)


@tool(
    name="validators.check_grounding",
    description="校验报告或话术中的每个数字都能追溯到确定性工具输出",
    params_model=GroundingParams,
)
def validate_grounding(params: GroundingParams) -> dict:
    """数值接地校验工具。

    :param params: 校验参数
    :return: 校验结果
    """
    return grounding_check(params.text, params.grounded, params.identifiers)


__all__ = [
    "check_capacity",
    "check_window",
    "check_identifiers",
    "extract_numbers",
    "grounding_check",
    "validate_capacity",
    "validate_window",
    "validate_grounding",
]
