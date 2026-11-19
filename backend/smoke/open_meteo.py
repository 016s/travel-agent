"""真实调用 Open-Meteo,验证国内外城市的天气查询(无需 Key)。"""

import asyncio

from app.weather import OpenMeteoProvider, WeatherError

from ._common import fail, ok


async def main() -> None:
    provider = OpenMeteoProvider()
    for city in ("成都", "东京"):
        try:
            forecasts = await provider.forecast(city, None, 3)
        except WeatherError as e:
            fail(f"{city}:{e}")
        if not forecasts:
            fail(f"{city}:没有返回预报")
        first = forecasts[0]
        ok(f"{city} {first.date} {first.summary} {first.temp_min}~{first.temp_max}℃")


asyncio.run(main())
