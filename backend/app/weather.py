"""天气能力:WeatherProvider 接口、高德天气实现、失败时换来源的组合,以及让模型查询天气的
get_weather 工具。天气通 MCP 的实现在 weather_mcp.py。

本项目是国内旅游助理,天气来源都只覆盖中国境内。"""

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

from .llm import ToolSpec
from .maps import AmapProvider, MapError, NoCoverageError

logger = logging.getLogger(__name__)

MAX_REQUEST_DAYS = 16  # 一次最多查这么多天,再多也超出任何来源的预报范围
AMAP_FORECAST_DAYS = 4  # 高德天气只提供今天起约 4 天(含今天)的预报
DEFAULT_UNAVAILABLE_REASON = "超出可查询的预报范围"


class WeatherError(Exception):
    """天气查询失败(网络错误、找不到城市、日期超出预报范围等)。"""


class WeatherNotCovered(WeatherError):
    """该来源不覆盖这个地区(境外,或来源不认识这个地名)。"""


class WeatherOutOfRange(WeatherError):
    """请求的日期整段都超出这个来源的预报范围。备用来源的范围更短时,换来源没有意义。"""


class WeatherDateInPast(WeatherError):
    """请求的日期整段都已经过去。多半是模型把年份写错了(比如用了去年),应当改正后重查,
    而不是告诉用户"没有天气数据"。"""


@dataclass
class DayForecast:
    date: str
    summary: str
    temp_min: float | None
    temp_max: float | None
    precipitation_probability: int | None


@dataclass
class Forecast:
    place: str  # 来源实际解析到的地点,如 "成都,四川,中国"
    days: list[DayForecast]
    # 请求了但超出预报范围、因此没有数据的日期
    unavailable: list[str]
    source: str  # 数据来源名称,给模型看
    unavailable_reason: str = DEFAULT_UNAVAILABLE_REASON


class WeatherProvider(Protocol):
    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast: ...


GET_WEATHER_TOOL = ToolSpec(
    name="get_weather",
    description=(
        "查询中国境内目的地城市的逐日天气预报,只能查未来两周左右的日期。"
        "超出范围的日期会在结果里说明。查到的天气由系统自动填入行程,你不需要自己写。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名,例如 成都、都江堰"},
            "start_date": {"type": "string", "description": "起始日期 YYYY-MM-DD,缺省为今天"},
            "days": {"type": "integer", "description": "天数,缺省 3"},
        },
        "required": ["city"],
    },
)


def format_forecast(city: str, forecast: Forecast) -> str:
    """给模型看的预报文本,每天一行。"""
    lines = [
        f"{city}天气预报(数据来源:{forecast.source})。实际查询的地点是「{forecast.place}」,"
        "如果这不是用户想去的地方(同名城市),请向用户确认后换更具体的名称重查:"
    ]
    for f in forecast.days:
        temp = ""
        if f.temp_min is not None and f.temp_max is not None:
            temp = f",{f.temp_min:.0f}~{f.temp_max:.0f}℃"
        rain = (
            f",降水概率 {f.precipitation_probability}%"
            if f.precipitation_probability is not None
            else ""
        )
        lines.append(f"{f.date}:{f.summary}{temp}{rain}")
    if forecast.unavailable:
        lines.append(
            f"以下日期没有天气数据({forecast.unavailable_reason}):{'、'.join(forecast.unavailable)}。"
            "这些天的 weather 留空,并在回复里告诉用户晚些再查。"
        )
    return "\n".join(lines)


def parse_date(start_date: str | None, today: date | None = None) -> date:
    """解析起始日期;没给时用 today(缺省为系统的今天)。"""
    try:
        return date.fromisoformat(start_date) if start_date else (today or date.today())
    except ValueError as e:
        raise WeatherError(f"日期格式不对:{start_date}") from e


def _number(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


class AmapWeatherProvider:
    """高德天气:国内访问稳定,但只有今天起约 4 天的预报,也没有降水概率。"""

    def __init__(self, amap: AmapProvider) -> None:
        self._amap = amap

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        days = max(1, min(days, MAX_REQUEST_DAYS))
        start = parse_date(start_date)
        requested = [(start + timedelta(days=i)).isoformat() for i in range(days)]
        try:
            located = await self._amap.locate_city(city)
            data = await self._amap.get(
                "/v3/weather/weatherInfo", {"city": located.adcode, "extensions": "all"}
            )
        except NoCoverageError:
            raise WeatherNotCovered(f"「{city}」不在高德天气覆盖范围内(仅中国大陆)") from None
        except MapError:
            raise WeatherError("高德天气暂时不可用") from None
        try:
            casts = {c["date"]: c for c in data["forecasts"][0]["casts"]}
            found = [
                DayForecast(
                    date=d,
                    summary=_describe_amap(casts[d]),
                    temp_min=_number(casts[d].get("nighttemp")),
                    temp_max=_number(casts[d].get("daytemp")),
                    precipitation_probability=None,  # 高德不提供
                )
                for d in requested
                if d in casts
            ]
        except (KeyError, IndexError, TypeError, AttributeError):
            logger.warning("高德天气返回了无法解析的数据")
            raise WeatherError("高德天气返回了无法解析的数据") from None
        limit = f"超出高德天气可查询的预报范围(仅今天起 {AMAP_FORECAST_DAYS} 天内)"
        if not found:
            raise WeatherOutOfRange(limit)
        have = {f.date for f in found}
        return Forecast(
            place=located.address,
            days=found,
            unavailable=[d for d in requested if d not in have],
            source="高德天气",
            unavailable_reason=limit,
        )


def _describe_amap(cast: dict) -> str:
    day, night = cast.get("dayweather"), cast.get("nightweather")
    if day and night and day != night:
        return f"{day}转{night}"
    return str(day or night or "未知")


class FallbackWeatherProvider:
    """先用 primary;它不认识这个地名或失败时,用 fallback。

    日期整段超出 primary 的范围时直接报错:fallback 的预报范围更短(天气通 15 天、高德 4 天),
    再问也没有结果。primary 返回了部分日期的数据时原样返回,不向 fallback 补缺口。
    """

    def __init__(self, primary: WeatherProvider, fallback: WeatherProvider) -> None:
        self._primary = primary
        self._fallback = fallback

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        try:
            return await self._primary.forecast(city, start_date, days)
        except WeatherNotCovered:
            return await self._fallback.forecast(city, start_date, days)
        except WeatherOutOfRange:
            raise
        except WeatherError as primary_error:
            try:
                return await self._fallback.forecast(city, start_date, days)
            except WeatherError as fallback_error:
                raise WeatherError(f"{primary_error};{fallback_error}") from None
