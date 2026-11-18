"""agent 循环。目前没有工具:把对话交给模型,原样转发文本增量。"""

from collections.abc import AsyncIterator

from .llm import LLMClient, Message, TextDelta

SYSTEM_PROMPT = "你是一个旅游规划助手,请用中文回答用户的问题。"


async def run_agent(llm: LLMClient, history: list[Message]) -> AsyncIterator[TextDelta]:
    messages = [Message(role="system", content=SYSTEM_PROMPT), *history]
    async for event in llm.stream(messages):
        if isinstance(event, TextDelta):
            yield event
