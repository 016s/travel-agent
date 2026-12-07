"""点「同步」时,模型发现改动影响了路程,走刷新节点重新查询受影响的路段(ADR-0005)。

用户在面板里改的是地点、描述、顺序,条目上的交通方式和耗时用户改不了,会变得不准,
所以条目被标「待更新」。同步时模型可以请求刷新:系统让它用 get_route 重新查询并提交行程。
"""

from fakes import ScriptedChatModel, tool_reply
from app.main import app, get_chat_model, get_map_provider, get_store

from test_chat_api import parse_sse, teardown_function  # noqa: F401
from test_conversations_api import client  # noqa: F401  (client 是夹具)
from test_itinerary_api import tool_call_response
from test_map_api import call, setup_map
from tencent_fakes import tencent_map

MESSAGES = [{"role": "user", "content": "想去成都"}, {"role": "assistant", "content": "好的,草稿在右边"}]
REFRESH = tool_reply(("r1", "refresh_routes", {}), content="明白了,你把武侯祠换成了人民公园,我重新查一下路程。")


def item(place: str, period: str, minutes: int | None = None, **marks) -> dict:
    return {
        "period": period,
        "place": place,
        "description": "",
        "transport": "地铁" if minutes is not None else None,
        "travel_minutes": minutes,
        "source": "map",
        **marks,
    }


def trip(*items: dict) -> dict:
    return {"destination": "成都", "assumptions": [], "days": [{"day": 1, "items": list(items)}]}


# 助手知道的:宽窄巷子 -> 武侯祠 -> 锦里
KNOWN = trip(item("宽窄巷子", "morning"), item("武侯祠", "afternoon", 25), item("锦里", "evening", 10))
# 用户把武侯祠改成了人民公园(用户改过、路程待更新),锦里的前一站变了(待更新)
EDITED = trip(
    item("宽窄巷子", "morning"),
    item("人民公园", "afternoon", 25, user_edited=True, stale=True),
    item("锦里", "evening", 10, stale=True),
)


def conversation(client) -> str:
    cid = client.post("/api/conversations").json()["id"]
    store = app.dependency_overrides[get_store]()
    store.save(cid, MESSAGES, KNOWN)
    store.mark_informed(cid, KNOWN)
    return cid


def sync(client, cid: str, fake: ScriptedChatModel, panel: dict = EDITED):
    app.dependency_overrides[get_chat_model] = lambda: fake
    body = {"conversation_id": cid, "messages": MESSAGES, "itinerary": panel, "sync": True}
    return parse_sse(client.post("/api/chat", json=body).text)


def route_to(destination: str, call_id: str):
    return call("get_route", {"city": "成都", "origin": "宽窄巷子", "destination": destination}, call_id)


def refreshed(minutes_to_park: int, minutes_to_jinli: int) -> dict:
    return trip(
        item("宽窄巷子", "morning"),
        item("人民公园", "afternoon", minutes_to_park, user_edited=True),
        item("锦里", "evening", minutes_to_jinli),
    )


def submitted(events) -> list[dict]:
    return [d for n, d in events if n == "itinerary"][-1]["days"][0]["items"]


def test_a_refresh_request_re_queries_the_routes_and_clears_the_stale_marks(client):
    provider, seen = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fake = ScriptedChatModel(
        [
            REFRESH,
            tool_reply(("g1", "get_route", {"city": "成都", "origin": "宽窄巷子", "destination": "人民公园"}),
                       ("g2", "get_route", {"city": "成都", "origin": "人民公园", "destination": "锦里"})),
            tool_call_response(refreshed(21, 21), "u1"),
            "路程已经更新,人民公园和锦里都是公交约 21 分钟。",
        ]
    )

    events = sync(client, cid, fake)

    assert [n for n, _ in events if n == "error"] == []
    after = submitted(events)
    assert [(i["place"], i["travel_minutes"]) for i in after] == [("宽窄巷子", None), ("人民公园", 21), ("锦里", 21)]
    assert all("stale" not in i for i in after)  # 重新查过,不再待更新
    assert after[1]["user_edited"] is True  # 用户改过的标记还在
    assert len([r for r in seen if r.url.path == "/ws/direction/v1/transit/"]) == 2
    # 先回话再查询:助手说明理解的那一句也在,和后面的总结隔开
    texts = [d["text"] for n, d in events if n == "delta"]
    assert texts[0].startswith("明白了") and texts[-1].startswith("路程已经更新")
    assert "\n\n" in texts  # 两段话之间隔开,不连成一句
    assert events[-1] == ("done", {})
    store = app.dependency_overrides[get_store]()
    assert store.agent_itinerary(cid)["days"][0]["items"][1]["travel_minutes"] == 21  # 助手现在知道的是更新后的


