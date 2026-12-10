"""agent 的工具执行逻辑:外部查询工具(天气、景点、周边、路线、耗时矩阵、跨城交通、联网搜索)和 update_itinerary。

LangGraph 的 tools 节点调用这里的函数。工具失败一律降级成回传给模型的文字,不抛出,
这样一次查询失败不会中断整轮对话。
"""

import logging
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ValidationError

from .itinerary import (
    DayWeather,
    Itinerary,
    lost_sources,
    same_item_layout,
    weather_by_date,
    with_checked_legs,
    with_verified_links,
    with_travel_kept,
    without_claimed_locks,
    with_user_marks,
    with_user_text_kept,
    with_verified_facts,
    with_verified_travel,
    without_map_claims,
    with_weather,
)
from .maps import (
    GET_INTERCITY_ROUTE_TOOL,
    GET_ROUTE_TOOL,
    GET_TRAVEL_MATRIX_TOOL,
    MATRIX_MODES,
    MODE_LABEL,
    NEARBY_MAX_RADIUS,
    NO_COVERAGE_TEXT,
    SEARCH_NEARBY_TOOL,
    SEARCH_PLACES_TOOL,
    MapError,
    MapProvider,
    AreaTooBroadError,
    NoCoverageError,
    format_intercity,
    format_matrix,
    format_nearby,
    format_places,
    format_route,
)
from .meituan import SEARCH_MEITUAN_TOOL, MeituanError, MeituanSearch, format_meituan
from .websearch import (
    FETCH_PAGE_TOOL,
    WEB_SEARCH_TOOL,
    SearchError,
    SearchResult,
    WebSearch,
    find_source,
    format_page,
    mentions_place,
    format_results,
    is_official,
    search_official_first,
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


class ItineraryUpdate(BaseModel):
    itinerary: Itinerary


class ToolActivity(BaseModel):
    """工具调用的进度提示,供前端显示"正在查询天气"之类的状态。"""

    name: str
    status: Literal["running", "done", "error"]
    label: str


@dataclass
class TurnFacts:
    """本轮对话里工具查到的事实。提交行程时由服务端据此填写或校验,不信任模型转抄。"""

    weather: dict[str, DayWeather] = field(default_factory=dict)  # 日期 -> 天气
    route_minutes: set[int] = field(default_factory=set)  # get_route 返回过的耗时(分钟)
    sources: dict[str, SearchResult] = field(default_factory=dict)  # 链接 -> 本轮 web_search 搜到过的结果
    pages: dict[str, str] = field(default_factory=dict)  # 链接 -> 本轮 fetch_page 读过的原文,核对数字用
    links: dict[str, tuple[str, str | None]] = field(default_factory=dict)  # 链接 -> (标题, 站点名):本轮 search_meituan 搜到过的


MAX_VERIFY_FETCHES = 8
MAX_PARALLEL_VERIFY = 4


async def read_pages_for_facts(args: dict[str, Any], facts: TurnFacts, web_search: WebSearch | None) -> None:
    """提交行程前,把「摘要里没写地点名」的来源页面读一遍原文(并发,最多 MAX_VERIFY_FETCHES 个),
    存进 facts.pages,让 with_verified_facts 能核对页面是不是真的在讲这个地点。读不到的就不核对(不拦)。
    搜索摘要只有几百字,常常没提地名,只看摘要会误伤正确的来源。"""
    if web_search is None:
        return
    wanted: list[str] = []
    for day in args.get("days") or []:
        for item in (day.get("items") or []) if isinstance(day, dict) else []:
            if not isinstance(item, dict):
                continue
            place = str(item.get("place") or "")
            for fact in item.get("facts") or []:
                url = fact.get("url") if isinstance(fact, dict) else None
                hit = find_source(facts.sources, url) if isinstance(url, str) else None
                if hit is None or hit[0] in facts.pages or hit[0] in wanted:
                    continue
                r = hit[1]
                if not mentions_place(place, r.title, r.summary, r.snippet):
                    wanted.append(hit[0])
    gate = asyncio.Semaphore(MAX_PARALLEL_VERIFY)

    async def read(url: str) -> None:
        async with gate:
            try:
                facts.pages[url] = (await web_search.fetch(url)).content
            except Exception:  # noqa: BLE001 — 读不到只是没法核对,不影响提交
                logger.info("核对来源时读不到页面,不核对:%s", urlparse(url).netloc)

    await asyncio.gather(*(read(u) for u in wanted[:MAX_VERIFY_FETCHES]))


def known_links(facts: TurnFacts) -> dict[str, tuple[str, str | None]]:
    """本轮搜到过的、可以挂在条目下面当「了解更多」的链接:search_meituan 的结果,加上 web_search 的结果。
    条目上的链接只认这些(见 itinerary.with_verified_links),模型自己编的会被丢掉。"""
    found = {url: (r.title, r.site_name) for url, r in facts.sources.items()}
    found.update(facts.links)
    return found


@dataclass
class ExternalTool:
    """一个查询外部服务的工具:label 是前端看到的活动提示,fetch 返回回传给模型的文本。"""

    name: str
    label: str
    subject: str  # 失败时告诉用户缺少什么数据,例如 "成都的天气"
    fetch: Callable[[], Awaitable[str]]
    on_failure: str = ""  # 失败时额外告诉模型怎么办(比如现实信息写「未确认」)


def external_tool(
    name: str,
    args: dict[str, Any],
    weather: WeatherProvider | None,
    maps: MapProvider | None,
    facts: TurnFacts,
    web_search: WebSearch | None = None,
    meituan: MeituanSearch | None = None,
) -> ExternalTool | None:
    """按工具名找到对应的外部查询;没有这个工具或对应服务没配置时返回 None。"""
    city = str(args.get("city") or "").strip()
    if name == SEARCH_MEITUAN_TOOL.name and meituan is not None:
        query = str(args.get("query") or "").strip()
        return ExternalTool(
            name=name,
            label=f"正在查询美团和大众点评:{city}{query[:24]}",
            subject="美团和大众点评",
            fetch=lambda: _fetch_meituan(meituan, city, query, facts),
            on_failure="可以改用 web_search 或地图查询,或者请用户自己去大众点评、美团上看,不要编造商家、评分、价格。",
        )
    if name == WEB_SEARCH_TOOL.name and web_search is not None:
        query = str(args.get("query") or "").strip()
        general = args.get("general") is True
        return ExternalTool(
            name=name,
            label=f"正在联网搜索:{query[:30]}",
            subject="联网搜索",
            fetch=lambda: _fetch_web(web_search, query, facts, general),
            on_failure=(
                "这次没能联网查到,请如实告诉用户没有查到最新信息;凭已有知识回答的内容要提醒这可能不是最新的。"
                if general
                else "这次没能查证,相关的开放时间、门票、闭馆信息在条目的 facts 里写「未确认」,不要凭印象填。"
            ),
        )
    if name == FETCH_PAGE_TOOL.name and web_search is not None:
        url = str(args.get("url") or "").strip()
        try:
            start = int(args.get("start") or 0)
        except (TypeError, ValueError):
            start = 0
        host = urlparse(url).hostname or url[:30]
        return ExternalTool(
            name=name,
            label=f"正在读取网页:{host}",
            subject="网页原文",
            fetch=lambda: _fetch_page(web_search, url, start, facts),
            on_failure="读不到原文时,以搜索结果的摘要为准;摘要不足以确认的信息,在条目的 facts 里写「未确认」。",
        )
    if name == GET_WEATHER_TOOL.name and weather is not None:
        return ExternalTool(
            name=name,
            label=f"正在查询{city}天气",
            subject=f"{city}的天气",
            fetch=lambda: _fetch_weather(weather, city, args, facts),
        )
    if name == SEARCH_PLACES_TOOL.name and maps is not None:
        keyword = str(args.get("keyword") or "").strip()
        return ExternalTool(
            name=name,
            label=f"正在查询{city}的{keyword}",
            subject=f"{city}的地图",
            fetch=lambda: _fetch_places(maps, city, keyword),
        )
    if name == GET_ROUTE_TOOL.name and maps is not None:
        return ExternalTool(
            name=name,
            label=f"正在查询{city}的路线",
            subject=f"{city}的地图",
            fetch=lambda: _fetch_route(maps, city, args, facts),
        )
    if name == SEARCH_NEARBY_TOOL.name and maps is not None:
        place = str(args.get("place") or "").strip()
        keyword = str(args.get("keyword") or "").strip()
        return ExternalTool(
            name=name,
            label=f"正在查询{place}周边的{keyword}",
            subject=f"{place}周边的地图",
            fetch=lambda: _fetch_nearby(maps, city, place, keyword, args),
        )
    if name == GET_TRAVEL_MATRIX_TOOL.name and maps is not None:
        return ExternalTool(
            name=name,
            label=f"正在比较{city}几个地点之间的路程",
            subject=f"{city}的地图",
            fetch=lambda: _fetch_matrix(maps, city, args),
        )
    if name == GET_INTERCITY_ROUTE_TOOL.name and maps is not None:
        origin = str(args.get("origin_city") or "").strip()
        destination = str(args.get("destination_city") or "").strip()
        return ExternalTool(
            name=name,
            label=f"正在查询{origin}到{destination}的交通",
            subject=f"{origin}到{destination}的交通",
            fetch=lambda: _fetch_intercity(maps, origin, destination),
            on_failure="可以用 web_search 查车次,或者请用户自己确认,不要编造车次和票价。",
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


async def _fetch_meituan(meituan: MeituanSearch, city: str, query: str, facts: TurnFacts) -> str:
    if not city:
        raise ValueError("city 不能为空:请填要查的中国城市名,如「成都」")
    if not query:
        raise ValueError("query 不能为空:请用一句话说清楚要查什么")
    result = await meituan.query(city, query[:200])
    logger.info("美团查询 城市=%r 问题=%r 链接 %d 个", city, query[:60], len(result.links))
    for link in result.links:
        facts.links.setdefault(link.url, (link.title, None))  # 记下本轮搜到过的链接,提交行程时「了解更多」只认这些
    return format_meituan(city, query, result)


async def _fetch_web(web_search: WebSearch, query: str, facts: TurnFacts, general: bool = False) -> str:
    if not query:
        raise ValueError("搜索词不能为空")
    shown = query[:80]
    try:
        # 一般问题(新闻、新品、价格……)不是景点的行程信息:不先限定政府网站,搜一次全网就够了
        results = await (web_search.search(query) if general else search_official_first(web_search, query))
    except SearchError as e:
        # 记下失败的搜索词和原因类型(不含密钥),方便之后看哪类查询经常失败
        logger.info("联网搜索失败 查询=%r 原因=%s", shown, e.kind)
        raise
    logger.info(
        "联网搜索 查询=%r 结果 %d 条 官方 %d 条 最高相关度 %.1f",
        shown,
        len(results),
        sum(is_official(r.url) for r in results),
        max((r.relevance for r in results), default=0.0),
    )
    for r in results:
        facts.sources[r.url] = r  # 记下本轮搜到过的链接,提交行程时只认这些
    return format_results(query, results, general)


async def _fetch_page(web_search: WebSearch, url: str, start: int, facts: TurnFacts) -> str:
    # 只读本轮 web_search 返回过的链接:来源校验也只认这些,不让模型借抓取工具去任意网址
    hit = find_source(facts.sources, url)
    if hit is None:
        raise ValueError("只能读本轮 web_search 搜到过的链接,请先用 web_search 搜,再读结果里的链接")
    url = hit[0]  # 用搜索结果里的原始链接:来源核对时按它找原文
    page = await web_search.fetch(url)
    facts.pages[url] = page.content  # 只在本轮内存里用来核对数字,不存库
    return format_page(page, url, start)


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


async def _fetch_nearby(maps: MapProvider, city: str, place: str, keyword: str, args: dict) -> str:
    if not place or not keyword:
        raise ValueError("place 和 keyword 都要填")
    try:
        radius = int(args.get("radius") or NEARBY_MAX_RADIUS)
    except (TypeError, ValueError):
        radius = NEARBY_MAX_RADIUS
    radius = max(10, min(radius, NEARBY_MAX_RADIUS))
    try:
        return format_nearby(city, keyword, radius, await maps.search_nearby(city, place, keyword, radius))
    except NoCoverageError:
        return NO_COVERAGE_TEXT.format(city=city)


async def _fetch_matrix(maps: MapProvider, city: str, args: dict) -> str:
    places = args.get("places")
    if not isinstance(places, list) or not all(isinstance(p, str) for p in places):
        raise ValueError("places 要写成地点名的列表")
    mode = args.get("mode") or "driving"
    if mode not in MATRIX_MODES:
        raise ValueError(f"距离矩阵不支持出行方式 {mode},可选:{'、'.join(MATRIX_MODES)}")
    try:
        return format_matrix(city, await maps.travel_matrix(city, places, mode))
    except NoCoverageError:
        return NO_COVERAGE_TEXT.format(city=city)


async def _fetch_intercity(maps: MapProvider, origin: str, destination: str) -> str:
    if not origin or not destination:
        raise ValueError("origin_city 和 destination_city 都要填")
    try:
        return format_intercity(origin, destination, await maps.intercity(origin, destination))
    except NoCoverageError as e:
        return NO_COVERAGE_TEXT.format(city=str(e) or origin)


async def run_external(tool: ExternalTool, emit: Callable[[ToolActivity], None]) -> str:
    """执行查询,通过 emit 报告进度(running 然后 done 或 error),返回回传给模型的文本。失败时降级,不抛出。"""

    def activity(status: Literal["running", "done", "error"]) -> ToolActivity:
        return ToolActivity(name=tool.name, status=status, label=tool.label)

    emit(activity("running"))
    missing = f"请继续回复用户,并明确说明缺少{tool.subject}数据,不要编造这部分内容。{tool.on_failure}"
    try:
        text = await tool.fetch()
    except (WeatherDateInPast, AreaTooBroadError) as e:
        logger.warning("工具 %s 失败:%s", tool.name, e)
        emit(activity("error"))
        return f"错误:{e}。"  # 不让模型当成"没有数据":它应该改正日期、换成具体城市重查
    except (WeatherError, MapError, SearchError, MeituanError, ValueError) as e:
        logger.warning("工具 %s 失败:%s", tool.name, e)  # 这些异常的文案由我们自己写,不含密钥
        emit(activity("error"))
        return f"错误:{e}。{missing}"
    except Exception:
        logger.exception("外部工具异常")
        emit(activity("error"))
        return f"错误:服务暂时不可用。{missing}"
    emit(activity("done"))
    return text


def _keep_basic_facts(itinerary: Itinerary, current: Itinerary) -> Itinerary:
    """同一趟行程里,模型这次漏写的基础信息(出发日期、人数、预算档位)沿用面板上已有的值。

    长对话里模型容易"忘记"已经确定的信息,提交时留空,整体替换后面板上的就丢了。
    模型明确写了新值就以新值为准;只补空缺,不覆盖。
    """
    fill = {
        name: getattr(current, name)
        for name in ("start_date", "travelers", "budget_level")
        if getattr(itinerary, name) is None and getattr(current, name) is not None
    }
    return itinerary.model_copy(update=fill) if fill else itinerary


def submit_itinerary(
    args: dict[str, Any],
    facts: TurnFacts,
    current: Itinerary | None,
    maps_available: bool = True,
    routes_only: bool = False,
) -> tuple[ItineraryUpdate | None, str]:
    """处理 update_itinerary:返回 (行程更新事件, 回传给模型的工具结果文本)。

    每天的天气由服务端填:本轮查到的预报优先;其次是面板上已有的同日期天气
    (仅当目的地没变);都没有就留空。模型自己写的天气一律丢弃。

    routes_only:这一轮是同步时的"刷新路程",只允许更新路程。条目的增删和顺序必须和面板上一致,
    否则驳回,让模型重新提交;用户写的地点和描述由服务端写回,模型改不了。
    """
    try:
        itinerary = Itinerary.model_validate(args)
    except ValidationError as e:
        return None, f"错误:行程参数不合法,请修正后重试。{e}"
    if routes_only and current is not None:
        if not same_item_layout(itinerary, current):
            return None, "错误:这次只更新路程,不能增删或调换条目、不能改目的地。请按原来的条目和顺序重新提交。"
        itinerary = with_user_text_kept(itinerary, current)
    same_trip = current is not None and current.destination == itinerary.destination
    if same_trip:
        itinerary = _keep_basic_facts(itinerary, current)
    carried = weather_by_date(current) if same_trip else {}
    itinerary = with_weather(itinerary, {**carried, **facts.weather})
    # 路程的处理顺序有讲究(用户手填的路程不能因为模型的一次提交就丢):
    # 1. 先核对【模型自己写的】路程:不许自封手填、耗时要有查询依据、要和它提交的前后条目对得上;
    # 2. 再按面板恢复用户手填的路程(能不能被模型换掉,取决于面板上它是否还对得上);
    # 3. 最后沿用模型漏抄的、仍然对得上的旧路程。
    same = current if same_trip else None
    itinerary = without_claimed_locks(itinerary)
    itinerary = with_verified_travel(itinerary, facts.route_minutes, same)
    itinerary = with_checked_legs(itinerary)
    # 面板编辑留下的标记(用户改过的条目、用户手填的路程)只在同一趟行程里带过去
    itinerary = with_user_marks(itinerary, same)
    itinerary = with_travel_kept(itinerary, same)
    claimed = itinerary
    itinerary = with_verified_facts(
        itinerary, facts.sources, date.today().isoformat(), current if same_trip else None, facts.pages
    )
    lost = lost_sources(claimed, itinerary, facts.sources, facts.pages)
    if lost:
        # 记下哪些现实信息没有拿到来源、为什么(不含对话内容和密钥):线上出现「未确认」时靠它排查
        logger.info("现实信息没有有效来源,改成未确认 %d 条:%s", len(lost), [(p, k, why) for p, k, why in lost])
    # 「了解更多」链接只认本轮 search_meituan 和 web_search 搜到过的;面板上原来就有的同一个地点的保留
    itinerary, dropped_links = with_verified_links(itinerary, known_links(facts), current if same_trip else None)
    if not maps_available:
        itinerary = without_map_claims(itinerary)
    message = "行程已更新"
    if lost:
        kinds = {"opening_hours": "开放时间", "ticket_price": "门票", "closure": "闭馆"}
        listed = "、".join(f"{p}的{kinds[k]}({why})" for p, k, why in lost[:8])
        message += (
            f"。有 {len(lost)} 条现实信息没有有效来源,已经改成「未确认」:{listed}。"
            "facts 的 url 要原样复制本轮 web_search 结果里「链接:」后面的地址。"
            "如果这些信息本轮确实搜到过,请用正确的链接重新调用 update_itinerary,提交完整的行程(destination 和所有天、所有条目都要带上,不要只交改动的部分);"
            "没有搜到过的就保持未确认,回复里如实告诉用户这几条没有核实到来源,出行前请自行确认"
        )
    if dropped_links:
        message += f"。有 {dropped_links} 个链接不是你本轮搜到过的,已经去掉;链接只能用 search_meituan 或 web_search 这一轮返回里出现的"
    return ItineraryUpdate(itinerary=itinerary), message
