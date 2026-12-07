"""真实调用联网搜索和模型,检查 #24 的两件事:来源可信、没来源就写「未确认」。

三段,需要 LLM_* 三个变量(搜索用同一个地址和 Key):
  1. 搜索接口本身:搜一个有官网的景点,看返回的字段、官方判定、去重后的结果。
     人工看:官方来源(.gov.cn、名单里的官网)是否排在前面,摘要是否真的回答了开放时间。
  2. 模型带着搜索提交行程:用户问「成都博物馆」的开放时间和门票。
     检查:每条 fact 要么有搜到过的链接(服务端填了查询日期),要么是「未确认」;没有编造的来源。
  3. 没有联网搜索时:同样的问题,模型不能写具体时间,facts 里只能是「未确认」。
  4. 找不到时:问一家查不到的(虚构的)小茶馆。检查:模型换说法多搜了几次、没有编造、
     回复里提醒用户自己核实。人工看:搜索词是否真的换了思路,回复是否如实说了没查到。
"""

import asyncio
import os

from langchain_core.messages import HumanMessage

from app.agent import TextDelta, run_agent
from app.llm import LLMConfig, build_chat_model
from app.tools import ItineraryUpdate, ToolActivity
from app.websearch import DeepSeekSearch, is_official, search_official_first

from ._common import fail, ok, require_env

ASK_UNKNOWN = "我想去成都一家叫「云栖听雨轩」的小茶馆坐一下午,帮我排一个只有它的下午行程,要写清楚开放时间和门票。"
ASK = "我想去成都博物馆玩半天,帮我排一个只有这一个景点的一天行程,不用查天气,要写清楚开放时间和门票。"


async def main() -> None:
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        require_env(name)
    config = LLMConfig.from_env(os.environ)
    model = build_chat_model(config)
    search = DeepSeekSearch(config.base_url, config.api_key)

    try:
        # 1. 搜索接口本身
        results = await search_official_first(search, "成都博物馆 开放时间 门票")
        if not results:
            fail("搜不到任何结果")
        ok(f"搜索返回 {len(results)} 条,其中官方 {sum(is_official(r.url) for r in results)} 条")
        for r in results[:4]:
            print(f"  - {'【官方】' if is_official(r.url) else '      '}{r.site_name or '-'} | {r.date or '日期未知'} | {r.url[:70]}")

        # 2. 模型带着搜索
        reply, searches, trip = "", [], None
        async for event in run_agent(model, [HumanMessage(ASK)], web_search=search):
            if isinstance(event, TextDelta):
                reply += event.text
            elif isinstance(event, ToolActivity) and event.status == "running" and "搜索" in event.label:
                searches.append(event.label)
            elif isinstance(event, ItineraryUpdate):
                trip = event.itinerary
        if trip is None:
            fail("模型没有提交行程")
        facts = [(i.place, f) for d in trip.days for i in d.items for f in i.facts]
        if not searches:
            fail("用户问了开放时间和门票,模型却没有联网搜索")
        ok(f"模型联网搜索了 {len(searches)} 次:{' / '.join(searches)}")
        if not facts:
            fail("模型没有在条目里写任何现实信息(facts)")
        bad = [f for _, f in facts if not (f.unconfirmed or (f.url and f.checked_on))]
        if bad:
            fail(f"有现实信息既没有来源也没标未确认:{bad[0]}")
        for place, f in facts:
            tag = "未确认" if f.unconfirmed else f"{'官方' if f.official else '非官方'} {f.site_name} {f.url[:50]}(页面 {f.page_date or '?'},查询 {f.checked_on})"
            print(f"  - {place} | {f.kind}: {f.text[:40]} | {tag}")
        ok(f"{len(facts)} 条现实信息,每条都有搜到过的来源或标了未确认")

        # 3. 没有联网搜索
        trip = None
        async for event in run_agent(model, [HumanMessage(ASK)], web_search=None):
            if isinstance(event, ItineraryUpdate):
                trip = event.itinerary
        if trip is None:
            fail("没有联网搜索时,模型没有提交行程")
        concrete = [f for d in trip.days for i in d.items for f in i.facts if not f.unconfirmed]
        if concrete:
            fail(f"没有联网搜索,却写了没有来源的具体信息:{concrete[0].text}")
        ok("没有联网搜索时,所有现实信息都是「未确认」(或没有写)")

        # 4. 找不到时的表现:一家查不到的(虚构的)小店
        reply, searches, reads, trip = "", [], [], None
        async for event in run_agent(model, [HumanMessage(ASK_UNKNOWN)], web_search=search):
            if isinstance(event, TextDelta):
                reply += event.text
            elif isinstance(event, ToolActivity) and event.status == "running":
                if "搜索" in event.label:
                    searches.append(event.label)
                elif "读取网页" in event.label:
                    reads.append(event.label)
            elif isinstance(event, ItineraryUpdate):
                trip = event.itinerary
        facts = [f for d in (trip.days if trip else []) for i in d.items for f in i.facts]
        ok(f"找不到的场景:模型搜索了 {len(searches)} 次、读取原文 {len(reads)} 次")
        for q in searches:
            print(f"  - {q}")
        fabricated = [f for f in facts if not f.unconfirmed and not (f.url and f.checked_on)]
        if fabricated:
            fail(f"查不到的小店,却写了没有来源的信息:{fabricated[0].text}")
        unconfirmed = [f for f in facts if f.unconfirmed]
        confirmed = [f for f in facts if not f.unconfirmed]
        ok(f"现实信息:{len(unconfirmed)} 条未确认,{len(confirmed)} 条带来源")
        if confirmed:
            print("  注意:一个虚构的店居然搜到了来源,人工看看是不是搜到了别的店:")
            for f in confirmed:
                print(f"  - {f.text[:40]} | {f.site_name} {f.url[:60]}")
        if len(searches) < 2:
            fail("第一次没搜到,模型没有换说法再搜")
        if unconfirmed and not any(w in reply for w in ("核实", "确认", "官网", "电话", "公众号")):
            fail("有未确认的信息,回复里却没有提醒用户自己核实")
        ok("没有编造,回复里提醒了用户核实")
        print("  回复结尾:", " ".join(reply.strip()[-200:].split()))
    except Exception as e:
        fail(f"出错:{type(e).__name__}")  # 不打印异常正文,避免带出敏感信息


asyncio.run(main())
