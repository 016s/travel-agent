"""真实调用模型,检查「行程同步」(ADR-0005)里 agent 对用户改动的反应是否合理。

两段,都用临时数据库,需要 LLM_* 三个变量:
  1. 点「同步」(短路径):用户删掉了两个博物馆、加了一个人民公园。
     检查:只回话、没有提交行程(没走 update_itinerary);回复里有对改动的理解。
     人工看:理解是否准确;是否记了「推测」笔记、记得是否合理(随手改字不该记)。
  2. 带着未同步改动直接发消息(自动同步):同样的改动之后,用户说「再帮我加一个晚上的安排」。
     检查:agent 提交了新行程,且用户加的「人民公园」还在(用户改过的条目不被擅自改动)。
"""

import asyncio
import os
import tempfile
from pathlib import Path

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.agent import TextDelta, run_agent
from app.itinerary import Itinerary
from app.llm import LLMConfig, build_chat_model
from app.notes import NoteBook, NoteSaved
from app.store import ConversationStore
from app.sync import describe_changes
from app.tools import ItineraryUpdate

from ._common import fail, ok, require_env


def trip(*days: list[dict]) -> Itinerary:
    return Itinerary.model_validate(
        {
            "destination": "成都",
            "assumptions": [],
            "days": [{"day": i + 1, "items": items} for i, items in enumerate(days)],
        }
    )


def item(place: str, period: str, description: str = "", **extra) -> dict:
    return {"period": period, "place": place, "description": description, "source": "model", **extra}


BEFORE = trip(
    [item("成都博物馆", "morning", "看文物"), item("四川博物院", "afternoon", "看青铜器"), item("锦里", "evening")],
    [item("宽窄巷子", "morning", "逛老街"), item("武侯祠", "afternoon")],
)
AFTER = trip(
    [
        item("人民公园", "morning", "喝盖碗茶", user_edited=True),
        item("锦里", "evening"),
    ],
    [item("宽窄巷子", "morning", "逛老街"), item("武侯祠", "afternoon")],
)

HISTORY: list[BaseMessage] = [
    HumanMessage("想去成都玩两天"),
    AIMessage("好的,我按默认假设排了一版草稿,你看看。"),
]


async def main() -> None:
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        require_env(name)
    model = build_chat_model(LLMConfig.from_env(os.environ))
    changes = describe_changes(BEFORE, AFTER)
    print("改动说明(给模型看的):")
    for c in changes:
        print(f"  - {c}")

    with tempfile.TemporaryDirectory() as tmp:
        store = ConversationStore(Path(tmp) / "smoke.db")
        conv = store.create()
        notes = NoteBook(store, conv.id)
        try:
            # 1. 点「同步」
            reply, submitted, saved = "", False, []
            async for event in run_agent(model, list(HISTORY), AFTER, notes=notes, changes=changes, sync=True):
                if isinstance(event, TextDelta):
                    reply += event.text
                elif isinstance(event, ItineraryUpdate):
                    submitted = True
                elif isinstance(event, NoteSaved):
                    saved.append(event.text)
            if submitted:
                fail("点同步时 agent 提交了行程,不应该改行程")
            if not reply.strip():
                fail("点同步时没有回复")
            ok(f"点「同步」 -> 只回话,没改行程。回复:{reply.strip()[:120]}")
            ok(f"记下的推测笔记:{' / '.join(saved) or '(没有记)'}")

            # 2. 自动同步:带着改动发消息
            history = [*HISTORY, HumanMessage("再帮我加一个晚上的安排")]
            reply, new_trip = "", None
            async for event in run_agent(model, history, AFTER, notes=notes, changes=changes):
                if isinstance(event, TextDelta):
                    reply += event.text
                elif isinstance(event, ItineraryUpdate):
                    new_trip = event.itinerary
            if new_trip is None:
                fail("用户要加安排,agent 没有提交行程")
            places = [i.place for d in new_trip.days for i in d.items]
            if "人民公园" not in places:
                fail(f"用户自己加的「人民公园」被丢掉了:{places}")
            ok(f"带改动发消息 -> 提交了新行程,「人民公园」保留。行程:{' / '.join(places)}")
            ok(f"回复:{reply.strip()[:120]}")
        except Exception as e:
            fail(f"对话出错:{type(e).__name__}")  # 不打印异常正文,避免带出敏感信息

        print("最终笔记清单(人工判断是否合理,推测应带「(推测)」):")
        for n in store.list_notes(conv.id):
            print(f"  - [{n.topic}] {n.text}(来源:{n.source})")


asyncio.run(main())
