import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .config import LLMConfig
from .types import LLMError, LLMResponse, Message, StreamEvent, TextDelta, ToolCall, ToolSpec


def _dump_args(args: dict[str, Any]) -> str:
    return json.dumps(args, ensure_ascii=False)


def _load_args(raw: str | None, tool_name: str) -> dict[str, Any]:
    if not raw:  # 无参数的工具,厂商可能返回空串
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as e:
        raise LLMError(f"工具 {tool_name} 的参数不是合法 JSON(可能被截断): {raw!r}") from e
    if not isinstance(value, dict):
        raise LLMError(f"工具 {tool_name} 的参数不是 JSON 对象: {raw!r}")
    return value


def _message_to_wire(m: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.tool_calls:
        out["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": _dump_args(c.arguments)},
            }
            for c in m.tool_calls
        ]
    if m.tool_call_id is not None:
        out["tool_call_id"] = m.tool_call_id
    return out


def _tool_to_wire(t: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": t.name,
            "description": t.description,
            "parameters": t.parameters,
        },
    }


class OpenAICompatClient:
    """OpenAI 兼容的 chat/completions 实现,仅靠 LLMConfig 切换厂商。"""

    def __init__(
        self,
        config: LLMConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._config = config
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            headers={"Authorization": f"Bearer {config.api_key}"},
            transport=transport,
            timeout=timeout,
        )

    def _body(
        self, messages: list[Message], tools: list[ToolSpec] | None, stream: bool
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._config.model,
            "messages": [_message_to_wire(m) for m in messages],
        }
        if tools:
            body["tools"] = [_tool_to_wire(t) for t in tools]
        if stream:
            body["stream"] = True
        return body

    async def complete(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> LLMResponse:
        resp = await self._http.post(
            "/chat/completions", json=self._body(messages, tools, stream=False)
        )
        resp.raise_for_status()
        payload = resp.json()
        if error := payload.get("error"):
            message = error.get("message") if isinstance(error, dict) else error
            raise LLMError(f"模型返回错误: {message}")
        choice = payload["choices"][0]
        msg = choice.get("message") or {}
        return LLMResponse(
            content=msg.get("content") or None,
            tool_calls=[
                ToolCall(
                    id=c["id"],
                    name=c["function"]["name"],
                    arguments=_load_args(
                        c["function"].get("arguments"), c["function"]["name"]
                    ),
                )
                for c in msg.get("tool_calls") or []
            ],
            finish_reason=choice.get("finish_reason"),
        )

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec] | None = None
    ) -> AsyncIterator[StreamEvent]:
        text_parts: list[str] = []
        # 工具调用以 index 分片到达,需拼接 arguments
        calls: dict[int, dict[str, str]] = {}
        finish_reason: str | None = None

        async with self._http.stream(
            "POST", "/chat/completions", json=self._body(messages, tools, stream=True)
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line.removeprefix("data:").strip()
                if data == "[DONE]":
                    break
                if not data:
                    continue
                payload = json.loads(data)
                if error := payload.get("error"):
                    message = error.get("message") if isinstance(error, dict) else error
                    raise LLMError(f"流式响应中途出错: {message}")
                choices = payload.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                delta = choice.get("delta") or {}
                if text := delta.get("content"):
                    text_parts.append(text)
                    yield TextDelta(text=text)
                for c in delta.get("tool_calls") or []:
                    key = c.get("index")
                    if key is None:
                        # 厂商未给 index:带新 id 的分片开启新调用,否则续接上一个
                        last = max(calls, default=None)
                        starts_new = last is None or (
                            c.get("id") and c["id"] != calls[last]["id"]
                        )
                        key = (last + 1 if last is not None else 0) if starts_new else last
                    slot = calls.setdefault(key, {"id": "", "name": "", "arguments": ""})
                    slot["id"] = c.get("id") or slot["id"]
                    fn = c.get("function") or {}
                    # 名字只设置一次:部分厂商每个分片都重复完整名字
                    slot["name"] = slot["name"] or fn.get("name") or ""
                    slot["arguments"] += fn.get("arguments") or ""
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

        yield LLMResponse(
            content="".join(text_parts) or None,
            tool_calls=[
                ToolCall(
                    id=s["id"],
                    name=s["name"],
                    arguments=_load_args(s["arguments"], s["name"]),
                )
                for _, s in sorted(calls.items())
            ],
            finish_reason=finish_reason,
        )

    async def aclose(self) -> None:
        await self._http.aclose()
