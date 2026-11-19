"""LangChain 聊天模型:OpenAI 兼容的 chat/completions,仅靠 LLMConfig 切换厂商。

厂商怪癖的处理沿用 openai_compat.py(工具调用分片可能不带 index、每片重复工具名、
参数被截断要报错、200 响应体或流里带 error 对象要报错),只是输入输出换成 LangChain 的消息类型。
LangGraph 的节点直接 `await model.ainvoke(...)`:有人以 stream_mode="messages" 监听时,
LangChain 自动改走 _astream,文字逐片流出;否则走 _agenerate。
"""

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.tool import tool_call, tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import PrivateAttr

from .config import LLMConfig
from .types import LLMError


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


def _role(m: BaseMessage) -> str:
    # 用 isinstance 而不是 m.type:AIMessageChunk.type 是 "AIMessageChunk",不是 "ai"
    if isinstance(m, SystemMessage):
        return "system"
    if isinstance(m, HumanMessage):
        return "user"
    if isinstance(m, AIMessage):
        return "assistant"
    if isinstance(m, ToolMessage):
        return "tool"
    raise TypeError(f"不支持的消息类型 {type(m).__name__}")


def message_to_wire(m: BaseMessage) -> dict[str, Any]:
    """LangChain 消息 -> OpenAI 线上格式。"""
    if not isinstance(m.content, str):
        raise TypeError(f"只支持纯文本消息,收到 {type(m.content).__name__}")
    out: dict[str, Any] = {"role": _role(m), "content": m.content}
    if isinstance(m, AIMessage) and m.tool_calls:
        out["content"] = m.content or None  # 只有工具调用、没有文字时发 null
        out["tool_calls"] = [
            {
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"], "arguments": json.dumps(c["args"], ensure_ascii=False)},
            }
            for c in m.tool_calls
        ]
    if isinstance(m, ToolMessage):
        out["tool_call_id"] = m.tool_call_id
    return out


class OpenAICompatChatModel(BaseChatModel):
    model: str  # 唯一的公开字段:会进 repr 和回调元数据,不含密钥
    # 带密钥的 httpx 客户端放私有属性:不进 repr、不参与序列化和校验
    _http: httpx.AsyncClient = PrivateAttr()

    def __init__(
        self,
        config: LLMConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(model=config.model)
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            headers={"Authorization": f"Bearer {config.api_key}"},
            transport=transport,
            timeout=timeout,
        )

    @property
    def _llm_type(self) -> str:
        return "openai-compat"

    def bind_tools(
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any
    ) -> Runnable[Any, AIMessage]:
        """工具转成 OpenAI 格式后绑进调用参数,_agenerate/_astream 在 kwargs["tools"] 里收到。"""
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def _body(self, messages: list[BaseMessage], stream: bool, kwargs: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [message_to_wire(m) for m in messages],
        }
        if tools := kwargs.get("tools"):
            body["tools"] = tools
        if stream:
            body["stream"] = True
        return body

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        # 抽象方法,不实现就无法实例化;本项目只走异步
        raise NotImplementedError("OpenAICompatChatModel 只支持异步调用(ainvoke/astream)")

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        resp = await self._http.post("/chat/completions", json=self._body(messages, False, kwargs))
        resp.raise_for_status()
        payload = resp.json()
        if error := payload.get("error"):
            message = error.get("message") if isinstance(error, dict) else error
            raise LLMError(f"模型返回错误: {message}")
        choice = payload["choices"][0]
        msg = choice.get("message") or {}
        calls = [
            tool_call(
                name=c["function"]["name"],
                args=_load_args(c["function"].get("arguments"), c["function"]["name"]),
                id=c["id"],
            )
            for c in msg.get("tool_calls") or []
        ]
        message = AIMessage(
            content=msg.get("content") or "",
            tool_calls=calls,
            response_metadata={"finish_reason": choice.get("finish_reason"), "model_name": self.model},
        )
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        """文字逐片产出;工具调用自己攒完、严格校验后,在最后一片里一次给出。

        不要在这里调 run_manager.on_llm_new_token:基类拿到每一片后自己会调。
        """
        # 工具调用以 index 分片到达,需拼接 arguments
        calls: dict[int, dict[str, str]] = {}
        finish_reason: str | None = None

        async with self._http.stream(
            "POST", "/chat/completions", json=self._body(messages, True, kwargs)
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
                    yield ChatGenerationChunk(message=AIMessageChunk(content=text))
                for c in delta.get("tool_calls") or []:
                    key = c.get("index")
                    if key is None:
                        # 厂商未给 index:带新 id 的分片开启新调用,否则续接上一个
                        last = max(calls, default=None)
                        starts_new = last is None or (c.get("id") and c["id"] != calls[last]["id"])
                        key = (last + 1 if last is not None else 0) if starts_new else last
                    slot = calls.setdefault(key, {"id": "", "name": "", "arguments": ""})
                    slot["id"] = c.get("id") or slot["id"]
                    fn = c.get("function") or {}
                    # 名字只设置一次:部分厂商每个分片都重复完整名字
                    slot["name"] = slot["name"] or fn.get("name") or ""
                    slot["arguments"] += fn.get("arguments") or ""
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

        # 收尾片:完整的工具调用 + 元数据。参数先用 json.loads 严格校验(截断就抛 LLMError),
        # 再重新序列化成合法 JSON 交给 LangChain;否则它会用 parse_partial_json 把截断的参数"修好"
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="",
                tool_call_chunks=[
                    tool_call_chunk(
                        name=s["name"],
                        args=json.dumps(_load_args(s["arguments"], s["name"]), ensure_ascii=False),
                        id=s["id"],
                        index=i,
                    )
                    for i, (_, s) in enumerate(sorted(calls.items()))
                ],
                # 元数据只放在这一片:每片都放的话,相加时字符串会被拼接("stopstop")
                response_metadata={"finish_reason": finish_reason, "model_name": self.model},
                chunk_position="last",
            )
        )

    async def aclose(self) -> None:
        await self._http.aclose()
