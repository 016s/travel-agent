"""agent 循环:把对话交给模型;模型调用 update_itinerary 时产生行程更新事件,
并把工具结果回传给模型,直到模型给出最终文字回复。"""

import logging
from datetime import date, timedelta
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ValidationError

from .itinerary import (
    UPDATE_ITINERARY_TOOL,
    DayWeather,
    Itinerary,
    weather_by_date,
    with_verified_travel,
    without_map_claims,
    with_weather,
)
from .llm import LLMClient, LLMResponse, Message, TextDelta, ToolCall
from .maps import (
    GET_ROUTE_TOOL,
    MODE_LABEL,
    NO_COVERAGE_TEXT,
    SEARCH_PLACES_TOOL,
    MapError,
    MapProvider,
    NoCoverageError,
    format_places,
    format_route,
)
from .weather import (
    GET_WEATHER_TOOL,
    WeatherDateInPast,
    WeatherError,
    WeatherProvider,
    format_forecast,
    parse_date,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "你是一个国内旅游规划助手,请用中文回答用户的问题。你只规划中国境内的行程(含港澳台)。"
    "用户想去境外时:不要规划行程,不要调用 update_itinerary,友好地说明目前只支持国内行程,"
    "并按他想要的风格(海岛、古城、美食、雪景等)推荐 2 到 3 个国内目的地,问他想不想改去其中一个。"
    "当用户想规划或修改行程时,调用 update_itinerary 工具提交完整的最新行程,"
    "不要只在文字里描述行程;仅回答旅游问题(签证、交通、美食、风俗等)时不要调用该工具,行程保持不变。"
    "用户第一次提出行程需求时,不要先问一堆问题:立即按默认假设(天数、人数、预算档位、出发日期等)"
    "生成一版草稿,并把每条假设写进 assumptions 字段;随后在回复中简短列出这些假设并追问用户确认或更正。"
    "有具体日期时,先调用 get_weather 查询目的地天气,再提交行程;每天的天气由系统按日期自动填入行程,"
    "你不需要也不要自己写天气;查询失败或日期超出预报范围时,在回复里说明缺少天气数据。"
    "目的地在中国境内时,用 search_places 搜索景点、用 get_route 查询相邻地点之间的交通方式和耗时,"
    "把结果填进条目的 place、transport、travel_minutes,source 填 map;"
    "source=map 条目的 transport 和 travel_minutes 只能填 get_route 查到的值,没查到就留空,"
    "不要自己估算(系统会清掉没有查询依据的数字);"
    "工具返回无实时地图数据时:地点在境内(如台湾)就用你自己的知识规划,source 填 model 并把条目的 "
    "no_map_data 设为 true,回复里说明这部分没有实时地图数据;地点在境外就按上面的规则婉拒;"
    "地图查询失败时,在回复里说明缺少地图数据,不要编造路程耗时。"
    "用户更正假设时,调用工具提交更新后的行程,同步修改 assumptions(已被用户确认或更正的假设可以移除)。"
)

# 查询(天气、景点、路线)最多用这么多轮;之后只允许提交行程并回复,否则模型可能把轮数
# 全花在查询上,用户既看不到行程也得不到总结。多出来的 2 轮:提交行程 + 文字回复。
MAX_LOOKUP_ROUNDS = 6
MAX_TOOL_ROUNDS = MAX_LOOKUP_ROUNDS + 2
MAPS_UNAVAILABLE_NOTICE = (
    "地图工具当前不可用(没有配置):所有条目都按你自己的知识规划,source 填 model,"
    "no_map_data 设为 true,并在回复里告诉用户这份行程没有实时地图数据。"
)
WEATHER_UNAVAILABLE_NOTICE = (
    "天气工具当前不可用(没有配置):不要尝试查询天气,行程里不要写任何天气,"
    "并在回复里告诉用户这份行程没有天气预报。"
)
LOOKUPS_EXHAUSTED_NOTICE = (
    "查询次数已用完,不要再查询。请基于已经查到的信息,立即调用 update_itinerary 提交完整行程,"
    "然后回复用户;没有查到的数据(天气、路程耗时)如实说明缺失。"
)


class ItineraryUpdate(BaseModel):
    itinerary: Itinerary


class ToolActivity(BaseModel):
    """工具调用的进度提示,供前端显示"正在查询天气"之类的状态。"""

    name: str
    status: Literal["running", "done", "error"]
    label: str


