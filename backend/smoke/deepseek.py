"""真实调用模型,验证 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 配置可用。"""

import asyncio
import os

from app.llm import LLMConfig, Message, OpenAICompatClient, TextDelta

from ._common import fail, ok, require_env


async def main() -> None:
    require_env("LLM_API_KEY")
    client = OpenAICompatClient(LLMConfig.from_env(os.environ))
    try:
        text = ""
        async for event in client.stream([Message(role="user", content="用一句话介绍成都")], None):
            if isinstance(event, TextDelta):
                text += event.text
    except Exception as e:
        fail(f"模型调用出错:{type(e).__name__}")  # 不打印异常正文,避免带出敏感信息
    finally:
        await client.aclose()
    if not text.strip():
        fail("模型没有返回文字")
    ok(f"模型返回:{text.strip()[:60]}")


asyncio.run(main())
