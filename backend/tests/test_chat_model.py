"""OpenAICompatChatModel 的线路测试:请求怎么发、响应怎么解析、厂商怪癖、错误怎么传出。

不访问任何服务,用 httpx.MockTransport 模拟厂商。
"""

import json

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.llm import ContextLengthError, LLMConfig, LLMError
from app.llm.chat_model import OpenAICompatChatModel

USER = [HumanMessage("hi")]
CONFIG = LLMConfig(base_url="https://example.com/v1", api_key="sk-x", model="m1")
PLAIN_REPLY = {"choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}]}


def model_returning(response: httpx.Response) -> OpenAICompatChatModel:
    return OpenAICompatChatModel(CONFIG, transport=httpx.MockTransport(lambda request: response))


def capturing_model(config: LLMConfig = CONFIG) -> tuple[OpenAICompatChatModel, list[httpx.Request]]:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=PLAIN_REPLY)

    return OpenAICompatChatModel(config, transport=httpx.MockTransport(handler)), captured


def sse(*chunks: dict | str) -> httpx.Response:
    body = "".join(
        f"data: {c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)}\n\n"
        for c in chunks
    )
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def delta(**fields) -> dict:
    return {"choices": [{"delta": fields}]}


async def collect(model: OpenAICompatChatModel):
    """文字分片列表 + 汇总后的最终消息(astream 的分片相加就是完整回复)。"""
    chunks = [c async for c in model.astream(USER)]
    final = chunks[0]
    for c in chunks[1:]:
        final = final + c
    return [c.content for c in chunks if c.content], final


def calls_of(message) -> list[tuple]:
    return [(c["id"], c["name"], c["args"]) for c in message.tool_calls]


async def test_env_config_becomes_request():
    config = LLMConfig.from_env(
        {"LLM_BASE_URL": "https://example.com/v1", "LLM_API_KEY": "sk-x", "LLM_MODEL": "m1"}
    )
    model, captured = capturing_model(config)

    await model.ainvoke([HumanMessage("你好")])

    (req,) = captured
    assert str(req.url) == "https://example.com/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer sk-x"
    body = json.loads(req.content)
    assert body["model"] == "m1"
    assert body["messages"] == [{"role": "user", "content": "你好"}]
    assert "tools" not in body
    assert not body.get("stream")


async def test_defaults_to_deepseek_and_empty_env_falls_back():
    config = LLMConfig.from_env({"LLM_BASE_URL": "", "LLM_API_KEY": "sk-x", "LLM_MODEL": ""})
    model, captured = capturing_model(config)

    await model.ainvoke([HumanMessage("a")])

    (req,) = captured
    assert str(req.url) == "https://api.deepseek.com/chat/completions"
    assert json.loads(req.content)["model"] == "deepseek-flash"


def test_missing_api_key_is_an_error():
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        LLMConfig.from_env({})


async def test_tools_and_tool_messages_are_serialized():
    model, captured = capturing_model()
    tool = {
        "type": "function",
        "function": {
            "name": "search",
            "description": "搜索景点",
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
        },
    }

    await model.bind_tools([tool]).ainvoke(
        [
            HumanMessage("找景点"),
            AIMessage("", tool_calls=[{"id": "c1", "name": "search", "args": {"q": "杭州"}}]),
            ToolMessage("西湖", tool_call_id="c1", name="search"),
        ]
    )

    body = json.loads(captured[0].content)
    assert body["tools"] == [tool]
    assert body["messages"][1] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "search", "arguments": json.dumps({"q": "杭州"}, ensure_ascii=False)},
            }
        ],
    }
    assert body["messages"][2] == {"role": "tool", "content": "西湖", "tool_call_id": "c1"}


async def test_plain_reply_is_parsed():
    model = model_returning(
        httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "你好"}, "finish_reason": "stop"}]},
        )
    )

    message = await model.ainvoke(USER)

    assert (message.content, message.tool_calls) == ("你好", [])
    assert message.response_metadata["finish_reason"] == "stop"


