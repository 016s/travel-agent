import pytest
from fastapi.testclient import TestClient

from app.llm import FakeLLMClient
from app.main import app, get_llm_client, get_store
from app.store import ConversationStore

from test_chat_api import parse_sse
from test_itinerary_api import ITINERARY, tool_call_response


@pytest.fixture
def client(tmp_path):
    store = ConversationStore(tmp_path / "travel.db")
    app.dependency_overrides[get_store] = lambda: store
    yield TestClient(app)
    app.dependency_overrides.clear()


def chat(client, conv_id, fake, text="想去成都玩几天", itinerary=None, history=()):
    app.dependency_overrides[get_llm_client] = lambda: fake
    body = {
        "conversation_id": conv_id,
        "messages": [*history, {"role": "user", "content": text}],
    }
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

    assert client.delete(f"/api/conversations/{a['id']}").status_code == 204
    assert client.get(f"/api/conversations/{a['id']}").status_code == 404
    assert client.delete(f"/api/conversations/{a['id']}").status_code == 404
    assert [c["id"] for c in client.get("/api/conversations").json()] == [b["id"]]


def test_chat_persists_messages_and_itinerary_to_conversation(client):
    conv = client.post("/api/conversations").json()
    fake = FakeLLMClient([tool_call_response(ITINERARY), "已安排好"])

    events = parse_sse(chat(client, conv["id"], fake).text)
    assert events[-1] == ("done", {})

    detail = client.get(f"/api/conversations/{conv['id']}").json()
    assert detail["messages"] == [
        {"role": "user", "content": "想去成都玩几天"},
        {"role": "assistant", "content": "已安排好"},
    ]
    assert detail["itinerary"] == ITINERARY
    assert detail["title"] == "想去成都玩几天"


def test_follow_up_chat_keeps_itinerary_when_model_does_not_update_it(client):
    conv = client.post("/api/conversations").json()
    chat(client, conv["id"], FakeLLMClient([tool_call_response(ITINERARY), "好"]))
    detail = client.get(f"/api/conversations/{conv['id']}").json()

    chat(
        client,
        conv["id"],
        FakeLLMClient(["成都签证不需要"]),
        text="要签证吗",
        itinerary=detail["itinerary"],
        history=detail["messages"],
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
    response = chat(client, "nope", FakeLLMClient(["x"]))

    assert response.status_code == 404


def test_failed_stream_still_saves_user_message_and_partial_reply(client):
    from test_chat_api import FailingLLMClient

    conv = client.post("/api/conversations").json()

    events = parse_sse(chat(client, conv["id"], FailingLLMClient()).text)

    assert events[-1][0] == "error"
    detail = client.get(f"/api/conversations/{conv['id']}").json()
    assert detail["messages"] == [
        {"role": "user", "content": "想去成都玩几天"},
        {"role": "assistant", "content": "前半句"},
    ]
