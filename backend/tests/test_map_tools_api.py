"""新增的三个地图工具在聊天接口这一层的行为:周边搜索、耗时矩阵、跨城交通。
活动提示的文字、回传给模型的文字、参数不对或查不到时的降级。"""

import httpx

from fakes import ScriptedChatModel
from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import post_chat
from test_map_api import call, setup_map, tool_events
from test_map_provider_api import INTERCITY, two_cities
from tencent_fakes import POIS, error, poi, tencent_map


def run(provider, name: str, args: dict):
    fake = ScriptedChatModel([call(name, args), "好"])
    client = make_client(fake)
    setup_map(provider)
    events = parse_sse(post_chat(client).text)
    return events, fake


def result_of(fake) -> str:
    return fake.calls[1][-1].content


def test_nearby_search_shows_activity_and_gives_the_model_distances_and_sources():
    body = {**POIS, "data": [poi("老码头火锅", 30.67, 104.05, _distance=312, tel="028-123", category="美食:中餐厅:火锅店")]}
    provider, _ = tencent_map({"/ws/place/v1/search": body})

    events, fake = run(provider, "search_nearby", {"city": "成都", "place": "宽窄巷子", "keyword": "火锅"})

    assert tool_events(events) == [
        {"name": "search_nearby", "status": "running", "label": "正在查询宽窄巷子周边的火锅"},
        {"name": "search_nearby", "status": "done", "label": "正在查询宽窄巷子周边的火锅"},
    ]
    result = result_of(fake)
    assert "「宽窄巷子」周边 1000 米内的火锅" in result
    assert "老码头火锅(火锅店)" in result and "距离约 312 米" in result and "电话 028-123" in result
    assert "source 填 map" in result and "腾讯地图数据" in result


def test_nearby_search_with_nothing_found_suggests_trying_another_keyword():
    provider, _ = tencent_map({"/ws/place/v1/search": error(347, "查询无结果")})

    events, fake = run(provider, "search_nearby", {"city": "成都", "place": "宽窄巷子", "keyword": "冲浪"})

    assert tool_events(events)[-1]["status"] == "done"  # 没搜到不是故障
    assert "没有搜到" in result_of(fake) and "search_places" in result_of(fake)


def test_nearby_search_needs_a_place_and_a_keyword():
    provider, seen = tencent_map()

    events, fake = run(provider, "search_nearby", {"city": "成都", "place": "", "keyword": "火锅"})

    assert tool_events(events)[-1]["status"] == "error"
    assert "place 和 keyword 都要填" in result_of(fake)
    assert seen == []


def test_nearby_search_outside_the_covered_area_reports_no_coverage():
    from tencent_fakes import NO_CITY

    provider, _ = tencent_map({"/ws/district/v1/search": NO_CITY})

    _, fake = run(provider, "search_nearby", {"city": "东京", "place": "浅草寺", "keyword": "拉面"})

    assert "无实时地图数据" in result_of(fake)


def test_travel_matrix_lists_minutes_between_every_pair_for_ordering_a_day():
    provider, _ = tencent_map()

    events, fake = run(
        provider, "get_travel_matrix", {"city": "成都", "places": ["宽窄巷子", "武侯祠", "锦里"], "mode": "walking"}
    )

    assert tool_events(events)[0]["label"] == "正在比较成都几个地点之间的路程"
    result = result_of(fake)
    assert "从「宽窄巷子」出发:武侯祠 " in result and "分钟/" in result and "锦里 " in result
    assert "步行" in result
    assert "仍要用 get_route 查" in result  # 提醒模型:条目的路程不能拿这里的数字填


def test_travel_matrix_defaults_to_driving():
    provider, seen = tencent_map()

    run(provider, "get_travel_matrix", {"city": "成都", "places": ["宽窄巷子", "武侯祠"]})

    assert next(r for r in seen if r.url.path == "/ws/distance/v1/matrix").url.params["mode"] == "driving"


