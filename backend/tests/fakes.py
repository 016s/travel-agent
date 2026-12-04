"""测试共用的假模型和假天气来源(文件名不以 test_ 开头,不会被 pytest 当成测试收集)。"""

import json
from collections.abc import AsyncIterator, Sequence
from datetime import date, timedelta
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel, agenerate_from_stream
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field, PrivateAttr

from app.weather import DayForecast, Forecast

# 一次模型调用的脚本:
#   str            -> 一段文字,作为一个分片整段给出
#   AIMessage      -> 文字(有的话)一个分片,再加收尾分片里的工具调用
#   BaseException  -> 这次调用直接抛出
#   list           -> 依次执行:str 是一个文字分片,异常则在那一刻抛出(流到一半失败)
Step = str | AIMessage | BaseException | list


class ScriptedChatModel(BaseChatModel):
    """按顺序返回预设回复的假聊天模型,并记录每次调用收到的消息和提供给模型的工具名。"""

    calls: list[list[BaseMessage]] = Field(default_factory=list, repr=False, exclude=True)
    tools_offered: list[list[str]] = Field(default_factory=list, repr=False, exclude=True)  # 每次调用提供的工具名
    _script: list[Step] = PrivateAttr(default_factory=list)

    def __init__(self, script: Sequence[Step]) -> None:
        super().__init__()
        self._script = list(script)

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def _next(self, messages: list[BaseMessage], kwargs: dict[str, Any]) -> Step:
        self.calls.append(list(messages))
        self.tools_offered.append([t["function"]["name"] for t in kwargs.get("tools") or []])
        if not self._script:
            raise AssertionError("ScriptedChatModel 的预设回复已用完")
        return self._script.pop(0)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise NotImplementedError("ScriptedChatModel 只支持异步调用")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        # 没有流式监听时走这里:复用同一份脚本,把分片合成一条消息
        return await agenerate_from_stream(self._astream(messages, stop=stop, **kwargs))

    async def _astream(
        self, messages, stop=None, run_manager=None, **kwargs
    ) -> AsyncIterator[ChatGenerationChunk]:
        step = self._next(messages, kwargs)
        for part in step if isinstance(step, list) else [step]:
            if isinstance(part, BaseException):
                raise part
            if isinstance(part, str):
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
                continue
            if part.content:
                yield ChatGenerationChunk(message=AIMessageChunk(content=part.content))
            if part.invalid_tool_calls:
                # 参数不合法(通常是被截断)的调用:真实模型把它们放在 invalid_tool_calls 里
                yield ChatGenerationChunk(
                    message=AIMessageChunk(
                        content="", invalid_tool_calls=part.invalid_tool_calls, chunk_position="last"
                    )
                )
            if part.tool_calls:
                yield ChatGenerationChunk(
                    message=AIMessageChunk(
                        content="",
                        tool_call_chunks=[
                            tool_call_chunk(
                                name=c["name"],
                                args=json.dumps(c["args"], ensure_ascii=False),
                                id=c["id"],
                                index=i,
                            )
                            for i, c in enumerate(part.tool_calls)
                        ],
                        chunk_position="last",
                        response_metadata=part.response_metadata,
                    )
                )


def tool_reply(*calls: tuple[str, str, dict], content: str = "") -> AIMessage:
    """脚本里的一条"模型要调用工具"的回复:tool_reply(("c1", "get_weather", {"city": "成都"}))。"""
    return AIMessage(
        content,
        tool_calls=[{"id": i, "name": n, "args": a, "type": "tool_call"} for i, n, a in calls],
    )

# 测试里"出发那天"和"第二天":永远是一周以后的日期。写死的日期总有一天会变成过去,
# 而天气查询会拦截整段已经过去的日期
DAY1 = (date.today() + timedelta(days=7)).isoformat()
DAY2 = (date.today() + timedelta(days=8)).isoformat()

# 第 i 个请求的日期对应第 i 行:(天气, 最低温, 最高温, 降水概率)
TABLE = [
    ("阴", 18.1, 26.4, 20),
    ("小雨", 17.0, 22.0, 80),
    ("晴", 15.0, 24.0, 0),
    ("多云", 14.0, 21.0, 10),
]


class FakeWeather:
    """不访问任何服务:按请求的日期返回 TABLE 里的预报,并记录每次调用。"""

    def __init__(self, error: Exception | None = None, place: str = "成都,四川,中国") -> None:
        self.error = error
        self.place = place
        self.calls: list[tuple[str, str | None, int]] = []

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        self.calls.append((city, start_date, days))
        if self.error is not None:
            raise self.error
        start = date.fromisoformat(start_date) if start_date else date.today()
        wanted = [(start + timedelta(days=i)).isoformat() for i in range(days)]
        rows = [
            DayForecast(d, *TABLE[i]) for i, d in enumerate(wanted) if i < len(TABLE)
        ]
        return Forecast(
            place=self.place,
            days=rows,
            unavailable=wanted[len(TABLE):],
            source="天气通",
        )
