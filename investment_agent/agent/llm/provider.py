"""LLM Provider 抽象层：共享数据类型 + 多模型适配器。

数据类型（ToolCall, LLMResponse）定义在 types.py，供 engine / tool_executor 等模块共用。
ModelProvider ABC 定义统一接口，ClaudeProvider 和 OpenAICompatProvider
分别对接 Anthropic SDK 和 OpenAI Chat Completions 格式。
"""

import logging
from abc import ABC, abstractmethod
from typing import Any

from ..constants import ProviderType, StopReason
from .message_converter import AnthropicToOpenAIMessageConverter, AnthropicToOpenAIToolConverter
from .response_parser import OpenAIResponseParser
from .types import LLMResponse, ToolCall

_log = logging.getLogger(__name__)


class ToolChoiceUnsupportedError(RuntimeError):
    """The configured model endpoint rejected the requested tool_choice mode."""


def _looks_like_tool_choice_error(message: str) -> bool:
    text = (message or "").lower()
    return (
        "tool_choice" in text
        or "tool choice" in text
        or "function calling" in text
        or ("tools" in text and "not support" in text)
        or ("tools" in text and "unsupported" in text)
    )


def _build_anthropic_http_client():
    """构造忽略系统代理环境变量的 Anthropic HTTP client。"""
    from anthropic import DefaultAsyncHttpxClient

    return DefaultAsyncHttpxClient(trust_env=False)


def _build_openai_http_client():
    """构造忽略系统代理环境变量的 OpenAI HTTP client。"""
    from openai import DefaultAsyncHttpxClient

    return DefaultAsyncHttpxClient(trust_env=False)


# ── Provider 基类 ───────────────────────────────────────────────────────────

class ModelProvider(ABC):
    """多模型抽象层基类：ClaudeProvider / OpenAICompatProvider 继承此接口"""

    # 定价信息（由 app 层工厂方法设置）
    input_price: float | None = None
    output_price: float | None = None
    currency: str = "USD"
    cache_read_price: float | None = None       # 缓存命中价格（每百万 token）
    cache_creation_price: float | None = None   # 缓存写入价格（每百万 token）

    # 是否支持显式 cache_control: { type: "ephemeral" } 标记
    supports_cache_control: bool = False

    # Think Mode（DeepSeek 等 OpenAI 兼容模型）
    supports_thinking: bool = False
    thinking_enabled: bool | None = None  # None=不发送；True/False=显式开关
    reasoning_effort: str | None = None

    def convert_messages(self, messages: list[dict]) -> list[dict]:
        """格式转换：Anthropic 原生格式无需转换，OpenAI 需要转换。

        公开 API，供 engine 等外部组件调用。
        """
        return messages

    # 保留 protected 别名，向后兼容
    _convert_messages = convert_messages

    @abstractmethod
    async def chat(
        self,
        messages: list[dict],
        system: str = "",
        tools: list[dict] | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        tool_choice: str | None = None,
        thinking: bool | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse: ...


# ── Anthropic Claude ────────────────────────────────────────────────────────

class ClaudeProvider(ModelProvider):
    provider_type = ProviderType.ANTHROPIC
    supports_cache_control = True

    def __init__(self, api_key: str, model: str = "claude-sonnet-4-6"):
        import anthropic
        self.client = anthropic.AsyncAnthropic(
            api_key=api_key or None,
            http_client=_build_anthropic_http_client(),
        )
        self.model = model

    async def chat(
        self, messages, system="", tools=None, max_tokens=4096,
        temperature=0.7, tool_choice=None, thinking=None, reasoning_effort=None,
    ) -> LLMResponse:
        # Anthropic ephemeral 缓存标记：确保 system 和 tools 被正确标记
        # thinking / reasoning_effort：本期 Claude extended thinking 不做，参数忽略
        system = self._ensure_cache_markers(system)
        if tools:
            tools = self._ensure_tools_cache(tools)

        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": messages,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
            if tool_choice == "required":
                kwargs["tool_choice"] = {"type": "any"}
            elif tool_choice == "auto":
                kwargs["tool_choice"] = {"type": "auto"}
            elif tool_choice == "none":
                kwargs["tool_choice"] = {"type": "none"}
        if temperature is not None:
            kwargs["temperature"] = temperature

        try:
            resp = await self.client.messages.create(**kwargs)
        except Exception as exc:
            if tool_choice and _looks_like_tool_choice_error(str(exc)):
                raise ToolChoiceUnsupportedError(str(exc)) from exc
            raise

        # 解析 Anthropic content blocks
        content = ""
        tool_calls = []
        raw_tool_call_count = 0
        for block in resp.content:
            if block.type == "text":
                content = block.text
            elif block.type == "tool_use":
                raw_tool_call_count += 1
                tool_calls.append(ToolCall(id=block.id, name=block.name, input=block.input))

        # 提取缓存命中指标
        usage = resp.usage
        cache_read = getattr(usage, 'cache_read_input_tokens', 0) or 0
        cache_creation = getattr(usage, 'cache_creation_input_tokens', 0) or 0

        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            stop_reason=resp.stop_reason or StopReason.END_TURN,
            cache_read_tokens=cache_read,
            cache_creation_tokens=cache_creation,
            raw_tool_call_count=raw_tool_call_count,
        )

    @staticmethod
    def _ensure_cache_markers(system) -> Any:
        """确保 system prompt 有 ephemeral 缓存标记。

        - str → 转为带 cache_control 的 content block 列表
        - list[dict] → 原样返回（ContextManager 已处理）
        """
        if isinstance(system, str) and system:
            return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        return system

    @staticmethod
    def _ensure_tools_cache(tools: list[dict]) -> list[dict]:
        """确保最后一个 tool 有 ephemeral 缓存标记。"""
        tools = list(tools)
        if tools and "cache_control" not in tools[-1]:
            tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}
        return tools


