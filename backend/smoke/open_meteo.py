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
        if not forecasts.days:
            fail(f"{city}:没有返回预报")
        first = forecasts.days[0]
        ok(f"{city} {first.date} {first.summary} {first.temp_min}~{first.temp_max}℃")


    # 超出预报窗口应在本地就报错,而不是让接口返回 400
    try:
        await provider.forecast("成都", "2099-01-01", 2)
    except WeatherError as e:
        ok(f"超出窗口:{e}")
    else:
        fail("2099-01-01:应当提示超出预报范围")


asyncio.run(main())
