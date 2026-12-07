"""地图覆盖范围判断、限流重试与行政区划缓存。

城市用行政区划搜索定位,它只匹配行政区:境外地名要么没有结果,要么匹配不上同名的国内小地方
(乡镇街道的 ID 比省市区县长,也会被过滤掉)。台湾用另一套坐标系,按没有实时地图数据处理。
"""

import time

import httpx
import pytest

from fakes import ScriptedChatModel
from app.main import app, get_map_provider
from app.weather import TencentWeatherProvider

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import post_chat
from test_map_api import call, tool_events
from test_weather_api import setup_weather, weather_call
from tencent_fakes import day, weather_body
from tencent_fakes import NO_CITY, NOT_FOUND, POIS, city, district_search, error, poi, tencent_map

LIMIT = error(120, "每秒请求量已达上限")


def chat(responses: list, provider, weather=None) -> tuple[list, ScriptedChatModel]:
    fake = ScriptedChatModel(responses)
    client = make_client(fake)
    app.dependency_overrides[get_map_provider] = lambda: provider
    setup_weather(weather or TencentWeatherProvider(provider))
    return parse_sse(post_chat(client).text), fake


def search(name: str, call_id: str = "m1"):
    return call("search_places", {"city": name, "keyword": "景点"}, call_id)


def count(seen: list[httpx.Request], path: str, **params: str) -> int:
    return sum(
        1
        for r in seen
        if r.url.path == path and all(r.url.params.get(k) == v for k, v in params.items())
    )


@pytest.mark.parametrize(
    "name, found",
    [
        ("东京", district_search()),  # 没有这个行政区
        ("大阪", district_search(city("152822105", "大阪", "大阪镇", 41.0, 117.0))),  # 9 位:乡镇,不是城市
        ("首尔", district_search(city("500152", "潼南", "重庆市潼南区", 30.2, 105.8))),  # 匹配不上名字
        ("巴黎", error(347, "查询无结果")),
        ("纽约", NO_CITY),
    ],
)
def test_overseas_names_are_not_covered_and_no_domestic_place_is_passed_off_for_them(name, found):
    provider, seen = tencent_map({"/ws/district/v1/search": found})

    events, fake = chat([search(name), "好"], provider)

    result = fake.calls[1][-1].content
    assert "无实时地图数据" in result and "no_map_data" in result
    assert "宽窄巷子" not in result
    assert count(seen, "/ws/place/v1/search") == 0
    assert tool_events(events)[-1]["status"] == "done"


def test_an_overseas_name_is_not_given_a_domestic_places_weather():
    provider, seen = tencent_map({"/ws/district/v1/search": NO_CITY})

    _, fake = chat([weather_call({"city": "东京", "start_date": day(0), "days": 2}), "好"], provider)

    assert "不在腾讯天气覆盖范围内" in fake.calls[1][-1].content
    assert count(seen, "/ws/weather/v1/") == 0


@pytest.mark.parametrize(
    "name, found, poi_adcode",
    [
        ("北京", city("110000", "北京", "北京市", 39.9, 116.4), 110105),
        ("成都", city("510100", "成都", "成都市", 30.57, 104.06), 510105),
        ("都江堰", city("510181", "都江堰", "都江堰市", 31.0, 103.6), 510181),
        ("香港", city("810000", "香港", "香港特别行政区", 22.3, 114.2), 810005),
    ],
)
def test_mainland_municipality_hong_kong_city_and_county_names_are_covered(name, found, poi_adcode):
    body = {**POIS, "data": [poi("某景点", 30.6, 104.0, ad_info={"adcode": poi_adcode})]}
    provider, _ = tencent_map({"/ws/district/v1/search": district_search(found), "/ws/place/v1/search": body})

    _, fake = chat([search(name), "好"], provider)

    assert "某景点" in fake.calls[1][-1].content


def test_taiwan_has_no_live_map_data_because_it_uses_a_different_coordinate_system():
    provider, seen = tencent_map(
        {"/ws/district/v1/search": district_search(city("710100", "台北", "台北市", 25.0, 121.5))}
    )

    events, fake = chat([search("台北"), "好"], provider)

    result = fake.calls[1][-1].content
    assert "无实时地图数据" in result and "no_map_data" in result
    assert count(seen, "/ws/place/v1/search") == 0
    assert tool_events(events)[-1]["status"] == "done"


