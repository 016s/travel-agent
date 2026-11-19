"""天气能力:WeatherProvider 接口、高德天气与 Open-Meteo 两个实现(国内优先高德,
境外或日期超出时用 Open-Meteo),以及让模型查询天气的 get_weather 工具。"""

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

import httpx

from .httpdiag import describe_http_error
from .llm import ToolSpec
from .maps import AmapProvider, MapError, NoCoverageError

logger = logging.getLogger(__name__)

MAX_FORECAST_DAYS = 16  # Open-Meteo 免费接口的预报上限:从今天起共 16 天(含今天)
OUT_OF_RANGE_TEXT = f"该日期超出可查询的预报范围(未来 {MAX_FORECAST_DAYS} 天内)"


AMAP_FORECAST_DAYS = 4  # 高德天气只提供今天起约 4 天(含今天)的预报


class WeatherError(Exception):
    """天气查询失败(网络错误、找不到城市、日期超出预报范围等)。"""


class WeatherNotCovered(WeatherError):
    """该来源不覆盖这个城市(例如高德天气不覆盖境外),应换别的来源。"""


class WeatherOutOfRange(WeatherError):
    """请求的日期整段都超出这个来源的预报范围。备用来源的范围更短时,换来源没有意义。"""


@dataclass
class DayForecast:
    date: str
    summary: str
    temp_min: float | None
    temp_max: float | None
    precipitation_probability: int | None


@dataclass
class Forecast:
    place: str  # 地理编码实际解析到的地点,如 "成都,四川,中国"
    days: list[DayForecast]
    # 请求了但超出预报窗口、因此没有数据的日期
    unavailable: list[str]
    source: str = "Open-Meteo"  # 数据来源名称,给模型看
    unavailable_reason: str = OUT_OF_RANGE_TEXT


class WeatherProvider(Protocol):
    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast: ...


GET_WEATHER_TOOL = ToolSpec(
    name="get_weather",
    description=(
        "查询目的地城市的逐日天气预报,只能查未来两周左右的日期,境外城市可能查不到。"
        "超出范围的日期会在结果里说明。查到的天气由系统自动填入行程,你不需要自己写。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名,例如 成都、东京"},
            "start_date": {"type": "string", "description": "起始日期 YYYY-MM-DD,缺省为今天"},
            "days": {"type": "integer", "description": "天数,缺省 3"},
        },
        "required": ["city"],
    },
)

# WMO 天气代码 -> 中文描述
_WMO = {
    0: "晴", 1: "大部晴朗", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨", 56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨", 85: "小阵雪", 86: "阵雪",
    95: "雷暴", 96: "雷暴伴冰雹", 99: "强雷暴伴冰雹",
}


def describe_weather_code(code: int | None) -> str:
    return _WMO.get(code, "未知") if code is not None else "未知"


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


class OpenMeteoProvider:
    GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
    FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client or httpx.AsyncClient(timeout=10)

    async def _get_json(self, url: str, params: dict) -> dict:
        try:
            response = await self._client.get(url, params=params)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as e:
            host = httpx.URL(url)
            logger.warning("Open-Meteo 请求失败 %s%s:%s", host.host, host.path, describe_http_error(e))
            raise WeatherError("天气服务暂时不可用") from e

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        days = max(1, min(days, MAX_FORECAST_DAYS))
        try:
            start = date.fromisoformat(start_date) if start_date else date.today()
        except ValueError as e:
            raise WeatherError(f"日期格式不对:{start_date}") from e
        last_available = date.today() + timedelta(days=MAX_FORECAST_DAYS - 1)
        if start > last_available:
            raise WeatherError(OUT_OF_RANGE_TEXT)  # 不再请求接口:它只会返回 400
        requested_end = start + timedelta(days=days - 1)
        end = min(requested_end, last_available)
        unavailable = [
            (end + timedelta(days=i)).isoformat() for i in range(1, (requested_end - end).days + 1)
        ]
        geo = await self._get_json(
            self.GEOCODING_URL, {"name": city, "count": 1, "language": "zh", "format": "json"}
        )
        results = geo.get("results") or []
        if not results:
            raise WeatherError(f"找不到城市「{city}」")
        found = results[0]
        data = await self._get_json(
            self.FORECAST_URL,
            {
                "latitude": results[0]["latitude"],
                "longitude": results[0]["longitude"],
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto",
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            },
        )
        try:
            daily = data["daily"]
            rain = daily.get("precipitation_probability_max") or [None] * len(daily["time"])
            days_forecast = [
                DayForecast(
                    date=d,
                    summary=describe_weather_code(daily["weather_code"][i]),
                    temp_min=daily["temperature_2m_min"][i],
                    temp_max=daily["temperature_2m_max"][i],
                    precipitation_probability=rain[i],
                )
                for i, d in enumerate(daily["time"])
            ]
            place = ",".join(
                p for p in (found.get("name"), found.get("admin1"), found.get("country")) if p
            )
            return Forecast(place=place or city, days=days_forecast, unavailable=unavailable)
        except (KeyError, IndexError, TypeError) as e:
            raise WeatherError("天气服务返回了无法解析的数据") from e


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
    """高德天气:国内城市,国内访问稳定,但只有今天起约 4 天的预报,也没有降水概率。"""

    def __init__(self, amap: AmapProvider) -> None:
        self._amap = amap

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        days = max(1, min(days, MAX_FORECAST_DAYS))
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
            raise WeatherError(limit)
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
    """先用 primary;不覆盖或失败时用 fallback。

    fill_gaps=True 时,primary 没覆盖到的日期还会交给 fallback 补(fallback 的预报范围更长时才有意义,
    比如 primary 是高德的 4 天、fallback 是 Open-Meteo 的 16 天)。
    """

    def __init__(self, primary: WeatherProvider, fallback: WeatherProvider, fill_gaps: bool = True) -> None:
        self._primary = primary
        self._fallback = fallback
        self._fill_gaps_enabled = fill_gaps

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        try:
            first = await self._primary.forecast(city, start_date, days)
        except WeatherNotCovered:
            return await self._fallback.forecast(city, start_date, days)
        except WeatherOutOfRange:
            raise
        except WeatherError as primary_error:
            try:
                return await self._fallback.forecast(city, start_date, days)
            except WeatherError as fallback_error:
                raise WeatherError(f"{primary_error};{fallback_error}") from None
        if not first.unavailable or not self._fill_gaps_enabled:
            return first
        return await self._fill_gaps(first, city, start_date, days)

    async def _fill_gaps(self, first: Forecast, city: str, start_date: str | None, days: int) -> Forecast:
        """primary 没覆盖到的日期交给 fallback;fallback 也不行就保留 primary 的结果。"""
        try:
            second = await self._fallback.forecast(city, start_date, days)
        except WeatherError:
            first.unavailable_reason += ",且备用天气服务暂时不可用"
            return first
        have = {f.date for f in first.days}
        extra = [f for f in second.days if f.date not in have]
        return Forecast(
            place=first.place,
            days=sorted(first.days + extra, key=lambda f: f.date),
            unavailable=[d for d in second.unavailable if d not in have],
            source=f"{first.source}、{second.source}" if extra else first.source,
            unavailable_reason=second.unavailable_reason,
        )
