"""路程(travel leg):每个条目上一个「从我到当天下一个条目」的框,带明确的起点和终点。

规则(用户的要求):
- 每天的条目严格按上午→下午→晚上排序,「下一个条目」才有确切含义;
- 路程挂在起点条目上,写明 from_place → to_place;和现在的前后条目对不上就是「待更新」;
- 用户手填的路程(user_edited)被服务端锁住,模型改不了;
- 锁住的路程对不上了是严重问题:模型可以改,但要先问用户,并且每一轮都要继续问,直到解决;
- 没手填过的路程对不上了,模型可以直接重新查。
"""

import pytest
from pydantic import ValidationError

from app.itinerary import Itinerary, ItineraryDay, ItineraryItem, TravelLeg, leg_state
from app.sync import (
    TRAVEL_CONFLICT_NOTICE,
    describe_changes,
    format_conflicts,
    route_targets,
    travel_conflicts,
)
from app.tools import TurnFacts, submit_itinerary


def item(place: str, period: str = "morning", **extra) -> dict:
    return {"period": period, "place": place, "description": "", "source": "map", **extra}


def leg(frm: str, to: str, mode: str | None = "地铁", minutes: int | None = 25, **extra) -> dict:
    return {"from_place": frm, "to_place": to, "mode": mode, "minutes": minutes, **extra}


def trip(*days: list[dict]) -> dict:
    return {"destination": "成都", "days": [{"day": n + 1, "items": items} for n, items in enumerate(days)]}


def parse(data: dict) -> Itinerary:
    return Itinerary.model_validate(data)


def submit(args: dict, current: dict | None = None, route_minutes: tuple[int, ...] = ()) -> Itinerary:
    facts = TurnFacts(route_minutes=set(route_minutes))
    update, message = submit_itinerary(args, facts, parse(current) if current else None)
    assert update is not None, message
    return update.itinerary


def legs(it: Itinerary, day: int = 0) -> list[TravelLeg | None]:
    return [i.travel for i in it.days[day].items]


# ---------- 数据结构 ----------


def test_a_leg_names_where_it_starts_and_where_it_ends():
    it = parse(trip([item("A", travel=leg("A", "B")), item("B")]))

    first = it.days[0].items[0].travel
    assert (first.from_place, first.to_place, first.mode, first.minutes) == ("A", "B", "地铁", 25)


def test_the_model_must_say_from_where_to_where():
    with pytest.raises(ValidationError):
        parse(trip([item("A", travel={"mode": "地铁", "minutes": 25}), item("B")]))
    with pytest.raises(ValidationError):
        parse(trip([item("A", travel={"from_place": "A", "mode": "地铁"}), item("B")]))


def test_a_leg_without_mode_and_minutes_is_no_leg_and_blank_mode_is_empty():
    it = parse(trip([item("A", travel=leg("A", "B", mode="  ", minutes=None)), item("B")]))
    assert it.days[0].items[0].travel is None


def test_minutes_must_be_a_sane_number():
    for bad in (-1, 4321):
        with pytest.raises(ValidationError):
            parse(trip([item("A", travel=leg("A", "B", minutes=bad)), item("B")]))
    assert parse(trip([item("A", travel=leg("A", "B", minutes=0)), item("B")])).days[0].items[0].travel.minutes == 0


def test_the_schema_given_to_the_model_hides_the_server_side_lock():
    from app.itinerary import UPDATE_ITINERARY_TOOL

    defs = UPDATE_ITINERARY_TOOL.parameters["$defs"]
    assert set(defs["TravelLeg"]["properties"]) == {"from_place", "to_place", "mode", "minutes"}
    assert set(defs["TravelLeg"]["required"]) == {"from_place", "to_place"}
    item_props = defs["ItineraryItem"]["properties"]
    assert "travel" in item_props
    assert not {"transport", "travel_minutes", "stale"} & set(item_props)


