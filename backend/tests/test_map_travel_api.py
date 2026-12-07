"""source=map 的条目,路程(交通方式 + 耗时)必须来自地图查询,不能是模型估的。"""

from fakes import ScriptedChatModel
from app.main import app

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response
from test_map_api import call, setup_map
from tencent_fakes import tencent_map

ROUTE = call("get_route", {"city": "成都", "origin": "宽窄巷子", "destination": "武侯祠", "mode": "transit"})


def item(place: str, source: str, minutes: int | None, transport: str | None = "地铁") -> dict:
    return {
        "period": "morning",
        "place": place,
        "description": "",
        "transport": transport if minutes is not None else None,
        "travel_minutes": minutes,
        "source": source,
        "no_map_data": source == "model",
    }


def itinerary_with(items: list[dict]) -> dict:
    return {**ITINERARY, "days": [{**ITINERARY["days"][0], "items": items}]}


def submitted_items(events) -> list[dict]:
    return [d for n, d in events if n == "itinerary"][0]["days"][0]["items"]


def run(responses: list, current: dict | None = None):
    provider, _ = tencent_map()
    fake = ScriptedChatModel(responses)
    client = make_client(fake)
    setup_map(provider)
    body = {"messages": [{"role": "user", "content": "排行程"}]}
    if current:
        body["itinerary"] = current
    return parse_sse(client.post("/api/chat", json=body).text)


def test_travel_time_from_a_route_lookup_is_kept():
    submitted = itinerary_with([item("宽窄巷子", "map", None), item("武侯祠", "map", 21)])

    events = run([ROUTE, tool_call_response(submitted, "u1"), "好"])

    kept = submitted_items(events)[1]
    assert (kept["transport"], kept["travel_minutes"]) == ("地铁", 21)


def test_travel_time_the_model_estimated_is_cleared_even_though_the_place_is_map_data():
    submitted = itinerary_with(
        [item("宽窄巷子", "map", None), item("武侯祠", "map", 21), item("锦里", "map", 5, "步行")]
    )

    events = run([ROUTE, tool_call_response(submitted, "u1"), "好"])

    items = submitted_items(events)
    assert (items[1]["transport"], items[1]["travel_minutes"]) == ("地铁", 21)
    assert (items[2]["transport"], items[2]["travel_minutes"]) == (None, None)
    assert items[2]["place"] == "锦里" and items[2]["source"] == "map"  # 地点本身不受影响


def test_without_any_route_lookup_every_map_item_loses_its_travel_time():
    submitted = itinerary_with([item("宽窄巷子", "map", None), item("武侯祠", "map", 25)])

    events = run([tool_call_response(submitted), "好"])

    assert submitted_items(events)[1]["travel_minutes"] is None


def test_estimates_on_model_sourced_items_are_kept_because_they_are_flagged_as_such():
    submitted = itinerary_with([item("浅草寺", "model", None), item("晴空塔", "model", 20)])

    events = run([tool_call_response(submitted), "好"])

    kept = submitted_items(events)[1]
    assert (kept["transport"], kept["travel_minutes"]) == ("地铁", 20)


def test_travel_time_already_on_the_panel_survives_an_edit_without_a_new_lookup():
    current = itinerary_with([item("宽窄巷子", "map", None), item("武侯祠", "map", 21)])
    revised = itinerary_with([item("宽窄巷子", "map", None), item("武侯祠", "map", 21)])
    revised["budget_level"] = "经济"

    events = run([tool_call_response(revised), "改好了"], current)

    assert submitted_items(events)[1]["travel_minutes"] == 21


def test_the_panel_value_is_not_trusted_for_a_different_place():
    current = itinerary_with([item("宽窄巷子", "map", None), item("武侯祠", "map", 21)])
    revised = itinerary_with([item("宽窄巷子", "map", None), item("锦里", "map", 21)])

    events = run([tool_call_response(revised), "改好了"], current)

    assert submitted_items(events)[1]["travel_minutes"] is None


def run_without_maps(responses: list):
    from app.main import get_map_provider

    fake = ScriptedChatModel(responses)
    client = make_client(fake)
    app.dependency_overrides[get_map_provider] = lambda: None  # 没有配置地图 Key
    return parse_sse(post_chat(client).text), fake


def test_without_a_map_provider_every_item_is_flagged_as_having_no_live_map_data():
    claimed = itinerary_with([item("宽窄巷子", "map", None), item("武侯祠", "map", 21)])
    claimed["days"][0]["items"][1]["no_map_data"] = False

    events, _ = run_without_maps([tool_call_response(claimed), "好"])

    for it in submitted_items(events):
        assert it["source"] == "model"  # 没有地图工具,不可能是地图数据
        assert it["no_map_data"] is True


def test_without_a_map_provider_the_model_is_told_map_data_is_unavailable():
    _, fake = run_without_maps(["好"])

    prompt = fake.calls[0][0].content
    assert "地图工具当前不可用" in prompt and "no_map_data" in prompt


def test_with_a_map_provider_the_prompt_does_not_claim_maps_are_unavailable():
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    post_chat(client)

    assert "地图工具当前不可用" not in fake.calls[0][0].content


def test_with_a_map_provider_flags_are_left_to_the_tool_results():
    submitted = itinerary_with([item("宽窄巷子", "map", None)])

    events = run([tool_call_response(submitted), "好"])

    assert submitted_items(events)[0]["source"] == "map"
    assert submitted_items(events)[0]["no_map_data"] is False