async def test_tool_call_reply_is_parsed():
    model = model_returning(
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

    message = await model.ainvoke(USER)

    assert message.content == ""
    assert calls_of(message) == [("c1", "search", {"q": "杭州"})]
    assert message.response_metadata["finish_reason"] == "tool_calls"


async def test_stream_yields_text_deltas_then_final_response():
    model = model_returning(
        sse(
            delta(content="你"),
            delta(content="好"),
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            "[DONE]",
        )
    )

    deltas, final = await collect(model)

    assert deltas == ["你", "好"]
    assert (final.content, final.tool_calls) == ("你好", [])
    assert final.response_metadata["finish_reason"] == "stop"


async def test_stream_merges_tool_call_fragments():
    model = model_returning(
        sse(
            delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q":'}}]),
            delta(tool_calls=[{"index": 0, "function": {"arguments": ' "西湖"}'}}]),
            delta(tool_calls=[{"index": 1, "id": "c2", "function": {"name": "weather", "arguments": "{}"}}]),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            "[DONE]",
        )
    )

    deltas, final = await collect(model)

    assert deltas == []
    assert calls_of(final) == [("c1", "search", {"q": "西湖"}), ("c2", "weather", {})]
    assert final.invalid_tool_calls == []
    assert final.response_metadata["finish_reason"] == "tool_calls"
    # ainvoke(stream=True) 走同一条流,结果是完整的 AIMessage
    message = await model.ainvoke(USER, stream=True)
    assert type(message) is AIMessage and calls_of(message) == calls_of(final)


async def test_malformed_tool_arguments_raise():
    model = model_returning(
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
        await model.ainvoke(USER)


async def test_truncated_streamed_tool_arguments_raise():
    # 截断的参数不能被 LangChain 悄悄"修好"成 invalid_tool_calls,必须报错
    model = model_returning(
        sse(
            delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q": "杭'}}]),
            "[DONE]",
        )
    )

    with pytest.raises(LLMError, match="search"):
        await collect(model)
    with pytest.raises(LLMError, match="search"):
        await model.ainvoke(USER, stream=True)


async def test_error_payload_in_stream_raises():
    model = model_returning(
        sse(delta(content="部分"), {"error": {"message": "overloaded", "type": "server_error"}})
    )

    with pytest.raises(LLMError, match="overloaded"):
        await collect(model)


async def test_stream_tool_name_repeated_in_every_fragment_is_not_duplicated():
    model = model_returning(
        sse(
            delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q":'}}]),
            delta(tool_calls=[{"index": 0, "function": {"name": "search", "arguments": ' "西湖"}'}}]),
            "[DONE]",
        )
    )

    _, final = await collect(model)

    assert calls_of(final) == [("c1", "search", {"q": "西湖"})]


async def test_stream_parallel_tool_calls_without_index_are_kept_separate():
    model = model_returning(
        sse(
            delta(tool_calls=[{"id": "c1", "function": {"name": "search", "arguments": '{"q":'}}]),
            delta(tool_calls=[{"function": {"arguments": ' "西湖"}'}}]),
            delta(tool_calls=[{"id": "c2", "function": {"name": "weather", "arguments": "{}"}}]),
            "[DONE]",
        )
    )

    _, final = await collect(model)

    assert calls_of(final) == [("c1", "search", {"q": "西湖"}), ("c2", "weather", {})]


async def test_error_body_with_http_200_raises_llm_error():
    model = model_returning(httpx.Response(200, json={"error": {"message": "quota exceeded"}}))

    with pytest.raises(LLMError, match="quota exceeded"):
        await model.ainvoke(USER)


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_http_status_errors_propagate_unchanged_on_both_paths(status):
    model = model_returning(httpx.Response(status, json={"error": {"message": "x"}}))

    with pytest.raises(httpx.HTTPStatusError) as blocking:
        await model.ainvoke(USER)
    with pytest.raises(httpx.HTTPStatusError) as streaming:
        await model.ainvoke(USER, stream=True)

    assert blocking.value.response.status_code == streaming.value.response.status_code == status


async def test_timeout_propagates_unchanged_on_both_paths():
    def boom(request: httpx.Request):
        raise httpx.ReadTimeout("timed out", request=request)

    model = OpenAICompatChatModel(CONFIG, transport=httpx.MockTransport(boom))

    with pytest.raises(httpx.ReadTimeout):
        await model.ainvoke(USER)
    with pytest.raises(httpx.ReadTimeout):
        await model.ainvoke(USER, stream=True)


def test_the_api_key_does_not_appear_in_repr():
    assert "sk-x" not in repr(OpenAICompatChatModel(CONFIG))


OVERFLOW_BODIES = [
    {"error": {"message": "This model's maximum context length is 131072 tokens. However, you requested 140000 tokens", "type": "invalid_request_error"}},
    {"error": {"code": "context_length_exceeded", "message": "too long"}},
]


@pytest.mark.parametrize("body", OVERFLOW_BODIES)
@pytest.mark.parametrize("status", [400, 413])
async def test_a_context_overflow_response_raises_context_length_error_on_both_paths(status, body):
    model = model_returning(httpx.Response(status, json=body))

    with pytest.raises(ContextLengthError) as blocking:
        await model.ainvoke(USER)
    with pytest.raises(ContextLengthError) as streaming:
        await model.ainvoke(USER, stream=True)

    # 上游的原文(可能带 key、URL)不进异常消息
    assert "131072" not in str(blocking.value) and "131072" not in str(streaming.value)


async def test_a_400_that_is_not_about_context_stays_an_http_status_error():
    model = model_returning(httpx.Response(400, json={"error": {"message": "Invalid parameter: temperature"}}))

    with pytest.raises(httpx.HTTPStatusError):
        await model.ainvoke(USER)
    with pytest.raises(httpx.HTTPStatusError):
        await model.ainvoke(USER, stream=True)


async def test_a_400_with_a_non_json_body_stays_an_http_status_error():
    model = model_returning(httpx.Response(400, text="Bad Request"))

    with pytest.raises(httpx.HTTPStatusError):
        await model.ainvoke(USER)
    with pytest.raises(httpx.HTTPStatusError):
        await model.ainvoke(USER, stream=True)


async def test_a_context_overflow_reported_inside_a_200_body_or_stream_is_also_detected():
    in_body = model_returning(httpx.Response(200, json={"error": {"message": "maximum context length exceeded"}}))
    in_stream = model_returning(sse(delta(content="部分"), {"error": {"message": "maximum context length exceeded"}}))

    with pytest.raises(ContextLengthError):
        await in_body.ainvoke(USER)
    with pytest.raises(ContextLengthError):
        await collect(in_stream)