def test_unset_marks_are_not_serialized():
    plain = parse(trip([item("A", travel=leg("A", "B")), item("B")])).model_dump(mode="json")
    assert plain["days"][0]["items"][0]["travel"] == {
        "from_place": "A",
        "to_place": "B",
        "mode": "地铁",
        "minutes": 25,
    }
    locked = parse(trip([item("A", travel=leg("A", "B", user_edited=True)), item("B")])).model_dump(mode="json")
    assert locked["days"][0]["items"][0]["travel"]["user_edited"] is True


# ---------- 旧数据迁移 ----------


def test_old_trips_are_migrated_the_travel_moves_from_the_arrival_item_to_the_origin_item():
    old = trip(
        [
            item("A"),
            item("B", transport="地铁", travel_minutes=25, stale=True),
            item("C", transport="步行", travel_minutes=10),
        ]
    )

    it = parse(old)

    a, b, c = it.days[0].items
    assert (a.travel.from_place, a.travel.to_place, a.travel.mode, a.travel.minutes) == ("A", "B", "地铁", 25)
    assert (b.travel.from_place, b.travel.to_place, b.travel.mode, b.travel.minutes) == ("B", "C", "步行", 10)
    assert c.travel is None
    dumped = it.model_dump(mode="json")["days"][0]["items"]
    assert not any({"transport", "travel_minutes", "stale"} & set(i) for i in dumped)


def test_migration_only_when_the_old_fields_are_there_and_never_overwrites_a_new_leg():
    mixed = trip([item("A", travel=leg("A", "B", mode="打车", minutes=5)), item("B", transport="地铁", travel_minutes=25)])
    assert parse(mixed).days[0].items[0].travel.mode == "打车"
    assert parse(trip([item("A"), item("B")])).days[0].items[0].travel is None


# ---------- 严格排序 ----------


def test_each_day_is_strictly_ordered_morning_afternoon_evening_keeping_the_order_inside_a_period():
    it = parse(
        trip(
            [
                item("E1", "evening"),
                item("M1", "morning"),
                item("P1", "afternoon"),
                item("M2", "morning"),
                item("P2", "afternoon"),
            ]
        )
    )

    assert [i.place for i in it.days[0].items] == ["M1", "M2", "P1", "P2", "E1"]


def test_an_old_custom_period_label_is_only_a_display_name_and_never_affects_the_order():
    it = parse(trip([item("E", "evening"), item("X", "morning", period_label="早起"), item("P", "afternoon")]))

    assert [i.place for i in it.days[0].items] == ["X", "P", "E"]
    assert it.days[0].items[0].period_label == "早起"


# ---------- 状态 ----------


def make(place: str, travel: dict | None = None) -> ItineraryItem:
    return ItineraryItem.model_validate(item(place, **({"travel": travel} if travel else {})))


def test_leg_state_none_ok_and_broken():
    a, b = make("A"), make("B")
    assert leg_state(a, b) == "none"
    assert leg_state(make("A", leg("A", "B")), b) == "ok"
    assert leg_state(make("A", leg(" A ", "B ")), b) == "ok"  # 空格不算
    assert leg_state(make("A", leg("A", "B")), make("C")) == "broken"  # 下一站变了
    assert leg_state(make("A", leg("X", "B")), b) == "broken"  # 起点(自己的地点)改了名
    assert leg_state(make("A", leg("A", "B")), None) == "broken"  # 已经是当天最后一站


# ---------- 提交行程时的规则 ----------

LOCKED = leg("A", "B", mode="地铁", minutes=25, user_edited=True)


def test_a_leg_the_user_filled_in_cannot_be_changed_by_the_model():
    current = trip([item("A", travel=LOCKED), item("B")])
    attempt = trip([item("A", travel=leg("A", "B", mode="打车", minutes=5)), item("B")])

    result = submit(attempt, current, route_minutes=(5,))

    only = result.days[0].items[0].travel
    assert (only.mode, only.minutes, only.user_edited) == ("地铁", 25, True)