def test_the_refresh_node_is_told_which_stops_changed_and_to_keep_user_edits(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fake = ScriptedChatModel([REFRESH, "不查了"])

    sync(client, cid, fake)

    instruction = fake.calls[1][-1].content
    # 受影响的路段:前一站 → 这个条目
    assert "「宽窄巷子」→「人民公园」" in instruction and "「人民公园」→「锦里」" in instruction
    assert "→「宽窄巷子」" not in instruction  # 第一站没有前一站,没有路段可查
    assert "地点和描述" in instruction  # 用户改过的内容不动
    assert {"get_route", "update_itinerary"} <= set(fake.tools_offered[1])


def test_without_a_refresh_request_the_sync_stays_a_single_model_call_and_never_hits_the_map(client):
    provider, seen = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fake = ScriptedChatModel(["收到:武侯祠换成了人民公园。路程我先不动。"])

    events = sync(client, cid, fake)

    assert len(fake.calls) == 1 and seen == []
    assert [n for n, _ in events] == ["delta", "synced", "done"]


def test_a_refresh_that_is_not_backed_by_a_lookup_does_not_clear_the_stale_marks(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    # 模型说要刷新,却没有查询,直接把旧数字原样交回来
    fake = ScriptedChatModel([REFRESH, tool_call_response(EDITED, "u1"), "好了"])

    events = sync(client, cid, fake)

    after = submitted(events)
    assert after[1].get("stale") is True and after[2].get("stale") is True


def test_the_refresh_tool_is_offered_only_when_there_is_something_to_refresh(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)

    nothing_stale = trip(item("宽窄巷子", "morning"), item("人民公园", "afternoon", 25, user_edited=True))
    fake = ScriptedChatModel(["收到"])
    sync(client, cid, fake, panel=nothing_stale)
    assert "refresh_routes" not in fake.tools_offered[0]

    fake = ScriptedChatModel(["收到"])
    sync(client, cid, fake)
    assert "refresh_routes" in fake.tools_offered[0]


def test_sending_a_message_with_unsynced_edits_also_reminds_the_model_to_refresh_stale_routes(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fake = ScriptedChatModel(["好"])
    app.dependency_overrides[get_chat_model] = lambda: fake
    body = {"conversation_id": cid, "messages": [*MESSAGES, {"role": "user", "content": "谢谢"}], "itinerary": EDITED}

    client.post("/api/chat", json=body)

    # 路段行(前一站 → 条目)只出现在刷新提醒里,系统提示的其他地方没有「→」
    assert "「宽窄巷子」→「人民公园」" in fake.calls[0][0].content

    # 没配地图 Key:没有 get_route 可用,就不提醒
    app.dependency_overrides[get_map_provider] = lambda: None
    fake = ScriptedChatModel(["好"])
    app.dependency_overrides[get_chat_model] = lambda: fake
    client.post("/api/chat", json=body)
    assert "→「" not in fake.calls[0][0].content


def test_the_refresh_tool_is_not_offered_when_maps_are_not_configured(client):
    cid = conversation(client)
    app.dependency_overrides[get_map_provider] = lambda: None
    fake = ScriptedChatModel(["收到"])

    sync(client, cid, fake)

    assert "refresh_routes" not in fake.tools_offered[0]


# ---------- 刷新只更新路程,不许借机改行程 ----------


def test_while_refreshing_only_the_route_tools_are_offered(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fake = ScriptedChatModel([REFRESH, "不查了"])

    sync(client, cid, fake)

    offered = set(fake.tools_offered[1])
    assert {"get_route", "update_itinerary"} <= offered
    assert not offered & {"search_places", "get_weather"}  # 不让它借机搜景点、重排行程


def test_a_refresh_that_adds_or_reorders_items_is_rejected_and_the_model_must_resubmit(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    with_extra = trip(*EDITED["days"][0]["items"], item("东郊记忆", "evening", 30))
    fake = ScriptedChatModel(
        [
            REFRESH,
            route_to("人民公园", "g1"),
            tool_call_response(with_extra, "u1"),  # 越界:多了一个条目
            tool_call_response(refreshed(21, 21), "u2"),  # 按原来的条目重新提交
            "好了",
        ]
    )

    events = sync(client, cid, fake)

    updates = [d for n, d in events if n == "itinerary"]
    assert len(updates) == 1  # 越界的那一次没有变成行程更新
    assert [i["place"] for i in updates[0]["days"][0]["items"]] == ["宽窄巷子", "人民公园", "锦里"]
    rejection = [m.content for m in fake.calls[3] if getattr(m, "name", None) == "update_itinerary"]
    assert rejection and "只更新路程" in rejection[-1]


def test_a_refresh_cannot_rewrite_what_the_user_wrote(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    panel = trip(
        item("宽窄巷子", "morning"),
        {**item("人民公园", "afternoon", 25, user_edited=True, stale=True), "description": "喝盖碗茶"},
        item("锦里", "evening", 10, stale=True),
    )
    rewritten = refreshed(21, 21)
    rewritten["days"][0]["items"][1]["description"] = "模型改写的描述"
    fake = ScriptedChatModel([REFRESH, route_to("人民公园", "g1"), tool_call_response(rewritten, "u1"), "好了"])

    events = sync(client, cid, fake, panel=panel)

    assert submitted(events)[1]["description"] == "喝盖碗茶"  # 用户写的描述一个字没变


# ---------- 刷新路程期间不碰联网搜索 ----------


def test_during_a_route_refresh_the_prompt_does_not_mention_web_search_and_a_stray_call_is_not_executed(client):
    from test_web_search_api import hit, search_service, use

    provider, _ = tencent_map()
    setup_map(provider)
    search, searched = search_service([("人民公园", [hit("https://www.example.com/p")])])
    use(search)
    cid = conversation(client)
    stray = tool_reply(("w1", "web_search", {"query": "人民公园 开放时间"}))
    fake = ScriptedChatModel([REFRESH, stray, tool_call_response(refreshed(21, 21), "u1"), "好了"])

    sync(client, cid, fake)

    refresh_prompt = fake.calls[1][0].content  # 刷新那一轮的系统提示
    assert "web_search" not in refresh_prompt and "联网搜索当前不可用" not in refresh_prompt
    assert "web_search" not in fake.tools_offered[1] and "fetch_page" not in fake.tools_offered[1]
    assert searched == []  # 模型硬调了也没有真的去搜
    stray_result = [m.content for m in fake.calls[2] if getattr(m, "name", None) == "web_search"]
    assert stray_result and "只更新路程" in stray_result[-1]


def test_facts_survive_a_route_refresh_even_if_the_model_drops_them(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    sourced = {"kind": "opening_hours", "text": "9:00-17:00", "url": "https://wlt.sc.gov.cn/n",
               "site_name": "文旅厅", "page_date": "2026-03-31", "checked_on": "2026-11-01", "official": True}
    panel = trip(
        item("宽窄巷子", "morning"),
        {**item("人民公园", "afternoon", 25, user_edited=True, stale=True), "facts": [sourced]},
        item("锦里", "evening", 10, stale=True),
    )
    # 模型刷新路程后重新提交,漏掉了人民公园的 facts
    fake = ScriptedChatModel([REFRESH, route_to("人民公园", "g1"), tool_call_response(refreshed(21, 21), "u1"), "好了"])

    events = sync(client, cid, fake, panel=panel)

    [f] = submitted_facts_of(events, 1)
    assert f["url"] == sourced["url"] and f["checked_on"] == "2026-11-01" and f["official"] is True


def submitted_facts_of(events, index: int) -> list[dict]:
    return submitted(events)[index].get("facts", [])


def test_a_route_refresh_restores_facts_the_model_rewrote_not_just_dropped(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    sourced = {"kind": "opening_hours", "text": "9:00-17:00", "url": "https://wlt.sc.gov.cn/n",
               "site_name": "文旅厅", "page_date": "2026-03-31", "checked_on": "2026-11-01", "official": True}
    panel = trip(
        item("宽窄巷子", "morning"),
        {**item("人民公园", "afternoon", 25, user_edited=True, stale=True), "facts": [sourced]},
        item("锦里", "evening", 10, stale=True),
    )
    rewritten = refreshed(21, 21)
    # 模型顺手改写了一条现实信息:换了内容、编了一个新链接
    rewritten["days"][0]["items"][1]["facts"] = [
        {"kind": "opening_hours", "text": "全天开放", "url": "https://made-up.example.com/z"}
    ]
    fake = ScriptedChatModel([REFRESH, route_to("人民公园", "g1"), tool_call_response(rewritten, "u1"), "好了"])

    events = sync(client, cid, fake, panel=panel)

    [f] = submitted_facts_of(events, 1)
    assert f["text"] == "9:00-17:00" and f["url"] == sourced["url"]  # 刷新只更新路程,现实信息一个字不动
