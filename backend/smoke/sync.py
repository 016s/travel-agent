"""真实调用模型,检查「行程同步」(ADR-0005)里 agent 对用户改动的反应是否合理。

两段,都用临时数据库,需要 LLM_* 三个变量:
  1. 点「同步」(短路径):用户删掉了两个博物馆、加了一个人民公园。
     检查:只回话、没有提交行程(没走 update_itinerary);回复里有对改动的理解。
     人工看:理解是否准确;是否记了「推测」笔记、记得是否合理(随手改字不该记)。
  2. 带着未同步改动直接发消息(自动同步):同样的改动之后,用户说「再帮我加一个晚上的安排」。
     检查:agent 提交了新行程,且用户加的「人民公园」还在(用户改过的条目不被擅自改动)。
  3. 点「同步」且换了地点、路程待更新(需要 TENCENT_MAP_KEY,没配就跳过这一段):
     检查:模型请求了刷新、真的查了腾讯地图、提交了更新后的行程,「人民公园」仍标用户改过。
     人工看:更新后的路程是否合理,「待更新」是否已清除。
"""

import asyncio
import os
import tempfile
from pathlib import Path

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.agent import TextDelta, run_agent
from app.itinerary import Itinerary, item_pairs, leg_state
from app.llm import LLMConfig, build_chat_model
from app.maps import TencentMapProvider
from app.notes import NoteBook, NoteSaved
from app.store import ConversationStore
from app.sync import describe_changes
from app.tools import ItineraryUpdate, ToolActivity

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
    return {"period": period, "place": place, "description": description, "source": "model", **extra}  # extra 可覆盖 source


def leg(origin: str, destination: str, mode: str, minutes: int) -> dict:
    """路程挂在起点条目上:从 origin 到当天的下一个条目 destination。"""
    return {"from_place": origin, "to_place": destination, "mode": mode, "minutes": minutes}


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

# 路程场景:助手知道的是 宽窄巷子 -> 武侯祠 -> 锦里;用户把武侯祠换成了人民公园,
# 两段路程(宽窄巷子 → 武侯祠、武侯祠 → 锦里)和现在的前后条目都对不上了
ROUTES_KNOWN = trip(
    [
        item("宽窄巷子", "morning", source="map", travel=leg("宽窄巷子", "武侯祠", "地铁", 25)),
        item("武侯祠", "afternoon", source="map", travel=leg("武侯祠", "锦里", "步行", 10)),
        item("锦里", "evening", source="map"),
    ]
)
ROUTES_EDITED = trip(
    [
        item("宽窄巷子", "morning", source="map", travel=leg("宽窄巷子", "武侯祠", "地铁", 25)),
        item("人民公园", "afternoon", source="map", travel=leg("武侯祠", "锦里", "步行", 10), user_edited=True),
        item("锦里", "evening", source="map"),
    ]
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

            # 3. 点「同步」且改动影响了路程:模型应当请求刷新,查腾讯地图后提交更新的路程(需要 TENCENT_MAP_KEY)
            if not os.environ.get("TENCENT_MAP_KEY", "").strip():
                print("跳过:未配置 TENCENT_MAP_KEY,不检查刷新路程。")
            else:
                maps = TencentMapProvider(
                    os.environ["TENCENT_MAP_KEY"].strip(),
                    secret_key=os.environ.get("TENCENT_MAP_SK", "").strip() or None,
                )
                changes = describe_changes(ROUTES_KNOWN, ROUTES_EDITED)
                print("刷新路程场景的改动说明:")
                for c in changes:
                    print(f"  - {c}")
                reply, lookups, new_trip = "", [], None
                async for event in run_agent(
                    model, list(HISTORY), ROUTES_EDITED, maps=maps, notes=notes, changes=changes, sync=True
                ):
                    if isinstance(event, TextDelta):
                        reply += event.text
                    elif isinstance(event, ToolActivity) and event.status == "running":
                        lookups.append(event.label)
                    elif isinstance(event, ItineraryUpdate):
                        new_trip = event.itinerary
                if not lookups:
                    fail("换了地点、路程肯定不准了,但模型没有请求刷新(没有任何路线查询)。回复:" + reply.strip()[:100])
                ok(f"点「同步」 -> 模型请求了刷新,查询了 {len(lookups)} 次:{' / '.join(lookups)}")
                if new_trip is None:
                    fail("查询之后没有提交更新后的行程")
                items = [i for d in new_trip.days for i in d.items]
                pairs = [(i, n) for d in new_trip.days for i, n in item_pairs(d)]
                no_longer_fit = [i.place for i, n in pairs if leg_state(i, n) == "broken"]
                park = next((i for i in items if i.place == "人民公园"), None)
                if park is None or not park.user_edited:
                    fail("用户改过的「人民公园」丢了或不再标用户改过")
                ok(
                    "更新后的路程(起点 → 终点):"
                    + " / ".join(
                        f"{i.place}→{i.travel.to_place}:{i.travel.mode or '-'} {i.travel.minutes or '-'}分钟"
                        for i in items
                        if i.travel
                    )
                )
                ok(f"仍然对不上的路程(起点条目):{no_longer_fit or '没有'}")
        except Exception as e:
            fail(f"对话出错:{type(e).__name__}")  # 不打印异常正文,避免带出敏感信息

        print("最终笔记清单(人工判断是否合理,推测应带「(推测)」):")
        for n in store.list_notes(conv.id):
            print(f"  - [{n.topic}] {n.text}(来源:{n.source})")


asyncio.run(main())