def test_a_leg_the_user_filled_in_survives_even_when_the_model_forgets_it():
    current = trip([item("A", travel=LOCKED), item("B")])

    result = submit(trip([item("A"), item("B")]), current)

    assert result.days[0].items[0].travel.user_edited is True


def test_the_model_cannot_lock_a_leg_by_itself():
    result = submit(trip([item("A", travel=leg("A", "B", user_edited=True)), item("B")]), None, route_minutes=(25,))

    assert result.days[0].items[0].travel.user_edited is None


def test_the_model_cannot_manufacture_a_conflict_to_get_around_the_lock():
    # 面板上 A→B 对得上且被用户锁住。模型把 X 插进 A 和 B 之间,再给 A→X 写一段新的:不算数
    current = trip([item("A", travel=LOCKED), item("B")])
    sneaky = trip([item("A", travel=leg("A", "X", mode="步行", minutes=3)), item("X"), item("B")])

    result = submit(sneaky, current, route_minutes=(3,))

    kept = result.days[0].items[0].travel
    assert (kept.to_place, kept.mode, kept.user_edited) == ("B", "地铁", True)  # 还是用户那一段(现在对不上,会被标出来)


def test_when_the_locked_leg_is_already_broken_on_the_panel_the_model_may_replace_it():
    # 用户把 X 拖到了 A 和 B 之间:面板上 A 的路程 A→B 对不上了
    current = trip([item("A", travel=LOCKED), item("X"), item("B")])
    fixed = trip([item("A", travel=leg("A", "X", mode="步行", minutes=3)), item("X"), item("B")])

    result = submit(fixed, current, route_minutes=(3,))

    new = result.days[0].items[0].travel
    assert (new.to_place, new.mode, new.minutes, new.user_edited) == ("X", "步行", 3, None)


def test_a_broken_locked_leg_is_kept_when_the_model_says_nothing_so_the_users_data_is_never_lost():
    current = trip([item("A", travel=LOCKED), item("X"), item("B")])

    result = submit(trip([item("A"), item("X"), item("B")]), current)

    kept = result.days[0].items[0].travel
    assert (kept.to_place, kept.user_edited) == ("B", True)
    assert leg_state(result.days[0].items[0], result.days[0].items[1]) == "broken"


def test_a_leg_from_the_model_that_does_not_match_the_next_stop_is_dropped():
    result = submit(trip([item("A", travel=leg("A", "Z")), item("B")]), None, route_minutes=(25,))

    assert result.days[0].items[0].travel is None


def test_a_leg_on_the_last_stop_of_the_day_is_dropped():
    result = submit(trip([item("A"), item("B", travel=leg("B", "C"))]), None, route_minutes=(25,))

    assert result.days[0].items[1].travel is None


def test_a_valid_unlocked_leg_is_carried_over_when_the_model_forgets_to_copy_it():
    current = trip([item("A", travel=leg("A", "B")), item("B")])

    result = submit(trip([item("A"), item("B")]), current)

    assert result.days[0].items[0].travel.minutes == 25


def test_an_old_unlocked_leg_is_not_carried_over_when_it_no_longer_fits():
    current = trip([item("A", travel=leg("A", "B")), item("B")])

    result = submit(trip([item("A"), item("C"), item("B")]), current)

    assert result.days[0].items[0].travel is None


def test_map_legs_must_come_from_a_route_lookup():
    made_up = trip([item("A", travel=leg("A", "B", minutes=37)), item("B")])
    assert submit(made_up, None, route_minutes=()).days[0].items[0].travel is None
    assert submit(made_up, None, route_minutes=(37,)).days[0].items[0].travel.minutes == 37


def test_model_estimates_are_allowed_when_the_item_is_marked_as_model_knowledge():
    estimate = trip([item("A", source="model", no_map_data=True, travel=leg("A", "B", minutes=37)), item("B")])

    assert submit(estimate).days[0].items[0].travel.minutes == 37


