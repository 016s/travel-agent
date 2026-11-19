"""McpToolClient 走真实的 MCP 协议:对端是进程内的 MCP 服务(不碰网络、不碰真实服务)。"""

import logging
from datetime import date

import pytest
from mcp.server.mcpserver import MCPServer

from app.weather import WeatherError
from app.weather_mcp import McpToolClient, McpToolError, McpWeatherProvider

from test_weather_mcp_api import LONG_TOOL, SECRET, TODAY, WEEK_TOOL, iso, payload, weather_of


def weather_server() -> MCPServer:
    server = MCPServer("fake-tianqitong")

    @server.tool(name=WEEK_TOOL, description="查询未来7日天气。")
    def week(areaCn: str = "") -> str:
        return payload(WEEK_TOOL, areaCn or "成都")

    @server.tool(name=LONG_TOOL, description="查询未来15日天气。")
    def long(areaCn: str = "") -> str:
        return payload(LONG_TOOL, areaCn or "成都")

    @server.tool(name="会出错的工具")
    def broken(areaCn: str = "") -> str:
        raise RuntimeError(f"内部细节 {SECRET}")

    return server


async def test_the_client_returns_the_text_of_a_tool_call():
    client = McpToolClient(weather_server())

    text = await client.call(WEEK_TOOL, {"areaCn": "都江堰"})

    assert "都江堰" in text and '"code": 0' in text


async def test_a_provider_built_on_the_real_client_returns_a_forecast():
    provider = McpWeatherProvider(McpToolClient(weather_server()), today=lambda: TODAY)

    forecast = await provider.forecast("成都", iso(0), 10)

    assert len(forecast.days) == 10 and forecast.unavailable == []
    assert forecast.days[0].summary == weather_of(1)
    assert forecast.days[6].date == "2026-12-01"  # 跨月
    assert forecast.source == "天气通"


async def test_a_tool_error_from_the_service_is_raised_as_mcp_tool_error():
    client = McpToolClient(weather_server())

    with pytest.raises(McpToolError) as info:
        await client.call("会出错的工具", {"areaCn": "成都"})

    assert SECRET not in str(info.value)  # 服务端的内部细节不会跟着异常传出来


async def test_calling_a_tool_the_service_does_not_have_is_an_error():
    client = McpToolClient(weather_server())

    with pytest.raises(McpToolError):
        await client.call("不存在的工具", {})


async def test_an_unreachable_service_fails_quickly_and_never_shows_the_address(caplog):
    # 端口 9 没有服务,连接会被立即拒绝;地址里夹着"密钥"
    provider = McpWeatherProvider(McpToolClient(f"http://127.0.0.1:9/mcp/{SECRET}"), today=date.today)

    with caplog.at_level(logging.WARNING), pytest.raises(WeatherError) as info:
        await provider.forecast("成都", None, 2)

    assert SECRET not in str(info.value) and SECRET not in caplog.text
    assert "天气通" in caplog.text
