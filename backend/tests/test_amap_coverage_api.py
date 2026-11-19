"""高德覆盖范围判断、限流重试与地理编码缓存。

数据形态来自真实接口:境外地名会被解析成国内同名的小地方(level 为村庄/乡镇/兴趣点),
而不是空结果;巴黎、纽约这类名字返回 30001 错误。
"""

import httpx
import pytest

from app.llm import FakeLLMClient
from app.main import app, get_map_provider
from app.maps import AmapProvider
from app.weather import AmapWeatherProvider, FallbackWeatherProvider, OpenMeteoProvider

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import post_chat
from test_map_api import POIS, call, tool_events
from test_weather_amap_api import KEY, amap_casts, day, open_meteo_handler
from test_weather_api import setup_weather, weather_call

LIMIT = {"status": "0", "info": "CUQPS_HAS_EXCEEDED_THE_LIMIT", "infocode": "10021"}
ENGINE_ERROR = {"status": "0", "info": "ENGINE_RESPONSE_DATA_ERROR", "infocode": "30001"}


def geo(address: str, level: str, adcode: str = "510100") -> dict:
    return {
        "status": "1",
        "count": "1",
        "geocodes": [
            {"formatted_address": address, "level": level, "adcode": adcode, "location": "104.066,30.572"}
        ],
    }


class AmapStub:
    """按地址返回地理编码。每个地址给一串响应,依次返回,最后一个重复使用。"""

    def __init__(self, geocodes: dict[str, list[dict]]) -> None:
        self._geocodes = {k: list(v) for k, v in geocodes.items()}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/geocode/geo"):
            queue = self._geocodes[request.url.params["address"]]
            return httpx.Response(200, json=queue.pop(0) if len(queue) > 1 else queue[0])
        if path.endswith("/place/text"):
            return httpx.Response(200, json=POIS)
        assert path.endswith("/weather/weatherInfo"), path
        return httpx.Response(
            200, json={"status": "1", "forecasts": [{"city": "成都市", "casts": amap_casts()}]}
        )

    def count(self, suffix: str, **params: str) -> int:
        return sum(
            1
            for r in self.requests
            if r.url.path.endswith(suffix) and all(r.url.params.get(k) == v for k, v in params.items())
        )


def build(stub: AmapStub, open_meteo=None) -> tuple[AmapProvider, FallbackWeatherProvider]:
    amap = AmapProvider(
        KEY, httpx.AsyncClient(transport=httpx.MockTransport(stub)), retry_delay=0, min_interval=0
    )
    om = OpenMeteoProvider(
        httpx.AsyncClient(transport=httpx.MockTransport(open_meteo or open_meteo_handler([])))
    )
    return amap, FallbackWeatherProvider(AmapWeatherProvider(amap), om)


def chat(responses: list, amap: AmapProvider, weather) -> tuple[list, FakeLLMClient]:
    fake = FakeLLMClient(responses)
    client = make_client(fake)
    app.dependency_overrides[get_map_provider] = lambda: amap
    setup_weather(weather)
    return parse_sse(post_chat(client).text), fake


def search(city: str, call_id: str = "m1"):
    return call("search_places", {"city": city, "keyword": "景点"}, call_id)


@pytest.mark.parametrize(
    "city, address, level",
    [
        ("东京", "广西壮族自治区贵港市平南县东京", "村庄"),
        ("大阪", "内蒙古自治区赤峰市巴林右旗大阪镇", "乡镇"),
        ("首尔", "重庆市潼南区首尔", "兴趣点"),
    ],
)
def test_overseas_name_matching_a_small_chinese_place_is_not_covered_by_the_map_tool(city, address, level):
    stub = AmapStub({city: [geo(address, level, "450821")]})
    amap, weather = build(stub)

    events, fake = chat([search(city), "好"], amap, weather)

    result = fake.calls[1][-1].content
    assert "无实时地图数据" in result and "no_map_data" in result
    assert "宽窄巷子" not in result  # 没有拿国内小地方的景点冒充
    assert stub.count("/place/text") == 0
    assert tool_events(events)[-1]["status"] == "done"


def test_overseas_name_matching_a_small_chinese_place_gets_weather_from_open_meteo_instead():
    stub = AmapStub({"东京": [geo("广西壮族自治区贵港市平南县东京", "村庄", "450821")]})
    amap, weather = build(stub)

    events, fake = chat([weather_call({"city": "东京", "start_date": day(0), "days": 2}), "好"], amap, weather)

    result = fake.calls[1][-1].content
    assert "Open-Meteo" in result and "广西" not in result
    assert stub.count("/weather/weatherInfo") == 0


