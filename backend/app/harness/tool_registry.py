"""工具注册表：白名单 + Pydantic 参数校验，杜绝幻觉调用。

Agent 只能通过 :meth:`ToolRegistry.call` 调用工具：工具名必须在白名单内，
参数必须通过 Pydantic 强校验；校验失败直接返回结构化错误，不进大模型。
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class ToolSpec:
    """一个已注册工具的描述。"""

    name: str
    description: str
    params_model: type[BaseModel]
    fn: Callable[[Any], Any]


@dataclass
class ToolResult:
    """一次工具调用的结果。"""

    ok: bool
    value: Any = None
    error: str = ""
    elapsed_ms: int = 0


@dataclass
class ToolCall:
    """一次工具调用的记录（写入轨迹）。"""

    name: str
    params: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    error: str = ""
    elapsed_ms: int = 0
    summary: str = ""


class ToolRegistry:
    """工具注册表。"""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """注册一个工具（重名覆盖）。

        :param spec: 工具描述
        """
        self._specs[spec.name] = spec
        logger.debug("注册工具: %s", spec.name)

    def get(self, name: str) -> ToolSpec | None:
        """按名字取工具。

        :param name: 工具名
        :return: 工具描述，不存在时返回 None
        """
        return self._specs.get(name)

    def names(self) -> list[str]:
        """列出全部工具名（白名单）。

        :return: 工具名列表
        """
        return sorted(self._specs)

    def describe(self) -> list[dict[str, str]]:
        """返回工具清单（给大模型看的白名单说明）。

        :return: 工具名与描述列表
        """
        return [{"name": spec.name, "description": spec.description} for spec in self._specs.values()]

    def call(
        self,
        name: str,
        params: dict[str, Any] | None = None,
        recorder: Callable[[ToolCall], None] | None = None,
    ) -> ToolResult:
        """调用一个工具。

        :param name: 工具名，必须在白名单内
        :param params: 参数字典，将用工具声明的 Pydantic 模型校验
        :param recorder: 可选回调，用于把调用记录写入执行轨迹
        :return: 调用结果；失败时 ``ok=False`` 且 ``error`` 给出结构化原因
        """
        spec = self.get(name)
        if spec is None:
            error = f"工具不存在：{name}（白名单：{', '.join(self.names())}）"
            logger.warning(error)
            if recorder:
                recorder(ToolCall(name=name, params=dict(params or {}), ok=False, error=error))
            return ToolResult(ok=False, error=error)

        started = time.perf_counter()
        try:
            validated = spec.params_model.model_validate(params or {})
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(str(loc) for loc in err['loc']) or '参数'}: {err['msg']}"
                for err in exc.errors()
            )
            error = f"工具 {name} 参数校验失败：{detail}"
            logger.warning(error)
            if recorder:
                recorder(ToolCall(name=name, params=dict(params or {}), ok=False, error=error))
            return ToolResult(ok=False, error=error)

        try:
            value = spec.fn(validated)
        except Exception as exc:  # noqa: BLE001 - 工具异常必须结构化返回，不能打断编排
            error = f"工具 {name} 执行失败：{exc}"
            logger.exception("工具执行失败 %s", name)
            if recorder:
                recorder(ToolCall(name=name, params=validated.model_dump(), ok=False, error=error))
            return ToolResult(ok=False, error=error)

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if recorder:
            recorder(
                ToolCall(
                    name=name,
                    params=validated.model_dump(),
                    ok=True,
                    elapsed_ms=elapsed_ms,
                    summary=_summarize(value),
                )
            )
        return ToolResult(ok=True, value=value, elapsed_ms=elapsed_ms)


def _summarize(value: Any) -> str:
    """给工具返回值生成一句摘要（写入轨迹）。

    :param value: 工具返回值
    :return: 摘要文本
    """
    if isinstance(value, dict):
        keys = ", ".join(list(value)[:6])
        return f"{keys}"
    if isinstance(value, list):
        return f"list[{len(value)}]"
    return str(value)[:120]


#: 全局工具注册表
TOOL_REGISTRY = ToolRegistry()


def tool(name: str, description: str, params_model: type[BaseModel]):
    """工具注册装饰器。

    :param name: 工具名（白名单键）
    :param description: 工具用途说明
    :param params_model: 参数校验用的 Pydantic 模型
    :return: 装饰器
    """

    def decorator(func: Callable[[Any], Any]) -> Callable[[Any], Any]:
        TOOL_REGISTRY.register(
            ToolSpec(name=name, description=description, params_model=params_model, fn=func)
        )
        return func

    return decorator


__all__ = ["ToolSpec", "ToolResult", "ToolCall", "ToolRegistry", "TOOL_REGISTRY", "tool"]