def test_per_second_rate_limit_is_retried_and_then_succeeds():
    attempts = []

    def flaky(request: httpx.Request) -> dict:
        attempts.append(1)
        return LIMIT if len(attempts) == 1 else district_search(city("510100", "成都", "成都市", 30.57, 104.06))

    provider, seen = tencent_map({"/ws/district/v1/search": flaky})

    events, fake = chat([search("成都"), "好"], provider)

    assert tool_events(events)[-1]["status"] == "done"
    assert "宽窄巷子" in fake.calls[1][-1].content
    assert count(seen, "/ws/district/v1/search") == 2


def test_persistent_rate_limit_gives_up_with_a_clear_error_and_chat_continues():
    provider, seen = tencent_map({"/ws/district/v1/search": LIMIT})

    events, fake = chat([search("成都"), "好"], provider)

    assert tool_events(events)[-1]["status"] == "error"
    assert "缺少成都的地图" in fake.calls[1][-1].content
    assert "太频繁" in fake.calls[1][-1].content
    assert count(seen, "/ws/district/v1/search") == 3  # 有限次重试,不会无限循环
    assert [n for n, _ in events][-2:] == ["delta", "done"]


def test_a_used_up_daily_quota_is_reported_without_retrying():
    provider, seen = tencent_map({"/ws/district/v1/search": error(121, "每日调用量已达上限")})

    events, fake = chat([search("成都"), "好"], provider)

    assert tool_events(events)[-1]["status"] == "error"
    assert "今天的调用额度已用完" in fake.calls[1][-1].content
    assert count(seen, "/ws/district/v1/search") == 1


def test_the_same_city_is_located_only_once_across_weather_and_map_tools():
    provider, seen = tencent_map({"/ws/weather/v1/": weather_body()})

    chat(
        [weather_call({"city": "成都", "start_date": day(0), "days": 2}), search("成都", "m1"), "好"],
        provider,
    )

    assert count(seen, "/ws/district/v1/search", keyword="成都") == 1


def route(origin: str, destination: str, call_id: str):
    return call("get_route", {"city": "成都", "origin": origin, "destination": destination}, call_id)


def test_a_place_shared_by_consecutive_routes_is_looked_up_only_once():
    provider, seen = tencent_map()

    chat([route("宽窄巷子", "武侯祠", "r1"), route("武侯祠", "锦里", "r2"), "好"], provider)

    assert count(seen, "/ws/place/v1/suggestion", keyword="武侯祠") == 1
    assert count(seen, "/ws/direction/v1/transit/") == 2


def test_requests_to_tencent_are_spaced_out_to_stay_under_the_per_second_quota():
    stamps: list[float] = []

    def timed(request: httpx.Request) -> httpx.Response:
        stamps.append(time.monotonic())
        body = district_search(
            city("110000", "北京", "北京市", 39.9, 116.4)
            if request.url.params.get("keyword") == "北京"
            else city("510100", "成都", "成都市", 30.57, 104.06)
        ) if request.url.path == "/ws/district/v1/search" else {**POIS, "data": [poi("某景点", 30.6, 104.0, ad_info={"adcode": 110105})]}
        return httpx.Response(200, json=body)

    provider, _ = tencent_map(handler=timed, min_interval=0.1)

    chat([search("成都", "m1"), search("北京", "m2"), "好"], provider)

    assert len(stamps) == 4  # 每个城市:定位 + 搜索
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert min(gaps) >= 0.08


def test_places_found_outside_the_searched_region_are_not_passed_off_as_map_data():
    # 万一接口回了区域外的结果(比如别的城市的同名景点),不能当作这个城市的地图数据
    outside = {**POIS, "data": [poi("故宫博物院", 39.9, 116.4, ad_info={"adcode": 110101}), poi("雍和宫", 39.9, 116.4, ad_info={"adcode": 110101})]}
    provider, _ = tencent_map({"/ws/place/v1/search": outside})

    events, fake = chat([search("成都"), "好"], provider)

    result = fake.calls[1][-1].content
    assert "故宫博物院" not in result and "雍和宫" not in result
    assert "无实时地图数据" in result and "no_map_data" in result
    assert tool_events(events)[-1]["status"] == "done"


