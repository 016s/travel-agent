"""真实调用模型,验证 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 配置可用。"""

import asyncio
import os

from langchain_core.messages import HumanMessage

from app.llm import LLMConfig, build_chat_model

from ._common import fail, ok, require_env


async def main() -> None:
    # 三个变量都是必填(没有默认值),缺哪个就跳过并说明,而不是抛异常
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        require_env(name)
    model = build_chat_model(LLMConfig.from_env(os.environ))
    try:
        text = ""
        async for chunk in model.astream([HumanMessage("用一句话介绍成都")]):
            if isinstance(chunk.content, str):
                text += chunk.content
    except Exception as e:
        fail(f"模型调用出错:{type(e).__name__}")  # 不打印异常正文,避免带出敏感信息
    if not text.strip():
        fail("模型没有返回文字")
    ok(f"模型返回:{text.strip()[:60]}")


asyncio.run(main())
