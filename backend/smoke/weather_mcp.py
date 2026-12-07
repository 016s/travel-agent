"""真实调用天气通 MCP 服务:列出工具,并验证国内、港澳台、境外和超出范围的查询。

需要 WEATHER_MCP_URL。地址里带着访问凭证,脚本绝不会把它(或带它的异常信息)打印出来。
"""

import asyncio
import os

from mcp import Client

from app.maps import TencentMapProvider
from app.weather import WeatherError, WeatherNotCovered, WeatherOutOfRange
from app.weather_mcp import McpToolClient, McpWeatherProvider, tencent_resolver

from ._common import fail, ok, require_env


async def main() -> None:
    url = require_env("WEATHER_MCP_URL")
    try:
        async with Client(url) as client:
            tools = [t.name for t in (await client.list_tools()).tools]
    except Exception as e:
        fail(f"连接天气通 MCP 服务失败:{type(e).__name__}")  # 异常正文里可能有地址
    ok(f"连接成功,工具:{', '.join(tools)}")

    provider = McpWeatherProvider(McpToolClient(os.environ["WEATHER_MCP_URL"].strip()))
    for city in ("成都", "都江堰", "香港"):
        try:
            forecast = await provider.forecast(city, None, 15)
        except WeatherError as e:
            fail(f"{city}:{e}")
        if len(forecast.days) != 15 or forecast.unavailable:
            fail(f"{city}:应当拿到完整 15 天,实际 {len(forecast.days)} 天,缺 {forecast.unavailable}")
        first, last = forecast.days[0], forecast.days[-1]
        ok(f"{city}({forecast.place}):{first.date} {first.summary} {first.temp_min}~{first.temp_max}℃ … {last.date} {last.summary}")

    # 和某个区县重名的城市:按名称查会给错的地方(西安 -> 吉林),按行政区划代码才对。需要腾讯地图 Key
    if os.environ.get("TENCENT_MAP_KEY", "").strip():
        by_code = McpWeatherProvider(
            McpToolClient(os.environ["WEATHER_MCP_URL"].strip()),
            resolve=tencent_resolver(
                TencentMapProvider(
                    os.environ["TENCENT_MAP_KEY"].strip(),
                    secret_key=os.environ.get("TENCENT_MAP_SK", "").strip() or None,
                )
            ),
        )
        for city, province in (("西安", "陕西"), ("朝阳", "辽宁"), ("香港", "香港")):
            try:
                forecast = await by_code.forecast(city, None, 2)
            except WeatherError as e:
                fail(f"{city}:{e}")
            if province not in forecast.place:
                fail(f"{city}:查到的是「{forecast.place}」,应当在{province}")
            ok(f"{city}(按行政区划代码):{forecast.place}")
    else:
        print("跳过同名城市检查:未配置 TENCENT_MAP_KEY")

    try:
        await provider.forecast("东京", None, 3)
    except WeatherNotCovered:
        ok("东京:天气通不覆盖(符合预期)")
    except WeatherError as e:
        fail(f"东京:{e}")
    else:
        fail("东京:应当返回不覆盖,却查到了结果")

    try:
        await provider.forecast("成都", "2099-01-01", 2)
    except WeatherOutOfRange as e:
        ok(f"超出窗口:{e}")
    except WeatherError as e:
        fail(f"超出窗口:{e}")
    else:
        fail("2099-01-01:应当提示超出预报范围")


asyncio.run(main())
