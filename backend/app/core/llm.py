"""大模型客户端：DeepSeek（OpenAI 兼容协议）+ 无 Key 时的演示降级模式。

本机 Python 环境没有安装 openai SDK，因此用标准库 ``urllib.request`` 直连
``/chat/completions``，保持"零新增依赖"。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

#: 抽取 JSON 对象的正则（模型可能返回带 ```json 包裹的内容）
JSON_BLOCK_RE = re.compile(r"\{.*\}", re.S)

#: 演示模式统一提示
MOCK_NOTICE = "[演示模式] 未配置 DEEPSEEK_API_KEY，返回确定性占位内容；在 .env 中填入 Key 后重启即可获得真实模型输出。"


@dataclass(slots=True)
class LLMResponse:
    """一次大模型调用的结果。"""

    content: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    mock: bool = False


class LLMClient:
    """统一的大模型调用入口。

    - 配置了 ``DEEPSEEK_API_KEY`` 时走 DeepSeek 官方 OpenAI 兼容接口；
    - 未配置时进入演示（mock）模式：返回调用方给定的确定性占位内容，保证链路可跑通。
    """

    def __init__(self) -> None:
        self.mock = not bool(settings.deepseek_api_key) or not settings.llm_mock_enabled

    @property
    def model(self) -> str:
        """当前使用的模型名。

        :return: 模型标识
        """
        return settings.llm_model

    # ---------- 内部实现 ----------

    def _post(self, payload: dict) -> dict:
        """向 OpenAI 兼容端点发起一次请求。

        :param payload: 请求体
        :return: 解析后的 JSON 响应
        :raises RuntimeError: 网络或协议错误
        """
        url = settings.deepseek_base_url.rstrip("/") + "/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {settings.deepseek_api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=settings.llm_timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:  # noqa: PERF203 - 需要区分错误类型
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise RuntimeError(f"大模型接口返回 HTTP {exc.code}: {detail}") from exc
        except Exception as exc:  # noqa: BLE001 - 网络异常统一转成 RuntimeError
            raise RuntimeError(f"大模型接口调用失败: {exc}") from exc

    @staticmethod
    def parse_json(raw: str) -> dict:
        """从模型输出中解析 JSON 对象（兼容 ```json 包裹与前后缀说明）。

        :param raw: 原始文本
        :return: 解析出的字典，失败时返回空字典
        """
        if not raw:
            return {}
        text = raw.strip()
        match = JSON_BLOCK_RE.search(text)
        if not match:
            return {}
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            logger.warning("大模型返回的 JSON 解析失败: %s", raw[:200])
            return {}
        return data if isinstance(data, dict) else {}

    # ---------- 对外接口 ----------

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        json_mode: bool = False,
        mock_content: str = "",
    ) -> LLMResponse:
        """同步对话接口。失败时按配置重试，最终抛出 RuntimeError。

        :param messages: 聊天消息列表
        :param temperature: 采样温度，缺省取全局配置
        :param max_tokens: 最大生成 token，缺省取全局配置
        :param model: 模型名，缺省取全局配置
        :param json_mode: 是否要求模型返回 JSON 对象
        :param mock_content: 演示模式下的确定性占位内容
        :return: 调用结果
        """
        if self.mock:
            return LLMResponse(content=mock_content or MOCK_NOTICE, model="mock", mock=True)

        payload: dict = {
            "model": model or settings.llm_model,
            "messages": messages,
            "temperature": settings.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens or settings.llm_max_tokens,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        last_error: Exception | None = None
        for attempt in range(settings.llm_max_retries + 1):
            try:
                data = self._post(payload)
                content = data["choices"][0]["message"].get("content") or ""
                usage = data.get("usage") or {}
                return LLMResponse(
                    content=content,
                    model=data.get("model") or payload["model"],
                    prompt_tokens=int(usage.get("prompt_tokens") or 0),
                    completion_tokens=int(usage.get("completion_tokens") or 0),
                )
            except Exception as exc:  # noqa: BLE001 - 重试后统一抛出
                last_error = exc
                logger.warning("大模型调用失败(第%s次): %s", attempt + 1, exc)
                if attempt < settings.llm_max_retries:
                    time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"大模型调用失败: {last_error}")

    def chat_json(self, messages: list[dict[str, str]], **kwargs) -> dict:
        """要求模型返回 JSON 对象；解析失败返回空字典而不抛异常。

        :param messages: 聊天消息列表
        :param kwargs: 透传给 :meth:`chat`
        :return: 解析出的字典
        """
        response = self.chat(messages, json_mode=True, **kwargs)
        return self.parse_json(response.content)

    def stream(self, messages: list[dict[str, str]], **kwargs) -> Iterator[str]:
        """流式输出，逐段 yield 增量文本。

        :param messages: 聊天消息列表
        :param kwargs: 透传给 :meth:`chat`
        :return: 文本增量迭代器
        """
        if self.mock:
            text = kwargs.get("mock_content") or MOCK_NOTICE
            for index in range(0, len(text), 24):
                yield text[index : index + 24]
            return

        payload: dict = {
            "model": kwargs.pop("model", None) or settings.llm_model,
            "messages": messages,
            "temperature": kwargs.pop("temperature", None),
            "max_tokens": kwargs.pop("max_tokens", None) or settings.llm_max_tokens,
            "stream": True,
        }
        request = urllib.request.Request(
            settings.deepseek_base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {settings.deepseek_api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=settings.llm_timeout) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if not chunk or chunk == "[DONE]":
                    continue
                try:
                    data = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                choices = data.get("choices") or []
                if not choices:
                    continue
                piece = (choices[0].get("delta") or {}).get("content")
                if piece:
                    yield piece


_client: LLMClient | None = None


def get_llm_client() -> LLMClient:
    """获取进程内单例 LLM 客户端。

    :return: 客户端实例
    """
    global _client
    if _client is None:
        _client = LLMClient()
    return _client


class AgentLLM:
    """给智能体用的模型端口：永不抛异常，失败时返回空结果。"""

    def __init__(self, client: LLMClient | None = None) -> None:
        self._client = client or get_llm_client()

    @property
    def mock(self) -> bool:
        """是否处于无 Key 的演示模式。

        :return: True 表示演示模式
        """
        return self._client.mock

    def json(
        self,
        messages: list[dict[str, str]],
        *,
        mock_content: str = "",
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> tuple[dict, int, int]:
        """调用模型并要求 JSON 输出。

        :param messages: 聊天消息列表
        :param mock_content: 演示模式下的占位内容（JSON 字符串）
        :param max_tokens: 最大生成 token
        :param temperature: 采样温度
        :return: (解析结果, prompt_tokens, completion_tokens)
        """
        try:
            response = self._client.chat(
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
                json_mode=True,
                mock_content=mock_content,
            )
        except Exception as exc:  # noqa: BLE001 - 智能体必须在模型失败时继续
            logger.warning("智能体 JSON 调用失败：%s", exc)
            return {}, 0, 0
        if self._client.mock and mock_content:
            return self._client.parse_json(mock_content), 0, 0
        return self._client.parse_json(response.content), response.prompt_tokens, response.completion_tokens

    def text(
        self,
        messages: list[dict[str, str]],
        *,
        mock_content: str = "",
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> tuple[str, int, int]:
        """调用模型生成文本。

        :param messages: 聊天消息列表
        :param mock_content: 演示模式下的占位内容
        :param max_tokens: 最大生成 token
        :param temperature: 采样温度
        :return: (文本, prompt_tokens, completion_tokens)
        """
        if self._client.mock and mock_content:
            return mock_content, 0, 0
        try:
            response = self._client.chat(
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
                mock_content=mock_content,
            )
        except Exception as exc:  # noqa: BLE001 - 智能体必须在模型失败时继续
            logger.warning("智能体文本调用失败：%s", exc)
            return "", 0, 0
        return response.content, response.prompt_tokens, response.completion_tokens


__all__ = ["LLMResponse", "LLMClient", "AgentLLM", "get_llm_client", "MOCK_NOTICE"]
