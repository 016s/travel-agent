"""build_chat_model 的线路测试:请求怎么发、响应怎么解析、错误怎么识别。

模型现在是 langchain-deepseek 的 ChatDeepSeek(内部即 langchain-openai 的实现),厂商怪癖由它处理;
这里只钉住本项目依赖的约定:chat/completions、Bearer 认证、工具调用和工具结果的消息格式、流式分片。
不访问任何服务,用 httpx.MockTransport 模拟厂商。
"""

import json

import httpx
import openai
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.llm import LLMConfig, build_chat_model, is_context_overflow

USER = [HumanMessage("hi")]
CONFIG = LLMConfig(base_url="https://example.com/v1", api_key="sk-x", model="m1")

PLAIN_REPLY = {
    "id": "1",
    "object": "chat.completion",
    "created": 0,
    "model": "m1",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
}

TOOL = {
    "name": "search",
    "description": "搜索景点",
    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
}
TOOL_AS_OPENAI = {"type": "function", "function": TOOL}


def model_for(handler):
    """让 ChatDeepSeek 用假传输层发请求:不连真实服务。"""
    return build_chat_model(CONFIG, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def model_returning(response: httpx.Response):
    return model_for(lambda request: response)


def capturing_model(config: LLMConfig = CONFIG):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=PLAIN_REPLY)

    model = build_chat_model(config, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return model, captured


def sse(*chunks: dict | str) -> httpx.Response:
    body = "".join(
        f"data: {c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks
    )
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def chunk(delta: dict, finish_reason: str | None = None) -> dict:
    return {
        "id": "1",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m1",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


async def collect(model) -> tuple[list[str], AIMessage]:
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


async def test_no_defaults_are_assumed_for_the_endpoint():
    """不提供默认值:配置什么就连什么,地址原样出现在请求里。"""
    config = LLMConfig.from_env(
        {"LLM_BASE_URL": "https://api.deepseek.com", "LLM_API_KEY": "sk-x", "LLM_MODEL": "deepseek-chat"}
    )
    model, captured = capturing_model(config)

    await model.ainvoke([HumanMessage("a")])

    (req,) = captured
    assert str(req.url) == "https://api.deepseek.com/chat/completions"
    assert json.loads(req.content)["model"] == "deepseek-chat"


def test_missing_api_key_is_an_error():
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        LLMConfig.from_env({})


def test_every_required_variable_is_reported_at_once():
    """三个变量都是必填:一次说清缺哪些,而不是改一个重启一次才发现还差另一个。"""
    with pytest.raises(ValueError) as e:
        LLMConfig.from_env({"LLM_API_KEY": "sk-x"})

    message = str(e.value)
    assert "LLM_BASE_URL" in message and "LLM_MODEL" in message
    assert "LLM_API_KEY" not in message  # 已经配了的不用提


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_value_counts_as_missing(blank):
    with pytest.raises(ValueError, match="LLM_MODEL"):
        LLMConfig.from_env({"LLM_BASE_URL": "https://api.deepseek.com", "LLM_API_KEY": "sk-x", "LLM_MODEL": blank})


def test_the_base_url_must_be_an_http_address():
    with pytest.raises(ValueError, match="http"):
        LLMConfig(base_url="api.deepseek.com", api_key="sk-x", model="m1")


def test_the_base_url_loses_its_trailing_slash():
    config = LLMConfig(base_url="https://api.deepseek.com/", api_key="sk-x", model="m1")

    assert config.base_url == "https://api.deepseek.com"


async def test_tools_and_tool_messages_are_serialized():
    model, captured = capturing_model()

    await model.bind_tools([TOOL]).ainvoke(
        [
            HumanMessage("找景点"),
            AIMessage("", tool_calls=[{"id": "c1", "name": "search", "args": {"q": "杭州"}}]),
            ToolMessage("西湖", tool_call_id="c1", name="search"),
        ]
    )

    body = json.loads(captured[0].content)
    assert body["tools"] == [TOOL_AS_OPENAI]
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
    model = model_returning(httpx.Response(200, json=PLAIN_REPLY))

    message = await model.ainvoke(USER)

    assert (message.content, message.tool_calls) == ("hi", [])
    assert message.response_metadata["finish_reason"] == "stop"


async def test_tool_call_reply_is_parsed():
    model = model_returning(
        httpx.Response(
            200,
            json={
                "id": "1",
                "object": "chat.completion",
                "created": 0,
                "model": "m1",
                "choices": [
                    {
                        "index": 0,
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
                ],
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
            chunk({"content": "你"}),
            chunk({"content": "好"}),
            chunk({}, finish_reason="stop"),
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
            chunk({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q":'}}]}),
            chunk({"tool_calls": [{"index": 0, "function": {"arguments": ' "西湖"}'}}]}),
            chunk({"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "weather", "arguments": "{}"}}]}),
            chunk({}, finish_reason="tool_calls"),
            "[DONE]",
        )
    )

    deltas, final = await collect(model)

    assert deltas == []
    assert calls_of(final) == [("c1", "search", {"q": "西湖"}), ("c2", "weather", {})]
    assert final.invalid_tool_calls == []
    assert final.response_metadata["finish_reason"] == "tool_calls"


async def test_truncated_tool_arguments_are_repaired_and_flagged_by_finish_reason():
    """实测行为:被截断的参数会被 LangChain 悄悄补齐成"看起来合法"的调用,invalid_tool_calls 是空的。

    所以 agent 不能靠 invalid_tool_calls 判断截断,只能靠 finish_reason=length(见 agent.call_model)。
    """
    model = model_returning(
        sse(
            chunk({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "search", "arguments": '{"q": "杭'}}]}),
            chunk({}, finish_reason="length"),
            "[DONE]",
        )
    )

    _, final = await collect(model)

    assert calls_of(final) == [("c1", "search", {"q": "杭"})]  # 残值,不是模型原本想给的内容
    assert final.invalid_tool_calls == []
    assert final.response_metadata["finish_reason"] == "length"


async def test_error_status_raises_the_sdk_exception():
    model = model_returning(
        httpx.Response(401, json={"error": {"message": "Incorrect API key provided", "type": "invalid_request_error"}})
    )

    with pytest.raises(openai.AuthenticationError):
        await model.ainvoke(USER)


def test_the_api_key_does_not_appear_in_repr():
    # ChatDeepSeek 用 SecretStr 存密钥
    assert "sk-x" not in repr(build_chat_model(CONFIG))


OVERFLOW_MESSAGES = [
    "This model's maximum context length is 131072 tokens. However, you requested 140000 tokens",
    "Error code: 400 - context_length_exceeded: too long",
    "tokens exceed the limit",
]


@pytest.mark.parametrize("message", OVERFLOW_MESSAGES)
def test_context_overflow_is_recognised_in_an_sdk_error(message):
    request = httpx.Request("POST", "https://example.com/v1/chat/completions")
    exc = openai.BadRequestError(
        message, response=httpx.Response(400, request=request), body={"error": {"message": message}}
    )

    assert is_context_overflow(exc)


def test_an_ordinary_400_is_not_context_overflow():
    request = httpx.Request("POST", "https://example.com/v1/chat/completions")
    exc = openai.BadRequestError(
        "Invalid parameter: temperature",
        response=httpx.Response(400, request=request),
        body={"error": {"message": "Invalid parameter: temperature"}},
    )

    assert not is_context_overflow(exc)
