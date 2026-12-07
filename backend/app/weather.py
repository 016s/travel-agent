"""天气能力:WeatherProvider 接口、腾讯天气实现、失败时换来源的组合,以及让模型查询天气的
get_weather 工具。天气通 MCP 的实现在 weather_mcp.py。

本项目是国内旅游助理,天气来源都只覆盖中国境内。"""

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Protocol

from .llm import ToolSpec
from .maps import MapError, NoCoverageError, TencentMapProvider

logger = logging.getLogger(__name__)

MAX_REQUEST_DAYS = 16  # 一次最多查这么多天,再多也超出任何来源的预报范围
TENCENT_FORECAST_DAYS = 7  # 腾讯天气最多提供今天起 7 天(含今天)的预报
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
    # 此刻这个地区发布的气象预警(暴雨、大雾、高温等),如「北京市海淀区发布大雾黄色预警」;没有来源提供时为空
    alerts: list[str] = field(default_factory=list)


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
    if forecast.alerts:
        lines.append(
            "此刻该地区有气象预警(只反映现在,出行日期较远时仅供参考):"
            + ";".join(forecast.alerts)
            + "。相关日期的安排请提醒用户留意,必要时建议备选方案。"
        )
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


class TencentWeatherProvider:
    """腾讯天气:今天起 7 天(含今天)的预报,白天和夜间各一个天气和温度,没有降水概率;
    另外能查此刻的气象预警。国内访问稳定,只覆盖中国大陆(含港澳)。"""

    def __init__(self, maps: TencentMapProvider) -> None:
        self._maps = maps

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        days = max(1, min(days, MAX_REQUEST_DAYS))
        start = parse_date(start_date)
        requested = [(start + timedelta(days=i)).isoformat() for i in range(days)]
        try:
            located = await self._maps.locate_city(city)
            # 用城市中心点的坐标查:坐标所在区县的天气。行政区划代码在直辖市、省级时不一定能查
            data = await self._maps.get(
                "/ws/weather/v1/", {"location": located.location, "type": "future", "get_md": 1}
            )
        except NoCoverageError:
            raise WeatherNotCovered(f"「{city}」不在腾讯天气覆盖范围内(仅中国大陆和港澳)") from None
        except MapError:
            raise WeatherError("腾讯天气暂时不可用") from None
        try:
            area = data["result"]["forecast"][0]
            infos = {i["date"]: i for i in area["infos"]}
            found = [
                DayForecast(
                    date=d,
                    summary=_describe_tencent(infos[d]),
                    temp_min=_low(infos[d]),
                    temp_max=_high(infos[d]),
                    precipitation_probability=None,  # 腾讯不提供
                )
                for d in requested
                if d in infos
            ]
            place = "".join(str(area.get(k) or "") for k in ("province", "city", "district"))
        except (KeyError, IndexError, TypeError, AttributeError):
            logger.warning("腾讯天气返回了无法解析的数据")
            raise WeatherError("腾讯天气返回了无法解析的数据") from None
        limit = f"超出腾讯天气可查询的预报范围(仅今天起 {TENCENT_FORECAST_DAYS} 天内)"
        if not found:
            raise WeatherOutOfRange(limit)
        have = {f.date for f in found}
        return Forecast(
            place=place or located.address,
            days=found,
            unavailable=[d for d in requested if d not in have],
            source="腾讯天气",
            unavailable_reason=limit,
            alerts=await self._alerts(located.location),
        )

    async def _alerts(self, location: str) -> list[str]:
        """此刻的气象预警。尽力而为:查不到就当没有,不能因此让天气预报也失败。"""
        try:
            data = await self._maps.get(
                "/ws/weather/v1/", {"location": location, "type": "now", "added_fields": "alarm"}
            )
            alarms = data["result"]["realtime"][0].get("alarms") or []
            return [str(a["title"]) for a in alarms if isinstance(a, dict) and a.get("title")]
        except (MapError, KeyError, IndexError, TypeError, AttributeError):
            return []


def _describe_tencent(info: dict) -> str:
    day, night = (info.get("day") or {}).get("weather"), (info.get("night") or {}).get("weather")
    if day and night and day != night:
        return f"{day}转{night}"
    return str(day or night or "未知")


def _temps(info: dict) -> list[float]:
    values = [_number((info.get(part) or {}).get("temperature")) for part in ("day", "night")]
    return [v for v in values if v is not None]


def _low(info: dict) -> float | None:
    return min(_temps(info), default=None)


def _high(info: dict) -> float | None:
    return max(_temps(info), default=None)


class FallbackWeatherProvider:
    """先用 primary;它不认识这个地名或失败时,用 fallback。

    日期整段超出 primary 的范围时直接报错:fallback 的预报范围更短(天气通 15 天、腾讯 7 天),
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