@pytest.mark.parametrize("city", ["巴黎", "纽约", "曼谷"])
def test_geocode_engine_error_for_an_unknown_overseas_name_means_no_coverage(city):
    stub = AmapStub({city: [ENGINE_ERROR]})
    amap, weather = build(stub)

    events, fake = chat([search(city), "好"], amap, weather)

    result = fake.calls[1][-1].content
    assert "无实时地图数据" in result
    assert "缺少" not in result
    assert tool_events(events)[-1]["status"] == "done"


@pytest.mark.parametrize(
    "city, address, level, adcode",
    [
        ("北京", "北京市", "省", "110000"),
        ("成都", "四川省成都市", "市", "510100"),
        ("都江堰", "四川省成都市都江堰市", "区县", "510181"),
    ],
)
def test_mainland_province_city_and_county_names_are_covered(city, address, level, adcode):
    stub = AmapStub({city: [geo(address, level, adcode)]})
    amap, weather = build(stub)

    _, fake = chat([search(city), "好"], amap, weather)

    assert "宽窄巷子" in fake.calls[1][-1].content


def test_per_second_rate_limit_is_retried_and_then_succeeds():
    stub = AmapStub({"成都": [LIMIT, geo("四川省成都市", "市")]})
    amap, weather = build(stub)

    events, fake = chat([search("成都"), "好"], amap, weather)

    assert tool_events(events)[-1]["status"] == "done"
    assert "宽窄巷子" in fake.calls[1][-1].content
    assert stub.count("/geocode/geo") == 2


def test_persistent_rate_limit_gives_up_with_a_clear_error_and_chat_continues():
    stub = AmapStub({"成都": [LIMIT]})
    amap, weather = build(stub)

    events, fake = chat([search("成都"), "好"], amap, weather)

    assert tool_events(events)[-1]["status"] == "error"
    assert "缺少成都的地图" in fake.calls[1][-1].content
    assert stub.count("/geocode/geo") == 3  # 有限次重试,不会无限循环
    assert [n for n, _ in events][-2:] == ["delta", "done"]


def test_the_same_city_is_geocoded_only_once_across_weather_and_map_tools():
    stub = AmapStub({"成都": [geo("四川省成都市", "市")]})
    amap, weather = build(stub)

    chat(
        [weather_call({"city": "成都", "start_date": day(0), "days": 2}), search("成都", "m1"), "好"],
        amap,
        weather,
    )

    assert stub.count("/geocode/geo", address="成都") == 1


def route(origin: str, destination: str, call_id: str):
    return call("get_route", {"city": "成都", "origin": origin, "destination": destination}, call_id)


class RoutingStub(AmapStub):
    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/direction/transit/integrated"):
            self.requests.append(request)
            return httpx.Response(
                200, json={"status": "1", "route": {"transits": [{"distance": "5200", "duration": "1260"}]}}
            )
        if request.url.path.endswith("/geocode/geo") and request.url.params["address"] != "成都":
            self.requests.append(request)
            return httpx.Response(200, json=geo(request.url.params["address"], "兴趣点"))
        return super().__call__(request)


def test_a_place_shared_by_consecutive_routes_is_geocoded_only_once():
    stub = RoutingStub({"成都": [geo("四川省成都市", "市")]})
    amap, weather = build(stub)

    chat([route("宽窄巷子", "武侯祠", "r1"), route("武侯祠", "锦里", "r2"), "好"], amap, weather)

    assert stub.count("/geocode/geo", address="武侯祠") == 1
    assert stub.count("/direction/transit/integrated") == 2


def test_requests_to_amap_are_spaced_out_to_stay_under_the_per_second_quota():
    import time

    stamps: list[float] = []

    class TimedStub(AmapStub):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            stamps.append(time.monotonic())
            return super().__call__(request)

    stub = TimedStub({"成都": [geo("四川省成都市", "市")], "北京": [geo("北京市", "省", "110000")]})
    amap = AmapProvider(
        KEY, httpx.AsyncClient(transport=httpx.MockTransport(stub)), retry_delay=0, min_interval=0.1
    )
    _, weather = build(stub)

    chat([search("成都", "m1"), search("北京", "m2"), "好"], amap, weather)

    assert len(stamps) == 4  # 每个城市:定位 + 搜索
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert min(gaps) >= 0.08
