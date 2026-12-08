"""真实调用美团旅行助手(skill),验证接口、链接提取和「不展示图片」。

需要 MEITUAN_API_KEY(美团开发者中心 developer.meituan.com 的 Token)。会发 3 次查询,每次十几秒。
只做只读查询,不订酒店、不下单。

自动判断:返回成功、有文字、有大众点评链接、结果里没有图片、Token 不出现在返回里、境外城市也不会让程序出错。
「人工看」:餐厅、酒店、门票各一段回答,看推荐是不是真的在你问的地方附近、价格里的 X 是否原样保留。
"""

import asyncio
import re

from app.meituan import MeituanError, MeituanTravel
from app.placelinks import SEARCH_URL

from ._common import fail, ok, require_env

QUESTIONS = [
    ("成都", "宽窄巷子附近有什么好吃的,给我推荐几个"),
    ("成都", "春熙路附近评分高的酒店,预算 500 以内"),
    ("成都", "成都大熊猫繁育研究基地的门票怎么买,多少钱"),
]


async def main() -> None:
    token = require_env("MEITUAN_API_KEY")
    provider = MeituanTravel(token)
    for city, question in QUESTIONS:
        try:
            result = await provider.query(city, question)
        except MeituanError as e:
            fail(f"「{question}」:{e.kind}:{e}")
        if not result.text.strip():
            fail(f"「{question}」:没有文字")
        if not result.links and "门票" not in question:  # 问门票时返回的是购票入口,没有网页版,链接会被去掉
            fail(f"「{question}」:没有提取到任何链接,拿不到「了解更多」")
        if "![" in result.text or re.search(r"\.(jpg|jpeg|png|webp)", result.text, re.IGNORECASE):
            fail(f"「{question}」:结果里还留着图片")
        if token in result.text:
            fail("Token 出现在了返回内容里")
        if "dpurl.cn" in result.text or any("dpurl.cn" in link.url for link in result.links):
            fail(f"「{question}」:还留着只会唤起 App 的 dpurl.cn 短链接")
        if not all(link.url.startswith(SEARCH_URL) for link in result.links):
            fail(f"「{question}」:有链接不是电脑上点得开的搜索链接")
        ok(f"「{question}」:{len(result.text)} 字,{len(result.links)} 个链接(都是搜索链接,电脑上点得开)")
        if result.links:
            print(f"  人工看:把这个链接粘进浏览器,应该搜到「{result.links[0].title}」的大众点评页面:\n  {result.links[0].url}")
        print("  " + result.text[:260].replace("\n", " ") + "…")
        if "X" in result.text:
            print("  价格里有 X 占位符(应原样保留):", re.findall(r"￥\S*X\S*", result.text)[:2])

    # 美团官方说不适用于海外:只确认不会让程序出错(可能有结果也可能报错),不判对错
    try:
        result = await provider.query("东京", "浅草寺附近有什么好吃的")
        print(f"东京:有 {len(result.links)} 个链接(官方说不适用海外,行程仍然只规划国内)。")
    except MeituanError as e:
        ok(f"东京:{e.kind},被如实报告而没有让程序出错")


asyncio.run(main())