def test_a_leg_that_was_already_on_the_panel_needs_no_new_lookup():
    current = trip([item("A", travel=leg("A", "B", minutes=37)), item("B")])
    again = trip([item("A", travel=leg("A", "B", minutes=37)), item("B")])

    assert submit(again, current).days[0].items[0].travel.minutes == 37


# ---------- 哪些路段要重新查、哪些是严重问题 ----------


def test_route_targets_are_unlocked_legs_that_no_longer_fit_and_missing_legs_next_to_user_edited_items():
    it = parse(
        trip(
            [
                item("A", travel=leg("A", "Z")),  # 对不上,没锁
                item("B", travel=leg("B", "C")),  # 对得上
                item("C", user_edited=True),  # 用户新加的,没有路程
                item("D", travel=leg("D", "Q", user_edited=True)),  # 对不上但锁住了:不自动查
                item("E"),
            ]
        )
    )

    targets = route_targets(it)

    assert [(t.day, t.origin.place, t.destination.place) for t in targets] == [
        (1, "A", "B"),
        (1, "C", "D"),
    ]


def test_travel_conflicts_are_only_the_locked_legs_that_no_longer_fit():
    it = parse(
        trip(
            [
                item("A", travel=leg("A", "Z")),  # 没锁:不算严重
                item("B", travel=leg("B", "C", user_edited=True)),  # 锁住且对得上
                item("C", travel=leg("C", "Q", mode="打车", minutes=12, user_edited=True)),  # 锁住且对不上
                item("D"),
            ]
        )
    )

    conflicts = travel_conflicts(it)

    assert len(conflicts) == 1
    text = format_conflicts(conflicts)
    assert "第 1 天" in text and "「C」" in text and "「Q」" in text and "「D」" in text and "打车" in text and "12" in text


def test_a_locked_leg_on_the_last_stop_is_a_conflict_too():
    it = parse(trip([item("A"), item("B", travel=leg("B", "C", user_edited=True))]))

    text = format_conflicts(travel_conflicts(it))

    assert "最后一站" in text


def test_the_notice_tells_the_model_to_ask_first_and_keep_asking_every_turn():
    for needle in ("严重", "先问", "每一轮", "不要直接改"):
        assert needle in TRAVEL_CONFLICT_NOTICE


# ---------- 同步时告诉模型用户改了路程 ----------


def test_describe_changes_mentions_a_leg_the_user_filled_changed_or_cleared():
    before = parse(trip([item("A"), item("B")]))
    filled = parse(trip([item("A", travel=leg("A", "B", mode="打车", minutes=15, user_edited=True)), item("B")]))
    changed = parse(trip([item("A", travel=leg("A", "B", mode="步行", minutes=40, user_edited=True)), item("B")]))

    added = describe_changes(before, filled)
    assert any("手填" in line and "「A」" in line and "「B」" in line and "打车" in line and "15" in line for line in added)
    edited = describe_changes(filled, changed)
    assert any("步行" in line and "40" in line for line in edited)
    cleared = describe_changes(changed, before)
    assert any("清除" in line and "「A」" in line for line in cleared)


# ---------- 系统提示:严重问题每一轮都要提 ----------


def test_the_system_prompt_carries_the_conflict_notice_every_turn_until_it_is_solved():
    from app.agent import _system_prompt

    broken = parse(trip([item("A", travel=leg("A", "Q", user_edited=True)), item("B")]))
    fine = parse(trip([item("A", travel=leg("A", "B", user_edited=True)), item("B")]))

    for sync in (False, True):  # 普通对话、点「同步」,都要带着
        prompt = _system_prompt(broken, sync=sync)
        assert "严重" in prompt and "「Q」" in prompt
    assert _system_prompt(broken, changes=None).count("严重") >= 1  # 没有任何新改动也要提
    assert "严重" not in _system_prompt(fine)
    assert "严重" not in _system_prompt(None)


