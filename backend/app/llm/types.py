"""LLMClient 的统一数据格式。agent 只依赖这里和 LLMClient 协议,不依赖具体厂商。"""

from collections.abc import AsyncIterator
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field


class LLMError(Exception):
    """模型返回了无法解析的内容,或流中途报错。"""


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None  # role == "tool" 时,对应的调用 id


class ToolSpec(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


class LLMResponse(BaseModel):
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str | None = None


class TextDelta(BaseModel):
    text: str


# 流式输出:若干 TextDelta,最后一个元素是汇总后的 LLMResponse
StreamEvent = TextDelta | LLMResponse


class LLMClient(Protocol):
    async def complete(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> LLMResponse: ...

    def stream(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[StreamEvent]: ...
