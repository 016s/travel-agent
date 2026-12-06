"""真实调用模型,看 save_note 在典型对话里是否被正确调用(ADR-0005 的偏好笔记)。

三段对话各自检查一件事,最后打印笔记清单,方便人工判断记得对不对:
  1. 用户明说了偏好 -> 应当调用 save_note
  2. 用户只是在问问题、没有说偏好 -> 不应当调用
  3. 用户改了主意 -> 同一件事上新笔记覆盖旧的(靠模型给同一个 topic,模型可能不稳,以人工判断为准)

用临时数据库,不碰 backend/data 里的真实会话。需要 LLM_* 三个变量。
"""

import asyncio
import os
import tempfile
from pathlib import Path

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.agent import run_agent
from app.llm import LLMConfig, build_chat_model
from app.notes import NoteBook, NoteSaved
from app.store import ConversationStore

from ._common import fail, ok, require_env


async def turn(model, notes: NoteBook, history: list[BaseMessage], text: str) -> list[str]:
    """跑一轮对话,返回这一轮里 save_note 记下的笔记原文;回复追加进 history。"""
    history.append(HumanMessage(text))
    saved: list[str] = []
    reply = ""
    async for event in run_agent(model, history, notes=notes):
        if isinstance(event, NoteSaved):
            saved.append(event.text)
        elif hasattr(event, "text"):
            reply += event.text
    history.append(AIMessage(reply))
    return saved


async def main() -> None:
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        require_env(name)
    model = build_chat_model(LLMConfig.from_env(os.environ))

    with tempfile.TemporaryDirectory() as tmp:
        store = ConversationStore(Path(tmp) / "smoke.db")
        conv = store.create()
        notes = NoteBook(store, conv.id)
        history: list[BaseMessage] = []
        try:
            saved = await turn(model, notes, history, "我想带我妈去成都玩三天,她腿脚不太好,我自己不吃辣。")
            if not saved:
                fail("明说了偏好,但模型没有调用 save_note")
            ok(f"明说偏好 -> 记下 {len(saved)} 条:{' / '.join(saved)}")

            saved = await turn(model, notes, history, "成都的茶馆一般几点关门?")
            if saved:
                fail(f"只是提问,模型却记了笔记:{' / '.join(saved)}")
            ok("只是提问 -> 没有记笔记")

            saved = await turn(model, notes, history, "我想了想,微辣的我其实也能吃。")
            ok(f"改主意 -> 本轮记下:{' / '.join(saved) or '(没有记)'}")
        except Exception as e:
            fail(f"对话出错:{type(e).__name__}")  # 不打印异常正文,避免带出敏感信息

        print("最终笔记清单(人工判断是否合理,同一件事应当只剩一条):")
        for n in store.list_notes(conv.id):
            print(f"  - [{n.topic}] {n.text}(来源:{n.source})")


asyncio.run(main())
