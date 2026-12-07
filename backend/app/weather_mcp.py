"""天气通 MCP 服务:国内天气的主要来源,覆盖中国境内(含县级、港澳台),最多未来 15 天。

服务有两个工具,要配合使用:"未来7日"给今天起第 1~7 天,"未来15日"给第 8~15 天。
返回是 JSON,后面拖着一段"返回参数说明"文字;日期只有"几号"没有月份;气温有的带 ℃ 有的不带。
服务地址里带着访问凭证,只从环境变量读取,日志和异常信息里一律不出现。
"""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any, Protocol

from mcp import Client

from .httpdiag import describe_http_error, redact
from .maps import MapError, TencentMapProvider
from .weather import (
    DayForecast,
    Forecast,
    WeatherError,
    WeatherNotCovered,
    WeatherOutOfRange,
    parse_date,
)

logger = logging.getLogger(__name__)

WEEK_TOOL = "未来7日天气预报"  # 今天起第 1~7 天
LONG_TOOL = "未来15日天气预报"  # 第 8~15 天
WINDOW_DAYS = 15
WEEK_DAYS = 7
MAX_REQUEST_DAYS = 16
SOURCE_NAME = "天气通"
OUT_OF_RANGE_TEXT = f"该日期超出可查询的预报范围(未来 {WINDOW_DAYS} 天内)"
UNAVAILABLE_REASON = f"超出天气通可查询的预报范围(未来 {WINDOW_DAYS} 天内)"

CODE_OK = 0
CODE_UNKNOWN_AREA = 3  # 地区名称或代码查不到(境外城市就是这样)


class McpToolError(Exception):
    """MCP 服务端报告工具执行失败(is_error)。消息只含服务端给的简短文字。"""


class McpToolCaller(Protocol):
    async def call(self, tool: str, arguments: dict[str, str]) -> str: ...


class McpToolClient:
    """真实的 MCP 调用。每次调用建立一次连接(握手约 0.3 秒),没有常驻连接要维护。

    server 是服务地址(URL 字符串);测试里也可以传进程内的 MCPServer。
    """

    TIMEOUT = 15.0

    def __init__(self, server: Any) -> None:
        self._server = server

    async def call(self, tool: str, arguments: dict[str, str]) -> str:
        async with asyncio.timeout(self.TIMEOUT):
            async with Client(self._server) as client:
                result = await client.call_tool(tool, arguments)
        text = "".join(getattr(block, "text", "") or "" for block in result.content)
        if result.is_error:
            raise McpToolError(text[:200] or "工具执行失败")
        return text


_DAY_OF_MONTH = re.compile(r"(\d{1,2})日")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_DAY_KEY = re.compile(r"d(\d+)")


def _number(value: object) -> float | None:
    match = _NUMBER.search(str(value)) if value is not None else None
    return float(match.group()) if match else None


def _resolve_day(label: object, today: date) -> date | None:
    """把"周四(26日)""19日(今天)"这类只有几号的日期,对应到今天前后窗口内的真实日期。

    窗口(18 天)比任何一个月都短,同一个几号在窗口里只会出现一次,所以不会弄混。
    """
    match = _DAY_OF_MONTH.search(str(label or ""))
    if not match:
        return None
    day_of_month = int(match.group(1))
    for offset in range(-1, WINDOW_DAYS + 2):
        candidate = today + timedelta(days=offset)
        if candidate.day == day_of_month:
            return candidate
    return None


def _decode(text: str) -> dict:
    """取响应里的第一个 JSON 对象;它后面拖着的"返回参数说明"文字要忽略。"""
    try:
        obj, _ = json.JSONDecoder().raw_decode(text.lstrip())
    except ValueError:
        raise WeatherError(f"{SOURCE_NAME}返回了无法解析的数据") from None
    if not isinstance(obj, dict):
        raise WeatherError(f"{SOURCE_NAME}返回了无法解析的数据")
    return obj


def _place(city_info: object, fallback: str) -> str:
    if not isinstance(city_info, dict):
        return fallback
    parts: list[str] = []
    for key in ("areaCn", "provCn", "nationCn"):
        value = city_info.get(key)
        if isinstance(value, str) and value and value not in parts:
            parts.append(value)
    return ",".join(parts) or fallback


# 城市名 -> 行政区划代码;认不出来返回 None
AreaResolver = Callable[[str], Awaitable[str | None]]


