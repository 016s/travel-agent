import json
import os
from collections.abc import AsyncIterator
from typing import Literal

import logging
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .itinerary import Itinerary
from .agent import ItineraryUpdate, run_agent
from .llm import LLMClient, LLMConfig, LLMError, Message, OpenAICompatClient

logger = logging.getLogger(__name__)

# 按文件位置定位 backend/.env,不依赖启动时的工作目录;已存在的环境变量优先
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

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
    try:
        config = LLMConfig.from_env(os.environ)
    except ValueError as e:
        raise HTTPException(status_code=503, detail=f"模型未配置:{e}") from e
    return OpenAICompatClient(config)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1)
    itinerary: Itinerary | None = None  # 面板上当前的行程,供模型在其基础上修改


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/chat")
async def chat(req: ChatRequest, llm: LLMClient = Depends(get_llm_client)) -> StreamingResponse:
    history = [Message(role=m.role, content=m.content) for m in req.messages]

    async def events() -> AsyncIterator[str]:
        try:
            async for event in run_agent(llm, history, req.itinerary):
                if isinstance(event, ItineraryUpdate):
                    yield sse("itinerary", event.itinerary.model_dump(mode="json"))
                else:
                    yield sse("delta", {"text": event.text})
        except LLMError as e:
            yield sse("error", {"message": str(e) or "模型返回了无法解析的内容"})
            return
        except Exception:
            # 不把上游细节(URL、响应体等)暴露给客户端,只记日志
            logger.exception("聊天流中途失败")
            yield sse("error", {"message": "模型调用失败,请稍后重试"})
            return
        yield sse("done", {})

    return StreamingResponse(events(), media_type="text/event-stream")
