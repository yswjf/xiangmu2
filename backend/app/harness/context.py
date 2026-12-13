"""Harness 上下文：注入给所有 Agent 的统一入口。

Agent 只做"读黑板 → 调工具 → 写黑板 → 解释"，所有能力都通过这里获取。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings
from app.core.llm import AgentLLM
from app.core.logging import get_logger
from app.harness.blackboard import Blackboard
from app.harness.checkpoint import CheckpointStore
from app.harness.guardrails import Guardrails
from app.harness.tool_registry import TOOL_REGISTRY, ToolCall, ToolRegistry, ToolResult
from app.harness.tracer import Tracer

logger = get_logger(__name__)


@dataclass
class HarnessContext:
    """一次调度运行的上下文。"""

    run_id: str
    scenario_id: str = ""
    blackboard: Blackboard = field(default_factory=Blackboard)
    tools: ToolRegistry = field(default_factory=lambda: TOOL_REGISTRY)
    tracer: Tracer | None = None
    guardrails: Guardrails = field(default_factory=Guardrails)
    checkpoints: CheckpointStore | None = None
    llm: AgentLLM | None = None
    state: str = "INIT"
    harness_enabled: bool = True
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    last_violations: list[str] = field(default_factory=list)

    # ---------- 黑板 ----------

    def read(self, key: str, default: Any = None) -> Any:
        """读取黑板。

        :param key: 键名
        :param default: 缺省值
        :return: 键值
        """
        return self.blackboard.read(key, default)

    def write(self, key: str, value: Any, writer: str) -> int:
        """写黑板。

        :param key: 键名
        :param value: 值
        :param writer: 写入者
        :return: 新版本号
        """
        return self.blackboard.write(key, value, writer)

    # ---------- 工具 ----------

    def call_tool(self, name: str, params: dict[str, Any] | None = None) -> ToolResult:
        """调用一个白名单工具，调用记录会进入当前步骤的轨迹。

        :param name: 工具名
        :param params: 参数
        :return: 工具结果
        """
        return self.tools.call(name, params, recorder=self.tool_calls.append)

    # ---------- 大模型 ----------

    def llm_json(self, messages: list[dict[str, str]], mock_content: str = "") -> dict:
        """调用大模型并要求 JSON 输出（失败返回空字典）。

        :param messages: 消息列表
        :param mock_content: 演示模式下的确定性占位内容
        :return: 解析出的字典
        """
        if self.llm is None:
            return {}
        data, prompt_tokens, completion_tokens = self.llm.json(messages, mock_content=mock_content)
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        return data

    def llm_text(self, messages: list[dict[str, str]], mock_content: str = "") -> str:
        """调用大模型生成文本（失败返回空串）。

        :param messages: 消息列表
        :param mock_content: 演示模式下的确定性占位内容
        :return: 文本
        """
        if self.llm is None:
            return ""
        text, prompt_tokens, completion_tokens = self.llm.text(messages, mock_content=mock_content)
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        return text

    @property
    def llm_mock(self) -> bool:
        """是否处于演示模式。

        :return: True 表示无 Key 的演示模式
        """
        return bool(self.llm.mock) if self.llm else True

    # ---------- 步骤辅助 ----------

    def reset_step(self) -> None:
        """清空当前步骤累积的工具调用与 token 计数。"""
        self.tool_calls = []
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def checkpoint(self) -> None:
        """保存当前检查点。"""
        if self.checkpoints is None:
            return
        self.checkpoints.save(
            self.run_id,
            self.tracer.step_no if self.tracer else 0,
            self.state,
            self.blackboard.snapshot(),
        )

    def grounded_numbers(self) -> list[float]:
        """返回当前黑板中可用于数值接地的数值集合。

        :return: 数值列表
        """
        return self.blackboard.numbers()

    def known_identifiers(self) -> list[str]:
        """返回当前黑板中已知的标识符。

        :return: 标识符列表
        """
        return self.blackboard.identifiers()

    @property
    def max_steps(self) -> int:
        """单次运行允许的最大步数。

        :return: 最大步数
        """
        return settings.max_agent_steps


__all__ = ["HarnessContext"]
