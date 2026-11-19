from collections.abc import AsyncIterator

from .types import LLMResponse, Message, StreamEvent, TextDelta, ToolSpec


class FakeLLMClient:
    """测试用假客户端:按顺序返回预设回复,并记录收到的调用。"""

    def __init__(self, responses: list[LLMResponse | str]) -> None:
        self._responses = [
            LLMResponse(content=r, finish_reason="stop") if isinstance(r, str) else r
            for r in responses
        ]
        self.calls: list[list[Message]] = []
        self.tools_offered: list[list[str]] = []  # 每次调用时提供给模型的工具名

    def _next(self, messages: list[Message], tools: list[ToolSpec] | None = None) -> LLMResponse:
        self.calls.append(list(messages))
        self.tools_offered.append([t.name for t in tools or []])
        if not self._responses:
            raise AssertionError("FakeLLMClient 的预设回复已用完")
        return self._responses.pop(0)

    async def complete(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> LLMResponse:
        return self._next(messages, tools)

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[StreamEvent]:
        response = self._next(messages, tools)
        if response.content:
            yield TextDelta(text=response.content)
        yield response