AgentEvent = TextDelta | ItineraryUpdate | ToolActivity


@dataclass
class TurnFacts:
    """本轮对话里工具查到的事实。提交行程时由服务端据此填写或校验,不信任模型转抄。"""

    weather: dict[str, DayWeather] = field(default_factory=dict)  # 日期 -> 天气
    route_minutes: set[int] = field(default_factory=set)  # get_route 返回过的耗时(分钟)


@dataclass
class ExternalTool:
    """一个查询外部服务的工具:label 是前端看到的活动提示,fetch 返回回传给模型的文本。"""

    name: str
    label: str
    subject: str  # 失败时告诉用户缺少什么数据,例如 "成都的天气"
    fetch: Callable[[], Awaitable[str]]


def _external_tool(
    call: ToolCall,
    weather: WeatherProvider | None,
    maps: MapProvider | None,
    facts: TurnFacts,
) -> ExternalTool | None:
    args = call.arguments
    city = str(args.get("city") or "").strip()
    if call.name == GET_WEATHER_TOOL.name and weather is not None:
        return ExternalTool(
            name=call.name,
            label=f"正在查询{city}天气",
            subject=f"{city}的天气",
            fetch=lambda: _fetch_weather(weather, city, args, facts),
        )
    if call.name == SEARCH_PLACES_TOOL.name and maps is not None:
        keyword = str(args.get("keyword") or "").strip()
        return ExternalTool(
            name=call.name,
            label=f"正在查询{city}的{keyword}",
            subject=f"{city}的地图",
            fetch=lambda: _fetch_places(maps, city, keyword),
        )
    if call.name == GET_ROUTE_TOOL.name and maps is not None:
        return ExternalTool(
            name=call.name,
            label=f"正在查询{city}的路线",
            subject=f"{city}的地图",
            fetch=lambda: _fetch_route(maps, city, args, facts),
        )
    return None


async def _fetch_weather(
    weather: WeatherProvider, city: str, args: dict, facts: TurnFacts
) -> str:
    days = int(args.get("days") or 3)
    today = date.today()
    start = parse_date(args.get("start_date"), today)
    if start + timedelta(days=max(days, 1) - 1) < today:
        # 整段日期都过去了,多半是年份写错(模型常用去年)。明确告诉它今天是几号,让它改正后重查
        raise WeatherDateInPast(
            f"起始日期 {start.isoformat()} 已经过去(今天是 {today.isoformat()}),"
            "请检查年份是不是写错了,用正确的日期重新查询"
        )
    forecast = await weather.forecast(city, args.get("start_date"), days)
    # 记下本轮查到的预报,之后提交行程时由服务端按日期填入
    for f in forecast.days:
        facts.weather[f.date] = DayWeather(
            summary=f.summary,
            temp_min=f.temp_min,
            temp_max=f.temp_max,
            precipitation_probability=f.precipitation_probability,
        )
    return format_forecast(city, forecast)


async def _fetch_places(maps: MapProvider, city: str, keyword: str) -> str:
    try:
        return format_places(city, await maps.search_places(city, keyword))
    except NoCoverageError:
        return NO_COVERAGE_TEXT.format(city=city)


async def _fetch_route(maps: MapProvider, city: str, args: dict, facts: TurnFacts) -> str:
    origin, destination = str(args.get("origin") or ""), str(args.get("destination") or "")
    mode = args.get("mode") or "transit"
    if mode not in MODE_LABEL:
        raise ValueError(f"不支持的出行方式 {mode}")
    try:
        route = await maps.route(city, origin, destination, mode)
        facts.route_minutes.add(route.minutes)
        return format_route(origin, destination, route)
    except NoCoverageError:
        return NO_COVERAGE_TEXT.format(city=city)


async def _run_external(tool: ExternalTool) -> AsyncIterator[ToolActivity | str]:
    """依次产出 ToolActivity,最后一个元素是回传给模型的结果文本。失败时降级,不抛出。"""
    def activity(status: Literal["running", "done", "error"]) -> ToolActivity:
        return ToolActivity(name=tool.name, status=status, label=tool.label)

    yield activity("running")
    missing = f"请继续回复用户,并明确说明缺少{tool.subject}数据,不要编造这部分内容。"
    try:
        text = await tool.fetch()
    except WeatherDateInPast as e:
        logger.warning("工具 %s 失败:%s", tool.name, e)
        yield activity("error")
        yield f"错误:{e}。"  # 不让模型当成"没有数据":它应该改正日期重查
        return
    except (WeatherError, MapError, ValueError) as e:
        logger.warning("工具 %s 失败:%s", tool.name, e)  # 这些异常的文案由我们自己写,不含密钥
        yield activity("error")
        yield f"错误:{e}。{missing}"
        return
    except Exception:
        logger.exception("外部工具异常")
        yield activity("error")
        yield f"错误:服务暂时不可用。{missing}"
        return
    yield activity("done")
    yield text


