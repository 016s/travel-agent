import pytest
from fastapi.testclient import TestClient

from fakes import ScriptedChatModel
from app.main import app, get_chat_model, get_store
from app.store import ConversationStore

from test_chat_api import parse_sse
from test_itinerary_api import ITINERARY, tool_call_response


@pytest.fixture
def client(tmp_path):
    store = ConversationStore(tmp_path / "travel.db")
    app.dependency_overrides[get_store] = lambda: store
    yield TestClient(app)
    app.dependency_overrides.clear()


def chat(client, conv_id, fake, text="想去成都玩几天", itinerary=None):
    app.dependency_overrides[get_chat_model] = lambda: fake
    body = {"conversation_id": conv_id, "message": text}
    if itinerary:
        body["itinerary"] = itinerary
    return client.post("/api/chat", json=body)


def test_create_list_get_delete_conversations(client):
    a = client.post("/api/conversations").json()
    b = client.post("/api/conversations").json()

    listed = client.get("/api/conversations").json()
    assert [c["id"] for c in listed] == [b["id"], a["id"]]
    assert {"id", "title", "updated_at"} <= set(listed[0])

    detail = client.get(f"/api/conversations/{a['id']}").json()
    assert detail["messages"] == []
    assert detail["itinerary"] is None
    assert detail["turn"]["status"] == "done" and detail["turn"]["turn_id"] is None

    assert client.delete(f"/api/conversations/{a['id']}").status_code == 204
    assert client.get(f"/api/conversations/{a['id']}").status_code == 404
    assert client.delete(f"/api/conversations/{a['id']}").status_code == 404
    assert [c["id"] for c in client.get("/api/conversations").json()] == [b["id"]]


def test_chat_persists_messages_and_itinerary_to_conversation(client):
    conv = client.post("/api/conversations").json()
    fake = ScriptedChatModel([tool_call_response(ITINERARY), "已安排好"])

    events = parse_sse(chat(client, conv["id"], fake).text)
    assert events[-1] == ("done", {})

    detail = client.get(f"/api/conversations/{conv['id']}").json()
    assert detail["messages"] == [
        {"role": "user", "content": "想去成都玩几天"},
        {"role": "assistant", "content": "已安排好"},
    ]
    assert detail["itinerary"] == ITINERARY
    assert detail["title"] == "想去成都玩几天"
    assert detail["turn"]["status"] == "done"


def test_follow_up_chat_keeps_itinerary_when_model_does_not_update_it(client):
    conv = client.post("/api/conversations").json()
    chat(client, conv["id"], ScriptedChatModel([tool_call_response(ITINERARY), "好"]))
    detail = client.get(f"/api/conversations/{conv['id']}").json()

    chat(
        client,
        conv["id"],
        ScriptedChatModel(["成都签证不需要"]),
        text="要签证吗",
        itinerary=detail["itinerary"],
    )

    after = client.get(f"/api/conversations/{conv['id']}").json()
    assert after["itinerary"] == ITINERARY
    assert [m["content"] for m in after["messages"]] == [
        "想去成都玩几天",
        "好",
        "要签证吗",
        "成都签证不需要",
    ]


def test_chat_with_unknown_conversation_is_404(client):
    response = chat(client, "nope", ScriptedChatModel(["x"]))

    assert response.status_code == 404


def test_failed_stream_saves_user_message_and_the_partial_text_as_incomplete(client):
    from test_chat_api import failing_model

    conv = client.post("/api/conversations").json()

    events = parse_sse(chat(client, conv["id"], failing_model()).text)

    assert events[-1][0] == "error"
    detail = client.get(f"/api/conversations/{conv['id']}").json()
    # 失败节点的输出不进 checkpoint;半截文字按 turns 表补成标了 unfinished 的消息只读展示
    assert detail["messages"] == [
        {"role": "user", "content": "想去成都玩几天"},
        {"role": "assistant", "content": "前半句", "unfinished": True},
    ]
    assert detail["turn"]["status"] == "failed"
    assert detail["turn"]["partial_text"] == "前半句"
    assert "模型" in detail["turn"]["error"]


def chat_new(client, fake, text="想去成都玩几天"):
    app.dependency_overrides[get_chat_model] = lambda: fake
    return client.post(
        "/api/chat",
        json={"create_conversation": True, "message": text},
    )


def test_chat_can_create_the_conversation_and_announce_its_id_first(client):
    events = parse_sse(chat_new(client, ScriptedChatModel(["你好"])).text)

    name, data = events[0]
    assert name == "conversation"
    detail = client.get(f"/api/conversations/{data['id']}").json()
    assert detail["messages"] == [
        {"role": "user", "content": "想去成都玩几天"},
        {"role": "assistant", "content": "你好"},
    ]
    assert [c["id"] for c in client.get("/api/conversations").json()] == [data["id"]]


def test_failed_first_chat_keeps_the_user_message_instead_of_an_empty_conversation(client):
    from test_chat_api import failing_model

    events = parse_sse(chat_new(client, failing_model()).text)

    conv_id = events[0][1]["id"]
    detail = client.get(f"/api/conversations/{conv_id}").json()
    assert detail["messages"] == [
        {"role": "user", "content": "想去成都玩几天"},
        {"role": "assistant", "content": "前半句", "unfinished": True},
    ]
    assert detail["turn"]["status"] == "failed"


class BrokenStore:
    path = ":memory:"

    def create(self, *args):
        raise RuntimeError("disk full")

    def get(self, conv_id):
        return None


def test_chat_still_works_when_creating_the_conversation_fails(client):
    app.dependency_overrides[get_store] = lambda: BrokenStore()

    events = parse_sse(chat_new(client, ScriptedChatModel(["你好"])).text)

    assert events == [("delta", {"text": "你好"}), ("done", {})]
