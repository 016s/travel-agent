import httpx

from fakes import ScriptedChatModel, tool_reply
from app.main import app, get_map_provider

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response
from tencent_fakes import NO_CITY, POIS, error, route_body, tencent_map  # noqa: F401


def setup_map(provider) -> None:
    app.dependency_overrides[get_map_provider] = lambda: provider


def call(name: str, arguments: dict, call_id: str = "m1"):
    return tool_reply((call_id, name, arguments))


def tool_events(events):
    return [data for name, data in events if name == "tool"]


def test_search_places_returns_map_poi_data_to_model_and_shows_activity():
    provider, seen = tencent_map()
    fake = ScriptedChatModel([call("search_places", {"city": "成都", "keyword": "景点"}), "推荐宽窄巷子"])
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


def test_search_is_limited_to_the_city_and_does_not_auto_extend_to_other_places():
    provider, seen = tencent_map()
    fake = ScriptedChatModel([call("search_places", {"city": "成都", "keyword": "景点"}), "好"])
    client = make_client(fake)
    setup_map(provider)

    post_chat(client)

    search = next(r for r in seen if r.url.path == "/ws/place/v1/search")
    # 用行政区划代码限定城市,auto_extend=0;并带上城市中心点,泛词优先就近
    assert search.url.params["boundary"] == "region(510100,0,30.572815,104.066801)"
    assert search.url.params["keyword"] == "景点"


def test_route_returns_travel_time_and_mode():
    provider, seen = tencent_map()
    args = {"city": "成都", "origin": "宽窄巷子", "destination": "武侯祠", "mode": "transit"}
    fake = ScriptedChatModel([call("get_route", args), "坐地铁约 21 分钟"])
    client = make_client(fake)
    setup_map(provider)

    events = parse_sse(post_chat(client).text)

    assert tool_events(events)[-1]["status"] == "done"
    result = fake.calls[1][-1].content
    assert "21 分钟" in result  # 路线规划返回的 duration 本来就是分钟
    assert "公交" in result or "地铁" in result
    assert "预估票价约 4 元" in result  # 公交价格以分为单位返回(price_unit=1)
    route = next(r for r in seen if r.url.path == "/ws/direction/v1/transit/")
    assert route.url.params["from"] == "30.67,104.055"  # 纬度在前,经度在后
    assert route.url.params["price_unit"] == "1"


def test_route_goes_to_the_poi_entrance_when_the_place_has_a_poi_id():
    provider, seen = tencent_map()
    args = {"city": "成都", "origin": "宽窄巷子", "destination": "武侯祠", "mode": "walking"}
    fake = ScriptedChatModel([call("get_route", args), "好"])
    client = make_client(fake)
    setup_map(provider)

    post_chat(client)

    route = next(r for r in seen if r.url.path == "/ws/direction/v1/walking/")
    assert route.url.params["from_poi"] == "1001" and route.url.params["to_poi"] == "1002"


def test_driving_route_mentions_the_toll_when_there_is_one():
    provider, _ = tencent_map({"/ws/direction/v1/driving/": route_body(95, 120000, toll=60)})
    args = {"city": "成都", "origin": "宽窄巷子", "destination": "武侯祠", "mode": "driving"}
    fake = ScriptedChatModel([call("get_route", args), "好"])
    client = make_client(fake)
    setup_map(provider)

    post_chat(client)

    assert "高速过路费约 60 元" in fake.calls[1][-1].content


def test_bicycling_is_a_supported_mode():
    provider, seen = tencent_map()
    args = {"city": "成都", "origin": "宽窄巷子", "destination": "武侯祠", "mode": "bicycling"}
    fake = ScriptedChatModel([call("get_route", args), "好"])
    client = make_client(fake)
    setup_map(provider)

    post_chat(client)

    assert "骑行" in fake.calls[1][-1].content
    assert any(r.url.path == "/ws/direction/v1/bicycling/" for r in seen)


def test_destination_outside_mainland_china_reports_no_coverage_to_model():
    provider, _ = tencent_map({"/ws/district/v1/search": NO_CITY})
    fake = ScriptedChatModel([call("search_places", {"city": "东京", "keyword": "景点"}), "按我的了解安排东京"])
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
    fake = ScriptedChatModel([tool_call_response(itinerary), "好了"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert events[0][1]["days"][0]["items"][0]["no_map_data"] is True


def test_map_failure_does_not_break_chat_and_tells_model_data_is_missing():
    provider, _ = tencent_map(handler=lambda request: httpx.Response(500))
    fake = ScriptedChatModel([call("search_places", {"city": "成都", "keyword": "景点"}), "暂时查不到地图数据"])
    client = make_client(fake)
    setup_map(provider)

    response = post_chat(client)
    events = parse_sse(response.text)

    assert response.status_code == 200
    assert tool_events(events)[-1]["status"] == "error"
    assert "error" not in [n for n, _ in events]
    assert [n for n, _ in events][-2:] == ["delta", "done"]
    assert "缺少成都的地图数据" in fake.calls[1][-1].content


def test_tencent_api_error_status_is_treated_as_failure_without_leaking_the_key():
    provider, _ = tencent_map({"/ws/district/v1/search": error(190, "无效的KEY test-key")})
    fake = ScriptedChatModel([call("search_places", {"city": "成都", "keyword": "景点"}), "好"])
    client = make_client(fake)
    setup_map(provider)

    events = parse_sse(post_chat(client).text)

    assert tool_events(events)[-1]["status"] == "error"
    assert "test-key" not in fake.calls[1][-1].content
    assert "test-key" not in str(events)


def test_map_tools_are_offered_only_when_a_provider_is_configured():
    fake = ScriptedChatModel(["好", "好"])
    client = make_client(fake)

    app.dependency_overrides[get_map_provider] = lambda: None
    post_chat(client)
    provider, _ = tencent_map()
    setup_map(provider)
    post_chat(client)

    new_tools = {"search_nearby", "get_travel_matrix", "get_intercity_route"}
    assert not ({"search_places", "get_route"} | new_tools) & set(fake.tools_offered[0])
    assert {"search_places", "get_route"} | new_tools <= set(fake.tools_offered[1])
