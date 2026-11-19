import httpx
import pytest

from app.llm import FakeLLMClient, LLMError, TextDelta

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401

SECRET = "sk-super-secret-key"


class RaisingLLMClient:
    """第一次调用抛出给定异常,之后正常回复,用来验证出错后可以重试。"""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self._calls = 0

    async def stream(self, messages, tools=None):
        self._calls += 1
        if self._calls == 1:
            raise self._exc
        yield TextDelta(text="恢复了")


def status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request(
        "POST", "https://api.example.com/chat/completions", headers={"Authorization": f"Bearer {SECRET}"}
    )
    return httpx.HTTPStatusError(f"{code} for {request.url}", request=request, response=httpx.Response(code, request=request))


def chat(client, text="你好"):
    return parse_sse(client.post("/api/chat", json={"messages": [{"role": "user", "content": text}]}).text)


@pytest.mark.parametrize(
    "exc, expected",
    [
        (httpx.ReadTimeout(f"timed out Bearer {SECRET}"), "超时"),
        (httpx.ConnectError(f"connection refused {SECRET}"), "无法连接"),
        (status_error(401), "API Key"),
        (status_error(429), "请求太频繁"),
        (status_error(500), "暂时不可用"),
    ],
)
def test_model_failures_become_readable_error_events_without_secrets(exc, expected):
    client = make_client(RaisingLLMClient(exc))

    events = chat(client)

    assert [name for name, _ in events] == ["error"]
    message = events[0][1]["message"]
    assert expected in message
    assert SECRET not in message
    assert "api.example.com" not in message


def test_conversation_can_continue_after_a_model_error():
    client = make_client(RaisingLLMClient(httpx.ReadTimeout("timed out")))

    first = chat(client)
    second = chat(client)

    assert first[-1][0] == "error"
    assert second == [("delta", {"text": "恢复了"}), ("done", {})]


def test_error_event_keeps_text_already_streamed_and_has_no_done():
    class Partial:
        async def stream(self, messages, tools=None):
            yield TextDelta(text="前半句")
            raise httpx.ReadTimeout("timed out")

    events = chat(make_client(Partial()))

    assert [name for name, _ in events] == ["delta", "error"]
    assert "超时" in events[1][1]["message"]
