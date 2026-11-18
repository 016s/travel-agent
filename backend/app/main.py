import json
import os
from collections.abc import AsyncIterator
from typing import Literal

import httpx
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .agent import run_agent
from .llm import LLMClient, LLMConfig, LLMError, Message, OpenAICompatClient

app = FastAPI(title="旅游规划 Agent")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def get_llm_client() -> LLMClient:
    return OpenAICompatClient(LLMConfig.from_env(os.environ))


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/chat")
async def chat(req: ChatRequest, llm: LLMClient = Depends(get_llm_client)) -> StreamingResponse:
    history = [Message(role=m.role, content=m.content) for m in req.messages]

    async def events() -> AsyncIterator[str]:
        try:
            async for delta in run_agent(llm, history):
                yield sse("delta", {"text": delta.text})
        except (LLMError, httpx.HTTPError) as e:
            yield sse("error", {"message": str(e) or "模型调用失败"})
            return
        yield sse("done", {})

    return StreamingResponse(events(), media_type="text/event-stream")