def test_the_system_prompt_explains_the_leg_structure_and_the_lock_when_there_are_legs():
    from app.agent import SYSTEM_PROMPT, _system_prompt

    for needle in ("from_place", "to_place", "下一个条目"):
        assert needle in SYSTEM_PROMPT
    with_lock = parse(trip([item("A", travel=leg("A", "B", user_edited=True)), item("B")]))
    assert "手填" in _system_prompt(with_lock)
    assert "手填" not in _system_prompt(parse(trip([item("A"), item("B")])))


def test_a_valid_day_model_object_can_be_built_directly():
    day = ItineraryDay(day=1, items=[make("B"), make("A")])
    assert [i.place for i in day.items] == ["B", "A"]  # 同一时段保持原先后


# ---------- 打开旧行程:库里存的旧格式在读出来时迁移 ----------


def test_opening_a_conversation_saved_in_the_old_format_returns_the_new_structure(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app, get_store
    from app.store import ConversationStore

    store = ConversationStore(tmp_path / "travel.db")
    app.dependency_overrides[get_store] = lambda: store
    try:
        conv = store.create()
        old = trip([item("夜市", "evening"), item("A"), item("B", transport="地铁", travel_minutes=25, stale=True)])
        store.save_itinerary(conv.id, old)

        opened = TestClient(app).get(f"/api/conversations/{conv.id}").json()["itinerary"]
    finally:
        app.dependency_overrides.clear()

    items = opened["days"][0]["items"]
    assert [i["place"] for i in items] == ["A", "B", "夜市"]  # 严格排序
    assert items[0]["travel"] == {"from_place": "A", "to_place": "B", "mode": "地铁", "minutes": 25}
    assert not any({"transport", "travel_minutes", "stale"} & set(i) for i in items)


def test_a_stored_itinerary_that_cannot_be_read_is_returned_as_it_is(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app, get_store
    from app.store import ConversationStore

    store = ConversationStore(tmp_path / "travel.db")
    app.dependency_overrides[get_store] = lambda: store
    try:
        conv = store.create()
        store.save_itinerary(conv.id, {"destination": 5})
        opened = TestClient(app).get(f"/api/conversations/{conv.id}")
    finally:
        app.dependency_overrides.clear()

    assert opened.status_code == 200
    assert opened.json()["itinerary"] == {"destination": 5}


# ---------- 真实模型发现的洞:替换用户手填路程的那一段如果没有查询依据,不能把用户的数据也丢了 ----------


def test_an_unverified_replacement_of_a_broken_locked_leg_never_costs_the_user_their_data():
    # 用户把 X 拖到了 A 和 B 之间,他手填的 A→B 对不上了。模型顺手写了个 A→X 的估算,但没有查路线
    current = trip([item("A", travel=LOCKED), item("X"), item("B")])
    guess = trip([item("A", travel=leg("A", "X", mode="步行", minutes=3)), item("X"), item("B")])

    result = submit(guess, current, route_minutes=())  # 没有查询依据:估的 3 分钟会被清掉

    kept = result.days[0].items[0].travel
    assert kept is not None, "估算被清掉的同时,用户手填的路程也丢了"
    assert (kept.to_place, kept.mode, kept.minutes, kept.user_edited) == ("B", "地铁", 25, True)


def test_a_replacement_that_does_not_fit_its_own_layout_does_not_replace_the_users_leg_either():
    current = trip([item("A", travel=LOCKED), item("X"), item("B")])
    wrong = trip([item("A", travel=leg("A", "Z", mode="步行", minutes=3)), item("X"), item("B")])

    result = submit(wrong, current, route_minutes=(3,))

    assert result.days[0].items[0].travel.to_place == "B"


def test_the_model_cannot_skip_verification_by_claiming_its_own_leg_is_user_filled():
    sneaky = trip([item("A", travel=leg("A", "B", minutes=37, user_edited=True)), item("B")])

    result = submit(sneaky, None, route_minutes=())  # 没有 get_route 查询依据

    assert result.days[0].items[0].travel is None