def tencent_resolver(maps: TencentMapProvider) -> AreaResolver:
    """用腾讯地图的行政区划搜索把城市名解析成行政区划代码。

    天气通按名称查有歧义:"西安"返回吉林的西安区,"朝阳"返回北京朝阳区,服务不报错,只是给错的天气。
    按行政区划代码查就没有歧义。腾讯认不出来或者出错时返回 None,调用方退回按名称查。
    """

    async def resolve(city: str) -> str | None:
        try:
            return (await maps.locate_city(city)).adcode
        except MapError:  # 含 NoCoverageError:境外、或者不是一个城市
            return None

    return resolve


class McpWeatherProvider:
    def __init__(
        self,
        caller: McpToolCaller,
        today: Callable[[], date] = date.today,
        resolve: AreaResolver | None = None,
    ) -> None:
        self._caller = caller
        self._today = today
        self._resolve = resolve

    async def _area_arguments(self, city: str) -> dict[str, str]:
        """查询用的地区参数:能解析出行政区划代码就用代码,否则用名称。"""
        if self._resolve is not None:
            try:
                code = await self._resolve(city)
            except Exception:
                code = None  # 解析出错不影响查询
            if code:
                return {"areaCode": code}
        return {"areaCn": city}

    async def _call(self, tool: str, arguments: dict[str, str]) -> str:
        try:
            return await self._caller.call(tool, arguments)
        except WeatherError:
            raise
        except Exception as e:
            # 异常文本里可能有服务地址(带凭证),只记类型
            logger.warning("%s调用失败 %s:%s", SOURCE_NAME, tool, describe_http_error(e))
            raise WeatherError(f"{SOURCE_NAME}暂时不可用") from None

    async def _fetch(
        self, tool: str, city: str, arguments: dict[str, str], today: date
    ) -> tuple[str, dict[date, DayForecast]]:
        obj = _decode(await self._call(tool, arguments))
        if obj.get("code") == CODE_UNKNOWN_AREA and "areaCode" in arguments:
            # 天气通不认这个代码(比如香港),退回按名称查
            obj = _decode(await self._call(tool, {"areaCn": city}))
        code = obj.get("code")
        if code == CODE_UNKNOWN_AREA:
            raise WeatherNotCovered(f"「{city}」查不到天气({SOURCE_NAME}仅支持中国境内的地区)")
        if code != CODE_OK:
            logger.warning(
                "%s返回错误 code=%s desc=%s", SOURCE_NAME, code, redact(str(obj.get("desc") or ""))
            )
            raise WeatherError(f"{SOURCE_NAME}暂时不可用")
        data = obj.get("data")
        if not isinstance(data, dict):
            raise WeatherError(f"{SOURCE_NAME}返回了无法解析的数据")
        days: dict[date, DayForecast] = {}
        for key, entry in data.items():
            match = _DAY_KEY.fullmatch(key)
            if not match or not isinstance(entry, dict):
                continue
            # 优先按"几号"对应真实日期;认不出来就按第几天推
            day = _resolve_day(entry.get("time"), today) or today + timedelta(days=int(match.group(1)) - 1)
            days[day] = DayForecast(
                date=day.isoformat(),
                summary=str(entry.get("weather") or "未知"),
                temp_min=_number(entry.get("temperature_min")),
                temp_max=_number(entry.get("temperature_max")),
                precipitation_probability=None,  # 天气通不提供
            )
        return _place(data.get("cityInfo"), city), days

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        today = self._today()
        start = parse_date(start_date, today)
        requested = [start + timedelta(days=i) for i in range(max(1, min(days, MAX_REQUEST_DAYS)))]
        offsets = [(d - today).days for d in requested]
        tools = []
        if any(0 <= o < WEEK_DAYS for o in offsets):
            tools.append(WEEK_TOOL)
        if any(WEEK_DAYS <= o < WINDOW_DAYS for o in offsets):
            tools.append(LONG_TOOL)
        if not tools:
            raise WeatherOutOfRange(OUT_OF_RANGE_TEXT)  # 不再请求服务
        arguments = await self._area_arguments(city)  # 只解析一次,两个工具共用
        results = await asyncio.gather(*(self._fetch(tool, city, arguments, today) for tool in tools))
        by_date: dict[date, DayForecast] = {}
        place = city
        for fetched_place, fetched_days in results:
            place = fetched_place
            by_date.update(fetched_days)
        found = [by_date[d] for d in requested if d in by_date]
        if not found:
            raise WeatherError(f"{SOURCE_NAME}返回了无法解析的数据")
        return Forecast(
            place=place,
            days=found,
            unavailable=[d.isoformat() for d in requested if d not in by_date],
            source=SOURCE_NAME,
            unavailable_reason=UNAVAILABLE_REASON,
        )