def _run_tool(
    call: ToolCall, facts: TurnFacts, current: Itinerary | None, maps_available: bool = True
) -> tuple[ItineraryUpdate | None, str]:
    """返回 (行程更新事件, 回传给模型的工具结果文本)。

    每天的天气由服务端填:本轮查到的预报优先;其次是面板上已有的同日期天气
    (仅当目的地没变);都没有就留空。模型自己写的天气一律丢弃。
    """
    if call.name != UPDATE_ITINERARY_TOOL.name:
        return None, f"错误:未知工具 {call.name}"
    try:
        itinerary = Itinerary.model_validate(call.arguments)
    except ValidationError as e:
        return None, f"错误:行程参数不合法,请修正后重试。{e}"
    carried = (
        weather_by_date(current) if current and current.destination == itinerary.destination else {}
    )
    itinerary = with_weather(itinerary, {**carried, **facts.weather})
    itinerary = with_verified_travel(itinerary, facts.route_minutes, current)
    if not maps_available:
        itinerary = without_map_claims(itinerary)
    return ItineraryUpdate(itinerary=itinerary), "行程已更新"


_WEEKDAYS = "一二三四五六日"


def _today_line() -> str:
    """模型不知道当前日期,用户说"11月20号""下周三"时没法确定年份和具体日子。"""
    today = date.today()
    return f"今天是 {today.isoformat()}(星期{_WEEKDAYS[today.weekday()]});用户没说年份时按最近的将来日期理解。"


def _system_prompt(
    current: Itinerary | None, maps_available: bool = True, weather_available: bool = True
) -> str:
    base = f"{_today_line()}\n{SYSTEM_PROMPT}"
    if not maps_available:
        base += f"\n{MAPS_UNAVAILABLE_NOTICE}"
    if not weather_available:
        base += f"\n{WEATHER_UNAVAILABLE_NOTICE}"
    if current is None:
        return base
    return (
        f"{base}\n\n"
        "当前行程(用户面板上正在显示的内容,修改时在此基础上调整,未被要求改动的部分保持不变):\n"
        f"{current.model_dump_json(exclude_none=True)}"
    )


async def run_agent(
    llm: LLMClient,
    history: list[Message],
    current: Itinerary | None = None,
    weather: WeatherProvider | None = None,
    maps: MapProvider | None = None,
) -> AsyncIterator[AgentEvent]:
    messages = [Message(role="system", content=_system_prompt(current, maps is not None, weather is not None)), *history]
    tools = [
        UPDATE_ITINERARY_TOOL,
        *([GET_WEATHER_TOOL] if weather else []),
        *([SEARCH_PLACES_TOOL, GET_ROUTE_TOOL] if maps else []),
    ]
    facts = TurnFacts()
    for round_index in range(MAX_TOOL_ROUNDS):
        lookups_allowed = round_index < MAX_LOOKUP_ROUNDS
        if round_index == MAX_LOOKUP_ROUNDS:
            messages.append(Message(role="system", content=LOOKUPS_EXHAUSTED_NOTICE))
        response: LLMResponse | None = None
        async for event in llm.stream(messages, tools if lookups_allowed else [UPDATE_ITINERARY_TOOL]):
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
            if not lookups_allowed and call.name != UPDATE_ITINERARY_TOOL.name:
                messages.append(
                    Message(role="tool", content="错误:查询次数已用完,请直接提交行程。", tool_call_id=call.id)
                )
                continue
            external = _external_tool(call, weather, maps, facts)
            if external is not None:
                result = ""
                async for item in _run_external(external):
                    if isinstance(item, ToolActivity):
                        yield item
                    else:
                        result = item
                messages.append(Message(role="tool", content=result, tool_call_id=call.id))
                continue
            update, result = _run_tool(call, facts, current, maps is not None)
            if update is not None:
                yield update
            messages.append(Message(role="tool", content=result, tool_call_id=call.id))
