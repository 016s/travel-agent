import logging

import httpx
import pytest

from app.llm import LLMConfig, LLMError, OpenAICompatChatModel

from fakes import ScriptedChatModel

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401

SECRET = "sk-super-secret-key"


def raising_model(exc: Exception) -> ScriptedChatModel:
    """第一次调用抛出给定异常,之后正常回复,用来验证出错后可以重试。"""
    return ScriptedChatModel([exc, "恢复了"])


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
    client = make_client(raising_model(exc))

    events = chat(client)

    assert [name for name, _ in events] == ["error"]
    message = events[0][1]["message"]
    assert expected in message
    assert SECRET not in message
    assert "api.example.com" not in message


def test_conversation_can_continue_after_a_model_error():
    client = make_client(raising_model(httpx.ReadTimeout("timed out")))

    first = chat(client)
    second = chat(client)

    assert first[-1][0] == "error"
    assert second == [("delta", {"text": "恢复了"}), ("done", {})]


def test_error_event_keeps_text_already_streamed_and_has_no_done():
    events = chat(make_client(ScriptedChatModel([["前半句", httpx.ReadTimeout("timed out")]])))

    assert [name for name, _ in events] == ["delta", "error"]
    assert "超时" in events[1][1]["message"]


PROVIDER_DETAILS = [
    f"模型返回错误: Incorrect API key provided: {SECRET}",
    f"流式响应中途出错: Incorrect API key provided: {SECRET}",
    f"工具 update_itinerary 的参数不是合法 JSON(可能被截断): '{{\"destination\": \"{SECRET}'",
]


@pytest.mark.parametrize("detail", PROVIDER_DETAILS)
def test_provider_text_inside_an_llm_error_is_never_shown_to_the_user(detail):
    client = make_client(raising_model(LLMError(detail)))

    events = chat(client)

    assert [name for name, _ in events] == ["error"]
    message = events[0][1]["message"]
    assert SECRET not in message
    assert "Incorrect API key" not in message and "参数" not in message
    assert "模型" in message and "重试" in message  # 仍然是用户看得懂、能操作的提示


def test_the_underlying_detail_is_logged_with_secrets_redacted(caplog, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", SECRET)
    client = make_client(raising_model(LLMError(PROVIDER_DETAILS[0] + " (sk-abcdef123456 / Bearer tok_987654)")))

    with caplog.at_level(logging.WARNING):
        chat(client)

    assert "Incorrect API key provided" in caplog.text  # 排查需要的细节还在
    assert SECRET not in caplog.text
    assert "sk-abcdef123456" not in caplog.text and "tok_987654" not in caplog.text


def test_an_error_object_in_the_provider_stream_reaches_the_user_only_as_a_friendly_message():
    body = f'data: {{"error": {{"message": "Incorrect API key provided: {SECRET}"}}}}\n\n'
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=body))
    llm = OpenAICompatChatModel(LLMConfig(base_url="https://api.example.com", api_key=SECRET, model="m"), transport=transport)

    events = chat(make_client(llm))

    assert [name for name, _ in events] == ["error"]
    assert SECRET not in events[0][1]["message"]
    assert "Incorrect API key" not in events[0][1]["message"]
