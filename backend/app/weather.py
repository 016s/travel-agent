"""天气能力:WeatherProvider 接口、Open-Meteo 实现,以及让模型查询天气的 get_weather 工具。"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

import httpx

from .llm import ToolSpec

MAX_FORECAST_DAYS = 16  # Open-Meteo 免费接口的预报上限:从今天起共 16 天(含今天)
OUT_OF_RANGE_TEXT = f"该日期超出可查询的预报范围(未来 {MAX_FORECAST_DAYS} 天内)"


class WeatherError(Exception):
    """天气查询失败(网络错误、找不到城市、日期超出预报范围等)。"""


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


class WeatherProvider(Protocol):
    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast: ...


GET_WEATHER_TOOL = ToolSpec(
    name="get_weather",
    description=(
        "查询目的地城市的逐日天气预报(国内外城市都可以)。"
        "把结果写入行程每天的 weather 字段。最多查询未来 16 天以内的日期。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名,例如 成都、东京"},
            "start_date": {"type": "string", "description": "起始日期 YYYY-MM-DD,缺省为今天"},
            "days": {"type": "integer", "description": "天数,1 到 16,缺省 3"},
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
        f"{city}天气预报(数据来源:Open-Meteo)。实际查询的地点是「{forecast.place}」,"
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
            f"以下日期没有天气数据({OUT_OF_RANGE_TEXT}):{'、'.join(forecast.unavailable)}。"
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
