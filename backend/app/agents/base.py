"""Agent 基类。

每个 Agent 都很"瘦"：读黑板 → 调工具 → 写黑板 → 解释，不承载业务逻辑。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.core.logging import get_logger
from app.harness.context import HarnessContext

logger = get_logger(__name__)


@dataclass
class AgentResult:
    """一个 Agent 的执行结果。

    ``payload`` 是待校验的输出，``writes`` 是校验通过后由 Supervisor 写回黑板的内容。
    """

    agent: str
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    writes: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_mock: bool = False


class Agent(ABC):
    """专职 Agent 基类。"""

    #: Agent 名称（同时是黑板写入者）
    name: str = "agent"
    #: 动作名（写入轨迹）
    action: str = "act"

    def __init__(self, ctx: HarnessContext) -> None:
        """绑定上下文。

        :param ctx: Harness 上下文
        """
        self.ctx = ctx

    @abstractmethod
    def run(self) -> AgentResult:
        """执行本 Agent 的职责。

        :return: 执行结果
        """
        raise NotImplementedError

    def _summarize(self, text: str, limit: int = 240) -> str:
        """压缩摘要文本。

        :param text: 原文本
        :param limit: 最大长度
        :return: 摘要
        """
        cleaned = " ".join((text or "").split())
        return cleaned[:limit]


__all__ = ["Agent", "AgentResult"]
