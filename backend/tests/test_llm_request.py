import json

import httpx
import pytest

from app.llm import LLMConfig, Message, OpenAICompatClient, ToolSpec


def make_client(env: dict[str, str]):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}]},
        )

    client = OpenAICompatClient(
        LLMConfig.from_env(env), transport=httpx.MockTransport(handler)
    )
    return client, captured


async def test_env_config_becomes_request():
    client, captured = make_client(
        {"LLM_BASE_URL": "https://example.com/v1", "LLM_API_KEY": "sk-x", "LLM_MODEL": "m1"}
    )
    await client.complete([Message(role="user", content="你好")])

    (req,) = captured
    assert str(req.url) == "https://example.com/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer sk-x"
    body = json.loads(req.content)
    assert body["model"] == "m1"
    assert body["messages"] == [{"role": "user", "content": "你好"}]
    assert "tools" not in body
    assert not body.get("stream")


async def test_defaults_to_deepseek_and_empty_env_falls_back():
    client, captured = make_client(
        {"LLM_BASE_URL": "", "LLM_API_KEY": "sk-x", "LLM_MODEL": ""}
    )
    await client.complete([Message(role="user", content="a")])

    (req,) = captured
    assert str(req.url) == "https://api.deepseek.com/chat/completions"
    assert json.loads(req.content)["model"] == "deepseek-chat"


def test_missing_api_key_is_an_error():
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        LLMConfig.from_env({})


async def test_tools_and_tool_messages_are_serialized():
    client, captured = make_client({"LLM_API_KEY": "k"})
    tool = ToolSpec(
        name="search",
        description="搜索景点",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}},
    )
    await client.complete(
        [
            Message(role="user", content="找景点"),
            Message(
                role="assistant",
                tool_calls=[{"id": "c1", "name": "search", "arguments": {"q": "杭州"}}],
            ),
            Message(role="tool", content="西湖", tool_call_id="c1"),
        ],
        tools=[tool],
    )

    body = json.loads(captured[0].content)
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "search",
                "description": "搜索景点",
                "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
            },
        }
    ]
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
