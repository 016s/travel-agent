"""agent 循环:把对话交给模型;模型调用 update_itinerary 时产生行程更新事件,
并把工具结果回传给模型,直到模型给出最终文字回复。"""

import logging
from collections.abc import AsyncIterator
from typing import Literal

from pydantic import BaseModel, ValidationError

from .itinerary import UPDATE_ITINERARY_TOOL, Itinerary
from .llm import LLMClient, LLMResponse, Message, TextDelta, ToolCall
from .weather import GET_WEATHER_TOOL, WeatherError, WeatherProvider, format_forecast

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "你是一个旅游规划助手,请用中文回答用户的问题。"
    "当用户想规划或修改行程时,调用 update_itinerary 工具提交完整的最新行程,"
    "不要只在文字里描述行程;仅回答旅游问题(签证、交通、美食、风俗等)时不要调用该工具,行程保持不变。"
    "用户第一次提出行程需求时,不要先问一堆问题:立即按默认假设(天数、人数、预算档位、出发日期等)"
    "生成一版草稿,并把每条假设写进 assumptions 字段;随后在回复中简短列出这些假设并追问用户确认或更正。"
    "有具体日期时,先调用 get_weather 查询目的地天气,再把每天的预报写进行程对应天的 weather 字段"
    "(来源只能是天气服务,不要自己编造);查询失败时,在回复里说明缺少天气数据,该天 weather 留空。"
    "用户更正假设时,调用工具提交更新后的行程,同步修改 assumptions(已被用户确认或更正的假设可以移除)。"
)

MAX_TOOL_ROUNDS = 5


class ItineraryUpdate(BaseModel):
    itinerary: Itinerary


class ToolActivity(BaseModel):
    """工具调用的进度提示,供前端显示"正在查询天气"之类的状态。"""

    name: str
    status: Literal["running", "done", "error"]
    label: str


AgentEvent = TextDelta | ItineraryUpdate | ToolActivity


async def _run_weather(
    call: ToolCall, weather: WeatherProvider
) -> AsyncIterator[ToolActivity | str]:
    """依次产出 ToolActivity,最后一个元素是回传给模型的结果文本。"""
    args = call.arguments
    city = str(args.get("city") or "").strip()
    label = f"正在查询{city}天气"
    yield ToolActivity(name=call.name, status="running", label=label)
    missing = f"请继续回复用户,并明确说明缺少{city}的天气数据,行程中不要编造天气。"
    if not city:
        yield ToolActivity(name=call.name, status="error", label=label)
        yield "错误:缺少 city 参数"
        return
    try:
        forecasts = await weather.forecast(city, args.get("start_date"), int(args.get("days") or 3))
    except (WeatherError, ValueError) as e:
        yield ToolActivity(name=call.name, status="error", label=label)
        yield f"错误:{e}。{missing}"
        return
    except Exception:
        logger.exception("天气工具异常")
        yield ToolActivity(name=call.name, status="error", label=label)
        yield f"错误:天气服务暂时不可用。{missing}"
        return
    yield ToolActivity(name=call.name, status="done", label=label)
    yield format_forecast(city, forecasts)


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
    llm: LLMClient,
    history: list[Message],
    current: Itinerary | None = None,
    weather: WeatherProvider | None = None,
) -> AsyncIterator[AgentEvent]:
    messages = [Message(role="system", content=_system_prompt(current)), *history]
    tools = [UPDATE_ITINERARY_TOOL, *([GET_WEATHER_TOOL] if weather else [])]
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
            if call.name == GET_WEATHER_TOOL.name and weather is not None:
                result = ""
                async for item in _run_weather(call, weather):
                    if isinstance(item, ToolActivity):
                        yield item
                    else:
                        result = item
                messages.append(Message(role="tool", content=result, tool_call_id=call.id))
                continue
            update, result = _run_tool(call)
            if update is not None:
                yield update
            messages.append(Message(role="tool", content=result, tool_call_id=call.id))
