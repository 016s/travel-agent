import json

import httpx
import pytest

from app.llm import (
    FakeLLMClient,
    LLMConfig,
    LLMError,
    LLMResponse,
    Message,
    OpenAICompatClient,
    TextDelta,
    ToolCall,
)

USER = [Message(role="user", content="hi")]


def client_returning(response: httpx.Response) -> OpenAICompatClient:
    return OpenAICompatClient(
        LLMConfig.from_env({"LLM_API_KEY": "k"}),
        transport=httpx.MockTransport(lambda request: response),
    )


def sse(*chunks: dict | str) -> httpx.Response:
    body = "".join(
        f"data: {c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)}\n\n"
        for c in chunks
    )
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def delta(**fields) -> dict:
    return {"choices": [{"delta": fields}]}


async def collect(client: OpenAICompatClient):
    return [event async for event in client.stream(USER)]


async def test_plain_reply_is_parsed():
    client = client_returning(
        httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "你好"}, "finish_reason": "stop"}]},
        )
    )
    assert await client.complete(USER) == LLMResponse(content="你好", finish_reason="stop")


async def test_tool_call_reply_is_parsed():
    client = client_returning(
        httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {"name": "search", "arguments": '{"q": "杭州"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )
    )
    assert await client.complete(USER) == LLMResponse(
        content=None,
        tool_calls=[ToolCall(id="c1", name="search", arguments={"q": "杭州"})],
        finish_reason="tool_calls",
    )


async def test_stream_yields_text_deltas_then_final_response():
    client = client_returning(
        sse(
            delta(content="你"),
            delta(content="好"),
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            "[DONE]",
        )
    )
    assert await collect(client) == [
        TextDelta(text="你"),
        TextDelta(text="好"),
        LLMResponse(content="你好", finish_reason="stop"),
    ]


async def test_stream_merges_tool_call_fragments():
    client = client_returning(
        sse(
            delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q":'}}]),
            delta(tool_calls=[{"index": 0, "function": {"arguments": ' "西湖"}'}}]),
            delta(tool_calls=[{"index": 1, "id": "c2", "function": {"name": "weather", "arguments": "{}"}}]),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            "[DONE]",
        )
    )
    *deltas, final = await collect(client)
    assert deltas == []
    assert final == LLMResponse(
        tool_calls=[
            ToolCall(id="c1", name="search", arguments={"q": "西湖"}),
            ToolCall(id="c2", name="weather", arguments={}),
        ],
        finish_reason="tool_calls",
    )


async def test_malformed_tool_arguments_raise():
    client = client_returning(
        httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"id": "c1", "function": {"name": "search", "arguments": '{"q": "杭'}}
                            ]
                        },
                        "finish_reason": "length",
                    }
                ]
            },
        )
    )
    with pytest.raises(LLMError, match="search"):
        await client.complete(USER)


async def test_truncated_streamed_tool_arguments_raise():
    client = client_returning(
        sse(
            delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q": "杭'}}]),
            "[DONE]",
        )
    )
    with pytest.raises(LLMError, match="search"):
        await collect(client)


async def test_error_payload_in_stream_raises():
    client = client_returning(
        sse(delta(content="部分"), {"error": {"message": "overloaded", "type": "server_error"}})
    )
    with pytest.raises(LLMError, match="overloaded"):
        await collect(client)


async def test_fake_client_returns_preset_replies_in_order_and_records_calls():
    tool_reply = LLMResponse(tool_calls=[ToolCall(id="c1", name="search", arguments={})])
    fake = FakeLLMClient(["第一条", tool_reply])

    assert (await fake.complete(USER)).content == "第一条"
    assert [e async for e in fake.stream(USER)] == [tool_reply]
    assert fake.calls == [USER, USER]


async def test_stream_tool_name_repeated_in_every_fragment_is_not_duplicated():
    client = client_returning(
        sse(
            delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q":'}}]),
            delta(tool_calls=[{"index": 0, "function": {"name": "search", "arguments": ' "西湖"}'}}]),
            "[DONE]",
        )
    )
    *_, final = await collect(client)
    assert final.tool_calls == [ToolCall(id="c1", name="search", arguments={"q": "西湖"})]


async def test_stream_parallel_tool_calls_without_index_are_kept_separate():
    client = client_returning(
        sse(
            delta(tool_calls=[{"id": "c1", "function": {"name": "search", "arguments": '{"q":'}}]),
            delta(tool_calls=[{"function": {"arguments": ' "西湖"}'}}]),
            delta(tool_calls=[{"id": "c2", "function": {"name": "weather", "arguments": "{}"}}]),
            "[DONE]",
        )
    )
    *_, final = await collect(client)
    assert final.tool_calls == [
        ToolCall(id="c1", name="search", arguments={"q": "西湖"}),
        ToolCall(id="c2", name="weather", arguments={}),
    ]


async def test_error_body_with_http_200_raises_llm_error():
    client = client_returning(
        httpx.Response(200, json={"error": {"message": "quota exceeded"}})
    )
    with pytest.raises(LLMError, match="quota exceeded"):
        await client.complete(USER)
