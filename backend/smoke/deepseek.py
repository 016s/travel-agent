"""真实调用模型,验证 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 配置可用。"""

import asyncio
import os

from langchain_core.messages import HumanMessage

from app.llm import LLMConfig, OpenAICompatChatModel

from ._common import fail, ok, require_env


async def main() -> None:
    require_env("LLM_API_KEY")
    model = OpenAICompatChatModel(LLMConfig.from_env(os.environ))
    try:
        text = ""
        async for chunk in model.astream([HumanMessage("用一句话介绍成都")]):
            if isinstance(chunk.content, str):
                text += chunk.content
    except Exception as e:
        fail(f"模型调用出错:{type(e).__name__}")  # 不打印异常正文,避免带出敏感信息
    finally:
        await model.aclose()
    if not text.strip():
        fail("模型没有返回文字")
    ok(f"模型返回:{text.strip()[:60]}")


asyncio.run(main())
