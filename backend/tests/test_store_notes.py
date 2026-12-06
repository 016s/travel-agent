"""偏好笔记的存储规则(ADR-0005):按会话隔离、明说与推测、冲突、淘汰、用户删除后不补回。"""

import pytest

from app.store import MAX_DISMISSED_SHOWN, MAX_INFERRED_NOTES, ConversationStore


def new_store(tmp_path) -> ConversationStore:
    return ConversationStore(tmp_path / "travel.db")


def test_a_stated_note_is_saved_and_survives_restart(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()

    result = store.add_note(conv.id, text="不吃辣", topic="口味", source="stated")

    assert result.reason is None
    notes = ConversationStore(tmp_path / "travel.db").list_notes(conv.id)
    assert [(n.text, n.topic, n.source) for n in notes] == [("不吃辣", "口味", "stated")]


def test_notes_belong_to_their_conversation_and_go_with_it(tmp_path):
    store = new_store(tmp_path)
    mine, other = store.create(), store.create()
    store.add_note(mine.id, text="不吃辣", topic="口味", source="stated")
    store.add_note(other.id, text="带着老人", topic="同行人", source="stated")

    assert [n.text for n in store.list_notes(mine.id)] == ["不吃辣"]
    assert [n.text for n in store.list_notes(other.id)] == ["带着老人"]

    store.delete(mine.id)
    assert store.list_notes(mine.id) == []
    assert [n.text for n in store.list_notes(other.id)] == ["带着老人"]


def test_a_note_the_user_deleted_is_not_put_back_by_the_agent(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    note = store.add_note(conv.id, text="不吃辣", topic="口味", source="stated").note

    assert store.delete_note(conv.id, note.id) is True
    assert store.list_notes(conv.id) == []

    for source in ("stated", "inferred"):
        again = store.add_note(conv.id, text=" 不吃辣 ", topic="口味", source=source)
        assert (again.note, again.reason) == (None, "deleted_by_user")
    assert store.list_notes(conv.id) == []
    assert store.dismissed_texts(conv.id) == ["不吃辣"]

    # 只拦用户删过的那句话,同一件事换一种说法、或别的偏好都照常记
    assert store.add_note(conv.id, text="可以吃微辣", topic="口味", source="stated").reason is None


def test_deleting_a_note_that_does_not_exist_reports_false(tmp_path):
    store = new_store(tmp_path)
    mine, other = store.create(), store.create()
    note = store.add_note(other.id, text="带着老人", topic="同行人", source="stated").note

    assert store.delete_note(mine.id, 9999) is False
    assert store.delete_note(mine.id, note.id) is False  # 别的会话的笔记不能从这里删
    assert [n.text for n in store.list_notes(other.id)] == ["带着老人"]


def texts(store, conv_id) -> list[str]:
    return [n.text for n in store.list_notes(conv_id)]


def test_a_newer_stated_note_replaces_the_older_one_on_the_same_topic(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    store.add_note(conv.id, text="不吃辣", topic="口味", source="stated")
    store.add_note(conv.id, text="带着老人", topic="同行人", source="stated")

    store.add_note(conv.id, text="其实能吃微辣", topic="口味", source="stated")

    assert sorted(texts(store, conv.id)) == ["其实能吃微辣", "带着老人"]


def test_stated_notes_are_listed_before_inferred_ones(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    store.add_note(conv.id, text="喜欢慢节奏", topic="节奏", source="inferred")
    store.add_note(conv.id, text="不吃辣", topic="口味", source="stated")

    assert texts(store, conv.id) == ["不吃辣", "喜欢慢节奏"]


def test_an_inference_never_overrides_what_the_user_said(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    store.add_note(conv.id, text="不吃辣", topic="口味", source="stated")

    result = store.add_note(conv.id, text="好像能吃辣", topic="口味", source="inferred")

    assert (result.note, result.reason) == (None, "stated_exists")
    assert texts(store, conv.id) == ["不吃辣"]


def test_a_later_inference_replaces_an_earlier_one_and_a_statement_replaces_both(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    store.add_note(conv.id, text="喜欢慢节奏", topic="节奏", source="inferred")
    store.add_note(conv.id, text="其实想多逛几个地方", topic="节奏", source="inferred")
    assert texts(store, conv.id) == ["其实想多逛几个地方"]

    store.add_note(conv.id, text="每天最多两个景点", topic="节奏", source="stated")
    assert [(n.text, n.source) for n in store.list_notes(conv.id)] == [("每天最多两个景点", "stated")]


def test_inferences_are_capped_and_the_oldest_goes_first_but_statements_stay(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    store.add_note(conv.id, text="不吃辣", topic="口味", source="stated")
    for i in range(MAX_INFERRED_NOTES + 2):
        store.add_note(conv.id, text=f"推测{i}", topic=f"话题{i}", source="inferred")

    inferred = [n.text for n in store.list_notes(conv.id) if n.source == "inferred"]
    assert inferred == [f"推测{i}" for i in range(2, MAX_INFERRED_NOTES + 2)]
    assert "不吃辣" in texts(store, conv.id)


def test_the_user_can_edit_a_note_and_an_edited_inference_becomes_a_statement(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    guess = store.add_note(conv.id, text="喜欢慢节奏", topic="节奏", source="inferred").note

    edited = store.update_note(conv.id, guess.id, "每天最多两个景点")

    assert (edited.id, edited.text, edited.topic, edited.source) == (
        guess.id,
        "每天最多两个景点",
        "节奏",
        "stated",
    )
    assert [(n.text, n.source) for n in store.list_notes(conv.id)] == [("每天最多两个景点", "stated")]
    # 之后 agent 的推测压不过它
    assert store.add_note(conv.id, text="想多逛", topic="节奏", source="inferred").reason == "stated_exists"


def test_editing_rejects_blank_text_and_other_conversations_notes(tmp_path):
    store = new_store(tmp_path)
    mine, other = store.create(), store.create()
    note = store.add_note(other.id, text="带着老人", topic="同行人", source="stated").note

    assert store.update_note(mine.id, note.id, "改掉") is None
    assert texts(store, other.id) == ["带着老人"]
    with pytest.raises(ValueError):
        store.update_note(other.id, note.id, "   ")


def test_the_old_wording_of_an_edited_note_is_not_put_back_by_the_agent(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    note = store.add_note(conv.id, text="不吃辣", topic="口味", source="stated").note
    store.update_note(conv.id, note.id, "能吃微辣")

    again = store.add_note(conv.id, text="不吃辣", topic="口味", source="stated")

    assert (again.note, again.reason) == (None, "deleted_by_user")
    assert texts(store, conv.id) == ["能吃微辣"]


def test_a_note_for_a_conversation_that_no_longer_exists_is_refused_not_raised(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    store.delete(conv.id)

    result = store.add_note(conv.id, text="不吃辣", topic="口味", source="stated")

    assert (result.note, result.reason) == (None, "conversation_missing")


def test_only_the_most_recent_deleted_notes_are_listed_for_the_prompt_but_all_stay_blocked(tmp_path):
    store = new_store(tmp_path)
    conv = store.create()
    total = MAX_DISMISSED_SHOWN + 3
    for i in range(total):
        note = store.add_note(conv.id, text=f"偏好{i}", topic=f"话题{i}", source="stated").note
        store.delete_note(conv.id, note.id)

    assert store.dismissed_texts(conv.id) == [f"偏好{i}" for i in range(3, total)]
    assert store.add_note(conv.id, text="偏好0", topic="话题0", source="stated").reason == "deleted_by_user"