# ── OpenAI 兼容接口（DeepSeek / Qwen / Ollama / vLLM 等）────────────────

class OpenAICompatProvider(ModelProvider):
    provider_type = ProviderType.OPENAI
    supports_cache_control = False  # 由 config_factory 根据 DB 配置动态设置

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1"):
        from openai import AsyncOpenAI
        self.client = AsyncOpenAI(
            api_key=api_key or None,
            base_url=base_url,
            http_client=_build_openai_http_client(),
        )
        self.model = model

    def convert_messages(self, messages: list[dict]) -> list[dict]:
        """将 Anthropic 格式的消息列表转换为 OpenAI Chat Completions 格式。"""
        return AnthropicToOpenAIMessageConverter.convert(messages)

    async def chat(
        self, messages, system="", tools=None, max_tokens=4096,
        temperature=0.7, tool_choice=None, thinking=None, reasoning_effort=None,
    ) -> LLMResponse:
        all_messages = []
        if system:
            # 若 system 是 Anthropic content block 列表（如 cache strategy 处理过），提取纯文本
            if isinstance(system, list):
                system = self._flatten_system_blocks(system)
            sys_msg: dict[str, Any] = {"role": "system", "content": system}
            if self.supports_cache_control:
                sys_msg["cache_control"] = {"type": "ephemeral"}
            all_messages.append(sys_msg)
        all_messages.extend(messages)

        # 在 system 之后的第一条消息上标记缓存断点，确保前缀稳定可复用
        if self.supports_cache_control and all_messages:
            for msg in all_messages:
                if msg.get("role") != "system" and "cache_control" not in msg:
                    msg["cache_control"] = {"type": "ephemeral"}
                    break

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": all_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            converted_tools = AnthropicToOpenAIToolConverter.convert(tools)
            if self.supports_cache_control and converted_tools:
                converted_tools[-1]["cache_control"] = {"type": "ephemeral"}
            kwargs["tools"] = converted_tools
            if tool_choice:
                kwargs["tool_choice"] = tool_choice

        # Think Mode：请求级 thinking 优先于实例默认；None 表示不发送该参数
        think_flag = thinking if thinking is not None else self.thinking_enabled
        if think_flag is not None:
            extra_body = dict(kwargs.get("extra_body") or {})
            extra_body["thinking"] = {
                "type": "enabled" if think_flag else "disabled",
            }
            kwargs["extra_body"] = extra_body
            if think_flag:
                effort = (
                    (reasoning_effort or "").strip()
                    or (self.reasoning_effort or "").strip()
                    or None
                )
                if effort:
                    kwargs["reasoning_effort"] = effort

        try:
            resp = await self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            if tool_choice and _looks_like_tool_choice_error(str(exc)):
                raise ToolChoiceUnsupportedError(str(exc)) from exc
            raise
        return OpenAIResponseParser.parse(resp, self.model)

    @staticmethod
    def _flatten_system_blocks(blocks: list) -> str:
        """从 Anthropic 风格的 content block 列表中提取纯文本。"""
        parts: list[str] = []
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "text":
                parts.append(str(b.get("text", "")))
        return "\n".join(parts)
