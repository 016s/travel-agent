"""面板编辑留下的标记:period_label(自定义时段)、user_edited(用户改过)、stale(待更新)。

后端要做到三件事:收到、存住、让助手整体改写行程时不弄丢(见 ADR-0005)。
"""

import json

from fakes import DAY1, ScriptedChatModel, tool_reply

from app.itinerary import UPDATE_ITINERARY_TOOL, Itinerary
from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_conversations_api import chat, client  # noqa: F401  (client 是夹具)
from test_itinerary_api import ITINERARY, post_chat, tool_call_response


def trip(*items: dict, destination: str = "成都") -> dict:
    return {
        "destination": destination,
        "start_date": DAY1,
        "assumptions": [],
        "days": [{"day": 1, "date": DAY1, "items": list(items)}],
    }


def item(place: str, **extra) -> dict:
    return {"period": "morning", "place": place, "source": "model", **extra}


def items_of(event_data: dict) -> list[dict]:
    return event_data["days"][0]["items"]


def post_edit(client, current: dict, text: str = "再加一个景点"):
    return client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": text}], "itinerary": current}
    )


def submitted(client_events) -> dict:
    return next(data for name, data in client_events if name == "itinerary")


# ---------- 序列化 ----------


def test_items_without_marks_serialize_exactly_as_before():
    dumped = Itinerary.model_validate(trip(item("宽窄巷子"))).model_dump(mode="json")
    assert {"period_label", "user_edited", "stale"}.isdisjoint(dumped["days"][0]["items"][0])


def test_marks_are_kept_when_set():
    parsed = Itinerary.model_validate(
        trip(item("烧烤", period_label="夜宵", user_edited=True, stale=True))
    )
    dumped = parsed.days[0].items[0].model_dump(mode="json")
    assert (dumped["period_label"], dumped["user_edited"], dumped["stale"]) == ("夜宵", True, True)


def test_a_blank_custom_period_label_is_treated_as_unset():
    for blank in ("", "   "):
        parsed = Itinerary.model_validate(trip(item("x", period_label=blank)))
        assert parsed.days[0].items[0].period_label is None


def test_the_label_is_trimmed():
    parsed = Itinerary.model_validate(trip(item("x", period_label="  夜宵 ")))
    assert parsed.days[0].items[0].period_label == "夜宵"


# ---------- 存储 ----------


def test_marks_sent_by_the_panel_are_persisted_and_reopen_intact(client):
    conv = client.post("/api/conversations").json()
    current = trip(item("烧烤", period_label="夜宵", user_edited=True, stale=True))

    chat(client, conv["id"], ScriptedChatModel(["好"]), text="继续", itinerary=current)

    reopened = client.get(f"/api/conversations/{conv['id']}").json()["itinerary"]
    saved = items_of(reopened)[0]
    assert (saved["period_label"], saved["user_edited"], saved["stale"]) == ("夜宵", True, True)


# ---------- 助手看得到 ----------


def test_the_model_is_told_what_the_marks_mean_only_when_there_are_marks():
    fake = ScriptedChatModel(["好"])
    post_edit(make_client(fake), trip(item("烧烤", period_label="夜宵")))
    prompt = fake.calls[0][0].content
    assert "period_label" in prompt and "夜宵" in prompt  # 说明和数据本身都在

    plain = ScriptedChatModel(["好"])
    post_edit(make_client(plain), ITINERARY)
    assert "period_label" not in plain.calls[0][0].content  # 没有标记时提示词不变


def test_the_tool_schema_hides_server_managed_marks_but_shows_the_label():
    props = UPDATE_ITINERARY_TOOL.parameters["$defs"]["ItineraryItem"]["properties"]
    assert "period_label" in props
    assert "user_edited" not in props and "stale" not in props


# ---------- 助手整体改写行程时不弄丢 ----------


def run_rewrite(current: dict, rewritten: dict) -> dict:
    fake = ScriptedChatModel([tool_call_response(rewritten), "好了"])
    events = parse_sse(post_edit(make_client(fake), current).text)
    return submitted(events)


def test_a_rewrite_that_forgets_the_custom_label_keeps_it():
    current = trip(item("烧烤", period_label="夜宵"), item("宽窄巷子"))
    out = run_rewrite(current, trip(item("烧烤"), item("宽窄巷子", description="慢慢逛")))
    kept, other = items_of(out)
    assert kept["period_label"] == "夜宵"
    assert "period_label" not in other  # 没有自定义时段的条目不会凭空多出来
    assert other["description"] == "慢慢逛"  # 助手改的内容照常生效


def test_a_label_the_model_writes_itself_wins_over_the_old_one():
    out = run_rewrite(trip(item("烧烤", period_label="夜宵")), trip(item("烧烤", period_label="宵夜")))
    assert items_of(out)[0]["period_label"] == "宵夜"


def test_user_edited_and_stale_come_back_from_the_server_not_from_the_model():
    current = trip(item("烧烤", user_edited=True, stale=True), item("宽窄巷子"))
    # 模型漏写了烧烤的标记,还给自己新写的条目标上了"用户改过"
    rewritten = trip(item("烧烤"), item("宽窄巷子", user_edited=True, stale=True), item("锦里", user_edited=True))
    items = items_of(run_rewrite(current, rewritten))
    assert (items[0]["user_edited"], items[0]["stale"]) == (True, True)  # 带回来了
    assert "user_edited" not in items[1] and "stale" not in items[1]  # 模型自封的被丢掉
    assert "user_edited" not in items[2]  # 新条目没有


def test_same_place_twice_does_not_hand_one_mark_to_two_items():
    current = trip(item("咖啡馆", user_edited=True), item("咖啡馆"))
    items = items_of(run_rewrite(current, trip(item("咖啡馆"), item("咖啡馆"))))
    assert [i.get("user_edited") for i in items] == [True, None]


def test_marks_are_not_carried_into_a_different_destination():
    current = trip(item("烧烤", period_label="夜宵", user_edited=True, stale=True))
    out = run_rewrite(current, trip(item("烧烤"), destination="重庆"))
    mark_keys = {"period_label", "user_edited", "stale"}
    assert mark_keys.isdisjoint(items_of(out)[0])


def test_renaming_the_place_in_a_rewrite_drops_the_marks_because_it_is_no_longer_that_entry():
    out = run_rewrite(trip(item("烧烤", user_edited=True)), trip(item("火锅")))
    assert "user_edited" not in items_of(out)[0]


def test_a_brand_new_itinerary_has_no_marks():
    fake = ScriptedChatModel([tool_reply(("c1", "update_itinerary", trip(item("宽窄巷子", user_edited=True)))), "好"])
    events = parse_sse(post_chat(make_client(fake)).text)
    assert "user_edited" not in items_of(submitted(events))[0]


def test_json_round_trip_of_the_event_keeps_the_label():
    out = run_rewrite(trip(item("烧烤", period_label="夜宵")), trip(item("烧烤")))
    assert json.loads(json.dumps(out, ensure_ascii=False))["days"][0]["items"][0]["period_label"] == "夜宵"
