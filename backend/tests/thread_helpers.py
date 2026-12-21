"""测试辅助:往会话的 checkpoint 线程里预置历史消息(模拟之前的对话)。"""

import asyncio

from langchain_core.messages import AIMessage, HumanMessage

from app import main as main_module


def seed_messages(store, conv_id: str, messages: list[dict]) -> None:
    manager = main_module._manager_for(store)
    converted = [
        HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"])
        for m in messages
    ]
    asyncio.run(
        manager.graph.aupdate_state(
            {"configurable": {"thread_id": conv_id}}, {"messages": converted}
        )
    )
