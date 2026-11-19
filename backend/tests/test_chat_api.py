import json

from fastapi.testclient import TestClient

from app.llm import FakeLLMClient, LLMError, TextDelta
from app.main import app, get_llm_client


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.split("\n"))
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def make_client(fake) -> TestClient:
    app.dependency_overrides[get_llm_client] = lambda: fake
    return TestClient(app)


def teardown_function():
    app.dependency_overrides.clear()


def test_chat_streams_text_deltas_then_done():
    fake = FakeLLMClient(["你好,我是旅游助手"])
    client = make_client(fake)

    response = client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": "你好"}]}
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert parse_sse(response.text) == [
        ("delta", {"text": "你好,我是旅游助手"}),
        ("done", {}),
    ]


def test_chat_sends_system_prompt_and_full_history_to_model():
    fake = FakeLLMClient(["好的"])
    client = make_client(fake)

    client.post(
        "/api/chat",
        json={
            "messages": [
                {"role": "user", "content": "我想去成都"},
                {"role": "assistant", "content": "好的,几天?"},
                {"role": "user", "content": "三天"},
            ]
        },
    )

    sent = fake.calls[0]
    assert sent[0].role == "system"
    assert [(m.role, m.content) for m in sent[1:]] == [
        ("user", "我想去成都"),
        ("assistant", "好的,几天?"),
        ("user", "三天"),
    ]


class FailingLLMClient:
    async def stream(self, messages, tools=None):
        yield TextDelta(text="前半句")
        raise LLMError("上游中断")


def test_chat_reports_model_failure_as_error_event():
    client = make_client(FailingLLMClient())

    response = client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": "你好"}]}
    )

    events = parse_sse(response.text)
    assert events[0] == ("delta", {"text": "前半句"})
    assert events[-1][0] == "error"
    # 上游的错误文本不直接给用户,只给固定的提示
    assert "上游中断" not in events[-1][1]["message"]
    assert "模型" in events[-1][1]["message"]
    assert all(name != "done" for name, _ in events)


class ChunkedLLMClient:
    async def stream(self, messages, tools=None):
        for piece in ["你", "好", "呀"]:
            yield TextDelta(text=piece)


def test_chat_streams_each_delta_in_order():
    client = make_client(ChunkedLLMClient())

    response = client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": "hi"}]}
    )

    assert parse_sse(response.text) == [
        ("delta", {"text": "你"}),
        ("delta", {"text": "好"}),
        ("delta", {"text": "呀"}),
        ("done", {}),
    ]


def test_chat_rejects_empty_messages():
    client = make_client(FakeLLMClient(["x"]))

    response = client.post("/api/chat", json={"messages": []})

    assert response.status_code == 422


class CrashingLLMClient:
    async def stream(self, messages, tools=None):
        raise RuntimeError("secret internal detail")
        yield  # pragma: no cover


def test_chat_unexpected_failure_becomes_error_event_without_leaking_details():
    client = make_client(CrashingLLMClient())

    response = client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": "hi"}]}
    )

    events = parse_sse(response.text)
    assert [name for name, _ in events] == ["error"]
    assert "secret" not in events[0][1]["message"]


def test_chat_reports_missing_api_key_as_readable_error(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    client = TestClient(app)

    response = client.post(
        "/api/chat", json={"messages": [{"role": "user", "content": "hi"}]}
    )

    assert response.status_code == 503
    assert "LLM_API_KEY" in response.json()["detail"]
