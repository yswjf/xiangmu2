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

    def explain(self, system_prompt: str, instruction: str, fallback: str | None = None) -> str:
        """让大模型解释一段**已经由工具算好**的文字（演示模式退回确定性文案）。

        这是"代码算事实、模型做解释"在 Agent 侧的统一入口：
        模板里的每个数字都来自确定性工具输出，"数值接地"守卫才拦得住模型编的数字；
        模型只负责把同一组数字组织成通顺的话。

        ``instruction`` 是给模型的用户消息（可以是一句指令），``fallback`` 是演示模式下
        直接返回的确定性文案——**两者不是一回事**：指令是"请写一条通知话术"，
        文案是"王女士您好，您的订单……"。混用会让演示模式把指令当成成品输出。

        :param system_prompt: 系统提示词
        :param instruction: 给模型的用户消息
        :param fallback: 演示模式下的确定性文案；缺省时等于 instruction
        :return: 解释文本
        """
        text = fallback if fallback is not None else instruction
        if self.ctx.llm_mock:
            return text
        result = self.ctx.llm_text(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": instruction},
            ],
            mock_content=text,
        )
        return result or text


__all__ = ["Agent", "AgentResult"]
