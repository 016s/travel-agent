import json

from fastapi.testclient import TestClient

from app.llm import LLMError
from app.main import app, get_chat_model

from fakes import ScriptedChatModel


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.split("\n"))
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def make_client(fake) -> TestClient:
    app.dependency_overrides[get_chat_model] = lambda: fake
    return TestClient(app)


def teardown_function():
    app.dependency_overrides.clear()


def test_chat_streams_text_deltas_then_done():
    fake = ScriptedChatModel(["你好,我是旅游助手"])
    client = make_client(fake)

    response = client.post("/api/chat", json={"message": "你好"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert parse_sse(response.text) == [
        ("delta", {"text": "你好,我是旅游助手"}),
        ("done", {}),
    ]


def test_follow_up_turn_sees_the_thread_history_on_the_server():
    conv = TestClient(app).post("/api/conversations").json()
    first = ScriptedChatModel(["好的,几天?"])
    make_client(first).post(
        "/api/chat", json={"conversation_id": conv["id"], "message": "我想去成都"}
    )
    second = ScriptedChatModel(["好的"])
    make_client(second).post(
        "/api/chat", json={"conversation_id": conv["id"], "message": "三天"}
    )

    sent = second.calls[0]
    assert sent[0].type == "system"
    assert [(m.type, m.content) for m in sent[1:]] == [
        ("human", "我想去成都"),
        ("ai", "好的,几天?"),
        ("human", "三天"),
    ]


def failing_model() -> ScriptedChatModel:
    """先流出一段文字,然后上游中断(LLMError 不是瞬时错误,不自动重试)。"""
    return ScriptedChatModel([["前半句", LLMError("上游中断")]])


def test_chat_reports_model_failure_as_error_event():
    client = make_client(failing_model())

    response = client.post("/api/chat", json={"message": "你好"})

    events = parse_sse(response.text)
    assert events[0] == ("delta", {"text": "前半句"})
    assert events[-1][0] == "error"
    # 上游的错误文本不直接给用户,只给固定的提示
    assert "上游中断" not in events[-1][1]["message"]
    assert "模型" in events[-1][1]["message"]
    assert all(name != "done" for name, _ in events)


def test_chat_streams_each_delta_in_order():
    client = make_client(ScriptedChatModel([["你", "好", "呀"]]))

    response = client.post("/api/chat", json={"message": "hi"})

    assert parse_sse(response.text) == [
        ("delta", {"text": "你"}),
        ("delta", {"text": "好"}),
        ("delta", {"text": "呀"}),
        ("done", {}),
    ]


def test_chat_rejects_empty_messages():
    client = make_client(ScriptedChatModel(["x"]))

    assert client.post("/api/chat", json={"message": ""}).status_code == 422
    assert client.post("/api/chat", json={}).status_code == 422


def test_chat_unexpected_failure_becomes_error_event_without_leaking_details():
    # 意外异常会先自动重试 2 次;脚本用完后的 AssertionError 也是意外异常,重试用尽后报错
    client = make_client(ScriptedChatModel([RuntimeError("secret internal detail")]))

    response = client.post("/api/chat", json={"message": "hi"})

    events = parse_sse(response.text)
    assert events[-1][0] == "error"
    assert all("secret" not in data.get("message", "") for _, data in events)


def test_chat_reports_missing_api_key_as_readable_error(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    client = TestClient(app)

    response = client.post("/api/chat", json={"message": "hi"})

    assert response.status_code == 503
    assert "LLM_API_KEY" in response.json()["detail"]
