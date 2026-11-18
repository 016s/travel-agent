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
    assert "上游中断" in events[-1][1]["message"]
    assert all(name != "done" for name, _ in events)
