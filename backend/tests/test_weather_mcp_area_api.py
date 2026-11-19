"""天气通按名称查有歧义:"西安"会返回吉林的西安区,"朝阳"返回北京朝阳区,服务不报错,只是给错的天气。
有高德时先把城市名解析成行政区划代码,再用代码查;代码查不到(香港)就退回按名称查。"""

import httpx

from app.maps import AmapProvider
from app.weather_mcp import McpWeatherProvider, amap_resolver

from test_chat_api import teardown_function  # noqa: F401
from test_weather_amap_api import run, tool_statuses
from test_weather_mcp_api import (
    LONG_TOOL,
    TODAY,
    WEEK_TOOL,
    FakeMcp,
    failure_payload,
    iso,
    payload,
)

BY_NAME = {"西安": ("西安", "吉林"), "香港": ("香港", "香港"), "成都": ("成都", "四川")}  # 同名里最先匹配的
BY_CODE = {"610100": ("西安", "陕西"), "510100": ("成都", "四川"), "810000": None}  # 天气通查不到香港的代码


class AreaMcp(FakeMcp):
    """按 areaCode 或 areaCn 返回不同的地点,和真实服务的行为一致。"""

    async def call(self, tool: str, arguments: dict) -> str:
        self.calls.append((tool, dict(arguments)))
        hit = (
            BY_CODE.get(arguments["areaCode"])
            if "areaCode" in arguments
            else BY_NAME.get(arguments.get("areaCn"))
        )
        if hit is None:
            return failure_payload(3, "地区代码或名称错误,请参考基础数据")
        return payload(tool, *hit)


class Resolver:
    """城市名 -> 行政区划代码;codes 里没有的返回 None,"炸"会抛异常。"""

    def __init__(self, codes: dict[str, str]) -> None:
        self.codes = codes
        self.calls: list[str] = []

    async def __call__(self, city: str) -> str | None:
        self.calls.append(city)
        if city == "炸":
            raise RuntimeError("高德挂了")
        return self.codes.get(city)


def provider(caller: FakeMcp, resolver: Resolver | None) -> McpWeatherProvider:
    return McpWeatherProvider(caller, today=lambda: TODAY, resolve=resolver)


def query(city: str, days: int = 3) -> dict:
    return {"city": city, "start_date": iso(0), "days": days}


def test_a_name_shared_with_another_place_is_queried_by_administrative_code():
    caller = AreaMcp()
    resolver = Resolver({"西安": "610100"})

    events, fake = run(provider(caller, resolver), query("西安"))

    assert caller.calls == [(WEEK_TOOL, {"areaCode": "610100"})]  # 不是 {"areaCn": "西安"}
    result = fake.calls[1][-1].content
    assert "西安,陕西,中国" in result and "吉林" not in result
    assert tool_statuses(events)[-1] == "done"


def test_without_a_resolver_the_name_is_used_as_before():
    caller = AreaMcp()

    run(provider(caller, None), query("成都"))

    assert caller.calls == [(WEEK_TOOL, {"areaCn": "成都"})]


def test_a_code_the_service_does_not_know_falls_back_to_the_name():
    caller = AreaMcp()
    resolver = Resolver({"香港": "810000"})

    events, fake = run(provider(caller, resolver), query("香港"))

    assert caller.calls == [
        (WEEK_TOOL, {"areaCode": "810000"}),
        (WEEK_TOOL, {"areaCn": "香港"}),
    ]
    assert tool_statuses(events)[-1] == "done"
    assert "「香港,中国」" in fake.calls[1][-1].content  # 省和城市同名时只写一次


def test_a_name_the_resolver_cannot_place_is_queried_by_name():
    caller = AreaMcp()

    events, _ = run(provider(caller, Resolver({})), query("成都"))

    assert caller.calls == [(WEEK_TOOL, {"areaCn": "成都"})]
    assert tool_statuses(events)[-1] == "done"


def test_a_failing_resolver_does_not_break_the_weather_lookup():
    caller = AreaMcp()
    caller_calls_before = len(caller.calls)

    events, fake = run(provider(caller, Resolver({})), query("炸"))

    assert len(caller.calls) > caller_calls_before  # 照样去查了(按名称)
    assert caller.calls[0] == (WEEK_TOOL, {"areaCn": "炸"})
    assert "error" not in [n for n, _ in events]


def test_the_city_is_resolved_once_even_when_a_trip_needs_both_tools():
    caller = AreaMcp()
    resolver = Resolver({"成都": "510100"})

    run(provider(caller, resolver), query("成都", days=10))

    assert {tool for tool, _ in caller.calls} == {WEEK_TOOL, LONG_TOOL}
    assert resolver.calls == ["成都"]
    assert all(args == {"areaCode": "510100"} for _, args in caller.calls)


def amap_geocoding(body: dict | None = None, status: int = 200) -> AmapProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AmapProvider("test-amap-key", client, retry_delay=0, min_interval=0)


def city_geocode(address: str, level: str, adcode: str) -> dict:
    return {
        "status": "1",
        "count": "1",
        "geocodes": [{"formatted_address": address, "level": level, "adcode": adcode, "location": "1,1"}],
    }


async def test_the_amap_resolver_returns_the_administrative_code():
    resolve = amap_resolver(amap_geocoding(city_geocode("陕西省西安市", "市", "610100")))

    assert await resolve("西安") == "610100"


async def test_the_amap_resolver_returns_nothing_for_places_amap_does_not_cover():
    no_match = {"status": "1", "count": "0", "geocodes": []}

    assert await amap_resolver(amap_geocoding(no_match))("东京") is None


async def test_the_amap_resolver_returns_nothing_when_amap_fails():
    assert await amap_resolver(amap_geocoding(status=500))("西安") is None
