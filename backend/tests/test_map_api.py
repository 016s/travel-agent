import httpx

from app.llm import FakeLLMClient, LLMResponse, ToolCall
from app.main import app, get_map_provider
from app.maps import AmapProvider

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response

CITY_GEOCODE = {
    "status": "1",
    "count": "1",
    "geocodes": [
        {
            "formatted_address": "四川省成都市",
            "level": "市",
            "adcode": "510100",
            "location": "104.066,30.572",
        }
    ],
}
NO_GEOCODE = {"status": "1", "count": "0", "geocodes": []}
POIS = {
    "status": "1",
    "pois": [
        {"name": "宽窄巷子", "address": "长顺上街", "location": "104.055,30.670", "type": "风景名胜"},
        {"name": "武侯祠", "address": "武侯祠大街", "location": "104.047,30.646", "type": "风景名胜"},
    ],
}


def amap(handler=None) -> tuple[AmapProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def default(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith("/geocode/geo"):
            return httpx.Response(200, json=CITY_GEOCODE)
        if path.endswith("/place/text"):
            return httpx.Response(200, json=POIS)
        if path.endswith("/direction/walking"):
            return httpx.Response(
                200, json={"status": "1", "route": {"paths": [{"distance": "1800", "duration": "1500"}]}}
            )
        if path.endswith("/direction/transit/integrated"):
            return httpx.Response(
                200, json={"status": "1", "route": {"transits": [{"distance": "5200", "duration": "1260"}]}}
            )
        raise AssertionError(f"未预期的请求 {request.url}")

    transport = httpx.MockTransport(handler or default)
    return AmapProvider("test-key", httpx.AsyncClient(transport=transport)), seen


def setup_map(provider) -> None:
    app.dependency_overrides[get_map_provider] = lambda: provider


def call(name: str, arguments: dict, call_id: str = "m1") -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)], finish_reason="tool_calls")


def tool_events(events):
    return [data for name, data in events if name == "tool"]


def test_search_places_returns_map_poi_data_to_model_and_shows_activity():
    provider, seen = amap()
    fake = FakeLLMClient([call("search_places", {"city": "成都", "keyword": "景点"}), "推荐宽窄巷子"])
    client = make_client(fake)
    setup_map(provider)

    events = parse_sse(post_chat(client).text)

    assert tool_events(events) == [
        {"name": "search_places", "status": "running", "label": "正在查询成都的景点"},
        {"name": "search_places", "status": "done", "label": "正在查询成都的景点"},
    ]
    result = fake.calls[1][-1].content
    assert "宽窄巷子" in result and "武侯祠" in result
    assert "地图数据" in result  # 提醒模型这些条目 source 应为 map
    assert all(r.url.params["key"] == "test-key" for r in seen)


def test_route_returns_travel_time_and_mode():
    provider, seen = amap()
    args = {"city": "成都", "origin": "宽窄巷子", "destination": "武侯祠", "mode": "transit"}
    fake = FakeLLMClient([call("get_route", args), "坐地铁约 21 分钟"])
    client = make_client(fake)
    setup_map(provider)

    events = parse_sse(post_chat(client).text)

    assert tool_events(events)[-1]["status"] == "done"
    result = fake.calls[1][-1].content
    assert "21 分钟" in result  # 1260 秒
    assert "公交" in result or "地铁" in result
    assert any(r.url.path.endswith("/direction/transit/integrated") for r in seen)


def test_destination_outside_mainland_china_reports_no_coverage_to_model():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=NO_GEOCODE)

    provider, _ = amap(handler)
    fake = FakeLLMClient([call("search_places", {"city": "东京", "keyword": "景点"}), "按我的了解安排东京"])
    client = make_client(fake)
    setup_map(provider)

    events = parse_sse(post_chat(client).text)

    assert [n for n, _ in events][-2:] == ["delta", "done"]
    result = fake.calls[1][-1].content
    assert "无实时地图数据" in result
    assert "no_map_data" in result  # 境内但没数据的地方(如台湾)要在条目上标注
    assert "只支持国内" in result  # 境外则不规划,告诉用户并推荐国内去处


def test_itinerary_item_can_be_flagged_as_having_no_live_map_data():
    item = {**ITINERARY["days"][0]["items"][0], "place": "浅草寺", "no_map_data": True}
    itinerary = {**ITINERARY, "destination": "东京", "days": [{**ITINERARY["days"][0], "items": [item]}]}
    fake = FakeLLMClient([tool_call_response(itinerary), "好了"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert events[0][1]["days"][0]["items"][0]["no_map_data"] is True


def test_map_failure_does_not_break_chat_and_tells_model_data_is_missing():
    provider, _ = amap(lambda request: httpx.Response(500))
    fake = FakeLLMClient([call("search_places", {"city": "成都", "keyword": "景点"}), "暂时查不到地图数据"])
    client = make_client(fake)
    setup_map(provider)

    response = post_chat(client)
    events = parse_sse(response.text)

    assert response.status_code == 200
    assert tool_events(events)[-1]["status"] == "error"
    assert "error" not in [n for n, _ in events]
    assert [n for n, _ in events][-2:] == ["delta", "done"]
    assert "缺少成都的地图数据" in fake.calls[1][-1].content


def test_amap_api_error_status_is_treated_as_failure_without_leaking_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "0", "info": "INVALID_USER_KEY", "infocode": "10001"})

    provider, _ = amap(handler)
    fake = FakeLLMClient([call("search_places", {"city": "成都", "keyword": "景点"}), "好"])
    client = make_client(fake)
    setup_map(provider)

    events = parse_sse(post_chat(client).text)

    assert tool_events(events)[-1]["status"] == "error"
    assert "test-key" not in fake.calls[1][-1].content
    assert "test-key" not in str(events)


def test_map_tools_are_offered_only_when_a_provider_is_configured():
    fake = FakeLLMClient(["好", "好"])
    client = make_client(fake)

    app.dependency_overrides[get_map_provider] = lambda: None
    post_chat(client)
    provider, _ = amap()
    setup_map(provider)
    post_chat(client)

    assert "search_places" not in fake.tools_offered[0]
    assert {"search_places", "get_route"} <= set(fake.tools_offered[1])
