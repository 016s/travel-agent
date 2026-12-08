"""点「同步」时,模型发现改动影响了路程,走刷新节点重新查询受影响的路段(ADR-0005)。

用户在面板里改了地点、描述、顺序,路程(从某个条目到当天下一个条目)就可能和现在的前后条目对不上,
成了「待更新」。同步时模型可以请求刷新:系统让它用 get_route 重新查询对不上的路段并提交行程。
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


def item(place: str, period: str, leg: tuple[str, str, int] | None = None, **marks) -> dict:
    """leg = (起点, 终点, 分钟):这个条目上的路程。起点、终点写明白,方便造出「对不上」的情形。"""
    data = {"period": period, "place": place, "description": "", "source": "map", **marks}
    if leg:
        data["travel"] = {"from_place": leg[0], "to_place": leg[1], "mode": "地铁", "minutes": leg[2]}
    return data


def trip(*items: dict) -> dict:
    return {"destination": "成都", "assumptions": [], "days": [{"day": 1, "items": list(items)}]}


def minutes_of(items: list[dict]) -> list[int | None]:
    return [(i.get("travel") or {}).get("minutes") for i in items]


# 助手知道的:宽窄巷子 -> 武侯祠 -> 锦里,两段路程都对得上
KNOWN = trip(
    item("宽窄巷子", "morning", ("宽窄巷子", "武侯祠", 25)),
    item("武侯祠", "afternoon", ("武侯祠", "锦里", 10)),
    item("锦里", "evening"),
)
# 用户把武侯祠改成了人民公园:宽窄巷子的路程终点、人民公园的路程起点都对不上了(待更新)
EDITED = trip(
    item("宽窄巷子", "morning", ("宽窄巷子", "武侯祠", 25)),
    item("人民公园", "afternoon", ("武侯祠", "锦里", 10), user_edited=True),
    item("锦里", "evening"),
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
        item("宽窄巷子", "morning", ("宽窄巷子", "人民公园", minutes_to_park)),
        item("人民公园", "afternoon", ("人民公园", "锦里", minutes_to_jinli), user_edited=True),
        item("锦里", "evening"),
    )


def submitted(events) -> list[dict]:
    return [d for n, d in events if n == "itinerary"][-1]["days"][0]["items"]


def test_a_refresh_request_re_queries_the_routes_that_no_longer_fit(client):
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
    # 路程挂在起点条目上:宽窄巷子 → 人民公园 21 分钟,人民公园 → 锦里 21 分钟;锦里是最后一站,没有路程
    assert [(i["place"], (i.get("travel") or {}).get("minutes")) for i in after] == [
        ("宽窄巷子", 21),
        ("人民公园", 21),
        ("锦里", None),
    ]
    assert [(i["travel"]["from_place"], i["travel"]["to_place"]) for i in after[:2]] == [
        ("宽窄巷子", "人民公园"),
        ("人民公园", "锦里"),
    ]  # 重新查过,起点终点都对得上了
    assert after[1]["user_edited"] is True  # 用户改过的标记还在
    assert len([r for r in seen if r.url.path == "/ws/direction/v1/transit/"]) == 2
    # 先回话再查询:助手说明理解的那一句也在,和后面的总结隔开
    texts = [d["text"] for n, d in events if n == "delta"]
    assert texts[0].startswith("明白了") and texts[-1].startswith("路程已经更新")
    assert "\n\n" in texts  # 两段话之间隔开,不连成一句
    assert events[-1] == ("done", {})
    store = app.dependency_overrides[get_store]()
    assert store.agent_itinerary(cid)["days"][0]["items"][0]["travel"]["minutes"] == 21  # 助手现在知道的是更新后的


def test_the_refresh_node_is_told_which_stops_changed_and_to_keep_user_edits(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fake = ScriptedChatModel([REFRESH, "不查了"])

    sync(client, cid, fake)

    instruction = fake.calls[1][-1].content
    # 受影响的路段:起点 → 终点(路程写在起点条目上)
    assert "「宽窄巷子」→「人民公园」" in instruction and "「人民公园」→「锦里」" in instruction
    assert "→「宽窄巷子」" not in instruction and "「锦里」→" not in instruction  # 第一站没有前一站,最后一站没有下一站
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


def test_a_refresh_that_is_not_backed_by_a_lookup_does_not_keep_the_outdated_legs(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    # 模型说要刷新,却没有查询,直接把旧数字原样交回来
    fake = ScriptedChatModel([REFRESH, tool_call_response(EDITED, "u1"), "好了"])

    events = sync(client, cid, fake)

    # 旧的两段路程说的是「宽窄巷子→武侯祠」「武侯祠→锦里」,和现在的前后条目对不上:不能当成新的留着
    assert minutes_of(submitted(events)) == [None, None, None]


def test_the_refresh_tool_is_offered_only_when_there_is_something_to_refresh(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)

    nothing_stale = trip(
        item("宽窄巷子", "morning", ("宽窄巷子", "人民公园", 25)), item("人民公园", "afternoon", user_edited=True)
    )
    fake = ScriptedChatModel(["收到"])
    sync(client, cid, fake, panel=nothing_stale)
    assert "refresh_routes" not in fake.tools_offered[0]

    fake = ScriptedChatModel(["收到"])
    sync(client, cid, fake)
    assert "refresh_routes" in fake.tools_offered[0]


def test_sending_a_message_with_unsynced_edits_also_reminds_the_model_to_refresh_routes_that_no_longer_fit(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fake = ScriptedChatModel(["好"])
    app.dependency_overrides[get_chat_model] = lambda: fake
    body = {"conversation_id": cid, "messages": [*MESSAGES, {"role": "user", "content": "谢谢"}], "itinerary": EDITED}

    client.post("/api/chat", json=body)

    # 路段行(起点 → 终点)只出现在刷新提醒里,系统提示的其他地方没有「→」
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
    with_extra = trip(*EDITED["days"][0]["items"], item("东郊记忆", "evening"))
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
        item("宽窄巷子", "morning", ("宽窄巷子", "武侯祠", 25)),
        {**item("人民公园", "afternoon", ("武侯祠", "锦里", 10), user_edited=True), "description": "喝盖碗茶"},
        item("锦里", "evening"),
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
        item("宽窄巷子", "morning", ("宽窄巷子", "武侯祠", 25)),
        {**item("人民公园", "afternoon", ("武侯祠", "锦里", 10), user_edited=True), "facts": [sourced]},
        item("锦里", "evening"),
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
        item("宽窄巷子", "morning", ("宽窄巷子", "武侯祠", 25)),
        {**item("人民公园", "afternoon", ("武侯祠", "锦里", 10), user_edited=True), "facts": [sourced]},
        item("锦里", "evening"),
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


# ---------- 用户手填的路程:同步告知、模型改不了、对不上时每一轮都提醒 ----------

LOCKED_LEG = ("宽窄巷子", "武侯祠", 40)


def with_locked_leg(*rest: dict, locked_to: str = "武侯祠") -> dict:
    first = item("宽窄巷子", "morning", ("宽窄巷子", locked_to, 40))
    first["travel"]["user_edited"] = True
    first["travel"]["mode"] = "打车"
    return trip(first, *rest)


def test_a_leg_the_user_filled_in_is_described_in_the_sync_notice(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    panel = with_locked_leg(item("武侯祠", "afternoon", ("武侯祠", "锦里", 10)), item("锦里", "evening"))
    fake = ScriptedChatModel(["收到:你自己填了宽窄巷子到武侯祠的路程。"])

    sync(client, cid, fake, panel=panel)

    notice = fake.calls[0][-1].content
    assert "手填" in notice and "「宽窄巷子」" in notice and "「武侯祠」" in notice and "打车" in notice and "40" in notice


def test_the_model_cannot_change_a_leg_the_user_filled_in_through_the_chat_api(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    panel = with_locked_leg(item("武侯祠", "afternoon", ("武侯祠", "锦里", 10)), item("锦里", "evening"))
    # 模型想把它改成步行 5 分钟(并且真的查了路程,有查询依据)
    attempt = trip(
        item("宽窄巷子", "morning", ("宽窄巷子", "武侯祠", 21)),
        item("武侯祠", "afternoon", ("武侯祠", "锦里", 10)),
        item("锦里", "evening"),
    )
    fake = ScriptedChatModel([route_to("武侯祠", "g1"), tool_call_response(attempt, "u1"), "改好了"])
    app.dependency_overrides[get_chat_model] = lambda: fake
    body = {"conversation_id": cid, "messages": [*MESSAGES, {"role": "user", "content": "重新排一下"}], "itinerary": panel}

    events = parse_sse(client.post("/api/chat", json=body).text)

    leg = submitted(events)[0]["travel"]
    assert (leg["mode"], leg["minutes"], leg["user_edited"]) == ("打车", 40, True)


def test_a_locked_leg_that_no_longer_fits_is_raised_again_on_every_turn_until_it_is_solved(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    # 用户把人民公园拖到了宽窄巷子和武侯祠之间:他手填的「宽窄巷子 → 武侯祠」对不上了
    panel = with_locked_leg(
        item("人民公园", "morning"), item("武侯祠", "afternoon", ("武侯祠", "锦里", 10)), item("锦里", "evening")
    )
    texts = []

    def use_model(model):
        app.dependency_overrides[get_chat_model] = lambda: model

    for turn in range(3):  # 用户一直没理这个问题,连续聊了三轮别的
        fake = ScriptedChatModel(["好的"])
        use_model(fake)
        body = {
            "conversation_id": cid,
            "messages": [*MESSAGES, {"role": "user", "content": f"第 {turn} 个别的问题"}],
            "itinerary": panel,
        }
        client.post("/api/chat", json=body)
        texts.append(fake.calls[0][0].content)

    for system in texts:
        assert "严重问题" in system and "「宽窄巷子」→「武侯祠」" in system and "「人民公园」" in system
        assert "先问用户" in system


def test_once_the_user_fixes_the_leg_the_notice_goes_away(client):
    provider, _ = tencent_map()
    setup_map(provider)
    cid = conversation(client)
    fixed = with_locked_leg(item("武侯祠", "afternoon"), locked_to="武侯祠")
    fake = ScriptedChatModel(["好的"])
    app.dependency_overrides[get_chat_model] = lambda: fake

    client.post("/api/chat", json={"conversation_id": cid, "messages": [*MESSAGES, {"role": "user", "content": "继续"}], "itinerary": fixed})

    assert "严重问题" not in fake.calls[0][0].content