def test_travel_matrix_rejects_places_that_are_not_a_list_of_names():
    provider, seen = tencent_map()

    events, fake = run(provider, "get_travel_matrix", {"city": "成都", "places": "宽窄巷子,武侯祠"})

    assert tool_events(events)[-1]["status"] == "error"
    assert "places 要写成地点名的列表" in result_of(fake)
    assert seen == []


def test_travel_matrix_with_too_many_places_tells_the_model_the_limit():
    provider, _ = tencent_map()

    events, fake = run(provider, "get_travel_matrix", {"city": "成都", "places": [f"地点{i}" for i in range(7)]})

    assert tool_events(events)[-1]["status"] == "error"
    assert "最多一次查 6 个" in result_of(fake)


def test_travel_matrix_rejects_transit_because_the_interface_has_no_such_mode():
    provider, _ = tencent_map()

    events, fake = run(
        provider, "get_travel_matrix", {"city": "成都", "places": ["宽窄巷子", "武侯祠"], "mode": "transit"}
    )

    assert tool_events(events)[-1]["status"] == "error"
    assert "不支持出行方式 transit" in result_of(fake)


def test_intercity_route_gives_the_model_trains_and_reminds_about_the_ticketing_platform():
    provider, _ = tencent_map({"/ws/district/v1/search": two_cities, "/ws/direction/v1/transit/": INTERCITY})

    events, fake = run(provider, "get_intercity_route", {"origin_city": "成都", "destination_city": "重庆"})

    assert tool_events(events)[0]["label"] == "正在查询成都到重庆的交通"
    result = result_of(fake)
    assert "方案1:全程约 1 小时 35 分钟,票价约 155 元" in result
    assert "火车 G8501 成都东→重庆北 08:12→09:50" in result
    assert "以购票平台为准" in result


def test_intercity_route_with_nothing_found_points_to_web_search_and_does_not_invent_trains():
    provider, _ = tencent_map({"/ws/district/v1/search": two_cities, "/ws/direction/v1/transit/": error(335)})

    events, fake = run(provider, "get_intercity_route", {"origin_city": "成都", "destination_city": "重庆"})

    assert tool_events(events)[-1]["status"] == "done"
    assert "没有查到成都到重庆的公共交通方案" in result_of(fake) and "web_search" in result_of(fake)


def test_intercity_route_service_failure_tells_the_model_not_to_make_up_trains():
    provider, _ = tencent_map({"/ws/district/v1/search": two_cities}, handler=lambda request: httpx.Response(500))

    events, fake = run(provider, "get_intercity_route", {"origin_city": "成都", "destination_city": "重庆"})

    assert tool_events(events)[-1]["status"] == "error"
    assert "缺少成都到重庆的交通数据" in result_of(fake)
    assert "不要编造车次和票价" in result_of(fake)


def test_intercity_route_needs_both_cities():
    provider, seen = tencent_map()

    events, fake = run(provider, "get_intercity_route", {"origin_city": "成都", "destination_city": ""})

    assert tool_events(events)[-1]["status"] == "error"
    assert "origin_city 和 destination_city 都要填" in result_of(fake)
    assert seen == []


def test_the_prompt_tells_the_model_when_to_use_the_new_tools():
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)
    setup_map(tencent_map()[0])

    post_chat(client)

    prompt = fake.calls[0][0].content
    assert "search_nearby" in prompt and "get_travel_matrix" in prompt and "get_intercity_route" in prompt


def test_while_refreshing_routes_only_get_route_is_allowed_not_the_new_tools():
    from app.agent import _offered_tools, AgentContext

    ctx = AgentContext(model=None, weather=None, maps=tencent_map()[0], notes=None, web_search=None)

    names = [t.name for t in _offered_tools(ctx, lookups_allowed=True, refreshing=True)]

    assert names == ["update_itinerary", "get_route"]
