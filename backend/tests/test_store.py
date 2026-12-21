from app.store import ConversationStore

ITINERARY = {"destination": "成都", "assumptions": [], "days": []}


def test_saved_conversation_survives_restart(tmp_path):
    db = tmp_path / "travel.db"
    store = ConversationStore(db)
    conv = store.create()
    store.touch(conv.id, "想去成都玩三天")
    store.save_itinerary(conv.id, ITINERARY)

    reopened = ConversationStore(db).get(conv.id)

    assert reopened is not None
    assert reopened.itinerary == ITINERARY
    assert reopened.title == "想去成都玩三天"


def test_new_conversation_does_not_affect_existing_and_list_is_newest_first(tmp_path):
    store = ConversationStore(tmp_path / "travel.db")
    first = store.create()
    store.touch(first.id, "想去成都玩三天")
    store.save_itinerary(first.id, ITINERARY)
    second = store.create()

    assert [c.id for c in store.list()] == [second.id, first.id]
    untouched = store.get(first.id)
    assert untouched.itinerary == ITINERARY
    assert store.get(second.id).itinerary is None


def test_delete_removes_only_that_conversation(tmp_path):
    store = ConversationStore(tmp_path / "travel.db")
    keep = store.create()
    store.save_itinerary(keep.id, ITINERARY)
    gone = store.create()
    store.save_itinerary(gone.id, {"destination": "重庆", "assumptions": [], "days": []})

    assert store.delete(gone.id) is True
    assert store.get(gone.id) is None
    assert store.delete(gone.id) is False
    assert store.get(keep.id).itinerary == ITINERARY
