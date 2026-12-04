import logging

import httpx
import openai
import pytest

from app.llm import LLMError

from fakes import ScriptedChatModel

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401

SECRET = "sk-super-secret-key"
REQUEST = httpx.Request(
    "POST", "https://api.deepseek.com/chat/completions", headers={"Authorization": f"Bearer {SECRET}"}
)


def raising_model(exc: Exception) -> ScriptedChatModel:
    """第一次调用抛出给定异常,之后正常回复,用来验证出错后可以重试。"""
    return ScriptedChatModel([exc, "恢复了"])


def status_error(cls, code: int, detail: str = "upstream said no"):
    """SDK 的状态码异常:openai.APIStatusError 的子类,带 status_code 和响应体。"""
    message = f"Error code: {code} - {detail}"
    return cls(message, response=httpx.Response(code, request=REQUEST), body={"error": {"message": detail}})


def overflow_error(detail: str):
    return status_error(openai.BadRequestError, 400, detail)


def chat(client, text="你好"):
    return parse_sse(client.post("/api/chat", json={"messages": [{"role": "user", "content": text}]}).text)


@pytest.mark.parametrize(
    "exc, expected",
    [
        (openai.APITimeoutError(request=REQUEST), "超时"),
        (openai.APIConnectionError(message=f"connection refused {SECRET}", request=REQUEST), "无法连接"),
        (status_error(openai.AuthenticationError, 401), "API Key"),
        (status_error(openai.PermissionDeniedError, 403), "API Key"),
        (status_error(openai.RateLimitError, 429), "请求太频繁"),
        (status_error(openai.InternalServerError, 500), "暂时不可用"),
    ],
)
def test_model_failures_become_readable_error_events_without_secrets(exc, expected):
    client = make_client(raising_model(exc))

    events = chat(client)

    assert [name for name, _ in events] == ["error"]
    message = events[0][1]["message"]
    assert expected in message
    assert SECRET not in message
    assert "api.deepseek.com" not in message
    assert "code" not in events[0][1]  # 只有上下文超限才带 code


def test_a_real_context_overflow_gets_the_context_too_long_code():
    exc = overflow_error("This model's maximum context length is 131072 tokens. However, you requested 140000 tokens")
    client = make_client(raising_model(exc))

    events = chat(client)

    assert [name for name, _ in events] == ["error"]
    assert events[0][1]["code"] == "context_too_long"
    # 上游原文(可能带 key、URL)不进给用户的消息
    assert "131072" not in events[0][1]["message"]


def test_conversation_can_continue_after_a_model_error():
    client = make_client(raising_model(openai.APITimeoutError(request=REQUEST)))

    first = chat(client)
    second = chat(client)

    assert first[-1][0] == "error"
    assert second == [("delta", {"text": "恢复了"}), ("done", {})]


def test_error_event_keeps_text_already_streamed_and_has_no_done():
    events = chat(make_client(ScriptedChatModel([["前半句", openai.APITimeoutError(request=REQUEST)]])))

    assert [name for name, _ in events] == ["delta", "error"]
    assert "超时" in events[1][1]["message"]


PROVIDER_DETAILS = [
    f"模型返回错误: Incorrect API key provided: {SECRET}",
    f"工具 update_itinerary 的参数不完整或不是合法 JSON: '{{\"destination\": \"{SECRET}'",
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