def test_only_places_inside_the_searched_region_are_kept():
    mixed = {
        **POIS,
        "data": [
            poi("宽窄巷子", 30.67, 104.05, ad_info={"adcode": 510105}),
            poi("故宫博物院", 39.9, 116.4, ad_info={"adcode": 110101}),
            poi("武侯祠", 30.64, 104.04, ad_info={"adcode": 510107}),
        ],
    }
    provider, _ = tencent_map({"/ws/place/v1/search": mixed})

    _, fake = chat([search("成都"), "好"], provider)

    result = fake.calls[1][-1].content
    assert "宽窄巷子" in result and "武侯祠" in result
    assert "故宫博物院" not in result


def test_bus_lines_and_districts_in_the_results_are_not_places_to_visit():
    mixed = {
        **POIS,
        "data": [
            poi("宽窄巷子", 30.67, 104.05),
            poi("5路公交", 30.6, 104.0, type=3),
            poi("青羊区", 30.6, 104.0, type=4),
            poi("武侯祠地铁站", 30.6, 104.0, type=2),
        ],
    }
    provider, _ = tencent_map({"/ws/place/v1/search": mixed})

    _, fake = chat([search("成都"), "好"], provider)

    result = fake.calls[1][-1].content
    assert "宽窄巷子" in result and "武侯祠地铁站" in result
    assert "5路公交" not in result and "青羊区" not in result


def test_a_district_search_is_limited_to_that_district_not_the_whole_city():
    provider, seen = tencent_map(
        {"/ws/district/v1/search": district_search(city("510181", "都江堰", "都江堰市", 31.0, 103.6))}
    )

    chat([search("都江堰"), "好"], provider)

    boundary = next(r for r in seen if r.url.path == "/ws/place/v1/search").url.params["boundary"]
    assert boundary.startswith("region(510181,2,")  # 2:限制在当前区县,不自动扩大


def test_a_province_cannot_be_searched_so_the_model_is_told_to_pick_a_city_not_that_there_is_no_data():
    # 真实接口:省级范围的地点搜索什么都不返回(直辖市、港澳可以)
    provider, seen = tencent_map({"/ws/district/v1/search": district_search(city("510000", "四川", "四川省", 30.6, 102.7))})

    events, fake = chat([search("四川"), "好"], provider)

    result = fake.calls[1][-1].content
    assert tool_events(events)[-1]["status"] == "error"
    assert "省级区域" in result and "具体城市" in result
    assert "缺少" not in result  # 不是没有数据,不要让模型这么回复用户
    assert count(seen, "/ws/place/v1/search") == 0


def test_route_endpoints_found_outside_the_region_are_rejected():
    def suggestion(request: httpx.Request) -> dict:
        if request.url.params["keyword"] == NOT_FOUND:
            return {"status": 0, "data": []}
        return {
            "status": 0,
            "data": [
                {"id": "1", "title": "故宫", "type": 0, "adcode": 110101, "location": {"lat": 39.9, "lng": 116.4}}
            ],
        }

    provider, seen = tencent_map(
        {
            "/ws/place/v1/suggestion": suggestion,
            # 兜底的地址解析也解析到了北京
            "/ws/geocoder/v1/": {
                "status": 0,
                "result": {
                    "location": {"lat": 39.9, "lng": 116.4},
                    "ad_info": {"adcode": "110101"},
                    "reliability": 10,
                    "level": 11,
                },
            },
        }
    )

    events, fake = chat([call("get_route", {"city": "成都", "origin": "故宫", "destination": "武侯祠"}), "好"], provider)

    assert tool_events(events)[-1]["status"] == "error"
    assert "找不到地点" in fake.calls[1][-1].content
    assert count(seen, "/ws/direction/v1/transit/") == 0
