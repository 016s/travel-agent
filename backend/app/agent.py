"""agent 循环:把对话交给模型;模型调用 update_itinerary 时产生行程更新事件,
并把工具结果回传给模型,直到模型给出最终文字回复。"""

from collections.abc import AsyncIterator

from pydantic import BaseModel, ValidationError

from .itinerary import UPDATE_ITINERARY_TOOL, Itinerary
from .llm import LLMClient, LLMResponse, Message, TextDelta, ToolCall

SYSTEM_PROMPT = (
    "你是一个旅游规划助手,请用中文回答用户的问题。"
    "当用户想规划或修改行程时,调用 update_itinerary 工具提交完整的最新行程,"
    "不要只在文字里描述行程;仅回答旅游问题时不要调用该工具。"
)

MAX_TOOL_ROUNDS = 5


class ItineraryUpdate(BaseModel):
    itinerary: Itinerary


AgentEvent = TextDelta | ItineraryUpdate


def _run_tool(call: ToolCall) -> tuple[ItineraryUpdate | None, str]:
    """返回 (行程更新事件, 回传给模型的工具结果文本)。"""
    if call.name != UPDATE_ITINERARY_TOOL.name:
        return None, f"错误:未知工具 {call.name}"
    try:
        itinerary = Itinerary.model_validate(call.arguments)
    except ValidationError as e:
        return None, f"错误:行程参数不合法,请修正后重试。{e}"
    return ItineraryUpdate(itinerary=itinerary), "行程已更新"


def _system_prompt(current: Itinerary | None) -> str:
    if current is None:
        return SYSTEM_PROMPT
    return (
        f"{SYSTEM_PROMPT}\n\n"
        "当前行程(用户面板上正在显示的内容,修改时在此基础上调整,未被要求改动的部分保持不变):\n"
        f"{current.model_dump_json(exclude_none=True)}"
    )


async def run_agent(
    llm: LLMClient, history: list[Message], current: Itinerary | None = None
) -> AsyncIterator[AgentEvent]:
    messages = [Message(role="system", content=_system_prompt(current)), *history]
    tools = [UPDATE_ITINERARY_TOOL]
    for _ in range(MAX_TOOL_ROUNDS):
        response: LLMResponse | None = None
        async for event in llm.stream(messages, tools):
            if isinstance(event, TextDelta):
                yield event
            else:
                response = event
        if response is None or not response.tool_calls:
            return
        messages.append(
            Message(role="assistant", content=response.content, tool_calls=response.tool_calls)
        )
        for call in response.tool_calls:
            update, result = _run_tool(call)
            if update is not None:
                yield update
            messages.append(Message(role="tool", content=result, tool_call_id=call.id))
