"""LLM 适配层：多模型 Provider 抽象与格式转换。

- ``provider``：``ModelProvider`` ABC 及 Anthropic / OpenAI 兼容实现
- ``types``：``ToolCall`` / ``LLMResponse`` 共享数据结构
- ``response_parser`` / ``message_converter``：OpenAI 格式化与解析细节
"""

from .message_converter import (
    AnthropicToOpenAIMessageConverter,
    AnthropicToOpenAIToolConverter,
)
from .provider import ClaudeProvider, ModelProvider, OpenAICompatProvider
from .response_parser import OpenAIResponseParser
from .types import LLMResponse, ToolCall

__all__ = [
    "AnthropicToOpenAIMessageConverter",
    "AnthropicToOpenAIToolConverter",
    "ClaudeProvider",
    "LLMResponse",
    "ModelProvider",
    "OpenAICompatProvider",
    "OpenAIResponseParser",
    "ToolCall",
]
