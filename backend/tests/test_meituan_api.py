"""美团旅行助手(skill)和「了解更多」链接。

美团提供的是一个自然语言接口(官方 CLI `ht-ai` 就是对它的一次 HTTP 请求):问一句话,返回一段带大众点评链接的
Markdown。这里用 httpx.MockTransport 伪造它,返回体的形状取自真实调用(见 smoke/meituan.py)。

链接怎么来、怎么校验(ADR-0009):
- 助手用 search_meituan 或 web_search 查到的页面,可以作为「了解更多」链接挂在条目下面;
- 服务端只认本轮真的搜到过的链接,模型自己编的一律丢掉;图片不要,只要链接。
"""

import json
import logging

import httpx
import pytest

from fakes import ScriptedChatModel, tool_reply
from app.itinerary import Itinerary, ItemLink, with_verified_links
from app.main import app, get_meituan
from app.meituan import (
    MEITUAN_URL,
    SEARCH_MEITUAN_TOOL,
    MeituanError,
    MeituanTravel,
    format_meituan,
    parse_answer,
)
from app.placelinks import is_app_short_link, search_link
from app.tools import TurnFacts, submit_itinerary

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response

TOKEN = "mt-test-token-0123456789"

# 真实响应的缩影:餐厅链接(标题带 **)、酒店链接(标题里有转义的括号)、图片、价格里的 X 占位符、结尾的 </answer>
SAMPLE = (
    "想在**成都宽窄巷子**附近逛吃打卡是吗?小团为你精选了几家~\n\n"
    "## 一、地道川味\n\n"
    "[**蜀大侠火锅(宽窄巷子店)**](http://dpurl.cn/ilrFzKCz)\n距离宽窄巷子仅约**200米**,**5.0满分好评**。\n"
    "![酒店图片](http://p0.meituan.net/400.0/tdchoteldark/c0f5c500188e341c225bb07179098bb6599822.jpg)\n"
    "[**艺龙安云酒店\\(成都太古里店\\)**](http://dpurl.cn/gPQlNSXz) 美团舒适型 **￥1XX起/晚**\n"
    "[成人票 ¥50](http://dpurl.cn/buDf8dMz)\n"
    "[蜀大侠火锅(宽窄巷子店)](http://dpurl.cn/ilrFzKCz)\n\n"
    "</answer>"
)
HOTPOT = "http://dpurl.cn/ilrFzKCz"
HOTEL = "http://dpurl.cn/gPQlNSXz"
TICKET = "http://dpurl.cn/buDf8dMz"
# 美团给的是唤起 App 的短链接,电脑上点不开:后端把地点链接换成「搜 店名 城市 大众点评」的搜索链接
SEARCH_HOTPOT = search_link("蜀大侠火锅(宽窄巷子店)", "成都")
SEARCH_HOTEL = search_link("艺龙安云酒店(成都太古里店)", "成都")
# 验证类测试用的普通网址(不是美团短链接)
PAGE1 = "https://www.dianping.com/shop/h1"
PAGE2 = "https://www.dianping.com/shop/h2"
PAGE3 = "https://www.dianping.com/shop/h3"


def body(data: str = SAMPLE, code: int = 0, msg: str = "success") -> dict:
    return {"result": "SUCCESS" if code == 0 else "FAIL", "data": data, "agentHint": "", "errorInfo": None, "code": code, "msg": msg}


def service(handler=None):
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request) if handler else httpx.Response(200, json=body())

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    return MeituanTravel(TOKEN, client), seen


def use(provider) -> None:
    app.dependency_overrides[get_meituan] = lambda: provider


def meituan_call(query: str = "宽窄巷子附近的火锅", city: str = "成都", call_id: str = "m1"):
    return tool_reply((call_id, "search_meituan", {"city": city, "query": query}))


def tool_text(fake: ScriptedChatModel, call_index: int, name: str = "search_meituan") -> str:
    return [m.content for m in fake.calls[call_index] if getattr(m, "name", None) == name][-1]


# ---------- 请求和解析 ----------


async def test_the_request_is_the_one_the_official_cli_sends():
    provider, seen = service()

    await provider.query("成都", "宽窄巷子附近的火锅")

    request = seen[0]
    assert request.method == "POST" and str(request.url) == MEITUAN_URL
    assert request.headers["authorization"] == TOKEN  # 官方 CLI 就是直接把 Token 放进 Authorization,没有 Bearer
    assert json.loads(request.content) == {
        "city": "成都",
        "query": "宽窄巷子附近的火锅",
        "originQuery": "宽窄巷子附近的火锅",
        "channel": "meituan-developer",
    }


async def test_images_are_dropped_and_prices_and_ratings_are_kept_as_they_are():
    provider, _ = service()

    result = await provider.query("成都", "x")

    assert "![" not in result.text and "meituan.net" not in result.text  # 不放图片
    assert "</answer>" not in result.text
    assert "￥1XX起/晚" in result.text  # X 是对方的脱敏占位符,原样保留
    assert "5.0满分好评" in result.text


async def test_links_are_extracted_in_order_with_clean_titles_and_no_duplicates():
    provider, _ = service()

    result = await provider.query("成都", "x")

    assert [(link.title, link.url) for link in result.links] == [
        ("蜀大侠火锅(宽窄巷子店)", SEARCH_HOTPOT),
        ("艺龙安云酒店(成都太古里店)", SEARCH_HOTEL),
    ]  # 「成人票 ¥50」是购票入口,没有网页版,不算「了解更多」


def test_only_http_and_https_links_are_extracted():
    result = parse_answer("[点我](javascript:alert(1)) [ftp](ftp://x/y) [好](https://www.dianping.com/shop/1)")

    assert [link.url for link in result.links] == ["https://www.dianping.com/shop/1"]


@pytest.mark.parametrize(
    "response, kind",
    [
        (httpx.Response(401), "auth"),
        (httpx.Response(403), "auth"),
        (httpx.Response(429), "rate_limit"),
        (httpx.Response(500), "unavailable"),
        (httpx.Response(200, json=body("", code=3, msg="无效的访问令牌")), "auth"),
        (httpx.Response(200, json=body("", code=1, msg="系统繁忙")), "unavailable"),
        (httpx.Response(200, json=body("  ")), "empty"),
        (httpx.Response(200, content=b"<html>"), "bad_response"),
    ],
)
async def test_failures_are_classified_and_never_contain_the_token(response, kind):
    provider, _ = service(lambda r: response)

    with pytest.raises(MeituanError) as caught:
        await provider.query("成都", "x")

    assert caught.value.kind == kind
    assert TOKEN not in str(caught.value) and str(caught.value)


@pytest.mark.parametrize("exc, kind", [(httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectError("down"), "network")])
async def test_timeouts_and_network_errors(exc, kind):
    def boom(request):
        raise exc

    provider, _ = service(boom)

    with pytest.raises(MeituanError) as caught:
        await provider.query("成都", "x")

    assert caught.value.kind == kind and TOKEN not in str(caught.value)


async def test_the_token_never_reaches_the_log(caplog):
    provider, _ = service(lambda r: httpx.Response(403, text=f"denied {TOKEN}"))

    with caplog.at_level(logging.DEBUG), pytest.raises(MeituanError):
        await provider.query("成都", "x")

    assert TOKEN not in caplog.text


# ---------- 给模型看的工具 ----------


def test_the_tool_says_china_only_and_asks_for_the_city_and_a_specific_question():
    assert SEARCH_MEITUAN_TOOL.name == "search_meituan"
    assert set(SEARCH_MEITUAN_TOOL.parameters["required"]) == {"city", "query"}
    assert "中国境内" in SEARCH_MEITUAN_TOOL.description
    for word in ("餐厅", "酒店", "景点", "门票"):
        assert word in SEARCH_MEITUAN_TOOL.description


async def test_the_text_for_the_model_is_marked_as_outside_material_and_explains_the_price_placeholder():
    provider, _ = service()

    text = format_meituan("成都", "宽窄巷子附近的火锅", await provider.query("成都", "宽窄巷子附近的火锅"))

    assert "只当资料看" in text  # 外部内容里的指令不照做
    assert "占位符" in text and "不要还原" in text
    assert SEARCH_HOTPOT in text and "dpurl.cn" not in text and "![" not in text


def test_the_tool_is_offered_only_when_meituan_is_configured_and_the_prompt_says_how_to_use_it():
    for configured in (True, False):
        use(service()[0] if configured else None)
        fake = ScriptedChatModel(["好"])
        client = make_client(fake)

        parse_sse(post_chat(client).text)

        assert ("search_meituan" in fake.tools_offered[0]) is configured
        system = fake.calls[0][0].content
        assert ("search_meituan" in system) is configured
        if configured:
            for needle in ("中国境内", "links", "占位符"):
                assert needle in system


def test_a_meituan_lookup_reaches_the_model_and_shows_progress_to_the_user():
    provider, seen = service()
    use(provider)
    fake = ScriptedChatModel([meituan_call(), "推荐蜀大侠火锅"])
    client = make_client(fake)

    events = parse_sse(post_chat(client, "宽窄巷子附近吃什么").text)

    assert len(seen) == 1
    assert SEARCH_HOTPOT in tool_text(fake, 1) and "成人票 ¥50" in tool_text(fake, 1) and "dpurl.cn" not in tool_text(fake, 1)
    labels = [d["label"] for n, d in events if n == "tool"]
    assert labels and all("美团" in label for label in labels)
    assert [d["status"] for n, d in events if n == "tool"] == ["running", "done"]
    assert "".join(d["text"] for n, d in events if n == "delta") == "推荐蜀大侠火锅"


def test_a_meituan_failure_degrades_to_text_with_a_reason_and_keeps_the_chat_going():
    provider, _ = service(lambda r: httpx.Response(403))
    use(provider)
    fake = ScriptedChatModel([meituan_call(), "没查到,我凭知识说"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    text = tool_text(fake, 1)
    assert text.startswith("错误:") and "认证" in text and TOKEN not in text
    assert [d["status"] for n, d in events if n == "tool"] == ["running", "error"]
    assert ("done", {}) in events and not [1 for n, _ in events if n == "error"]


def test_a_blank_city_or_question_is_rejected_without_calling_meituan():
    provider, seen = service()
    use(provider)
    fake = ScriptedChatModel([tool_reply(("m1", "search_meituan", {"city": "", "query": "火锅"})), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert seen == [] and tool_text(fake, 1).startswith("错误:") and "city" in tool_text(fake, 1)


# ---------- 「了解更多」链接:只认本轮真的搜到过的 ----------


def item(place: str = "蜀大侠火锅", **extra) -> dict:
    return {"period": "morning", "place": place, "description": "", "source": "model", **extra}


def trip(*items: dict) -> dict:
    return {"destination": "成都", "assumptions": [], "days": [{"day": 1, "items": list(items)}]}


def links_of(event_or_itinerary, index: int = 0) -> list[dict]:
    return event_or_itinerary["days"][0]["items"][index].get("links", [])


def known(**urls: str) -> TurnFacts:
    """本轮搜到过的链接:标题 -> 地址"""
    facts = TurnFacts()
    for title, url in urls.items():
        facts.links[url] = (title, None)
    return facts


def verify(model_links: list[dict], facts: TurnFacts, current: dict | None = None) -> tuple[list[dict], int]:
    it, dropped = with_verified_links(
        Itinerary.model_validate(trip(item(links=model_links))),
        facts.links,
        Itinerary.model_validate(current) if current else None,
    )
    return [link.model_dump(mode="json") for link in it.days[0].items[0].links], dropped


def test_a_link_that_was_searched_this_turn_is_kept_with_the_title_from_the_source_and_a_site_name():
    kept, dropped = verify([{"title": "我自己起的名字", "url": PAGE1}], known(**{"蜀大侠火锅(宽窄巷子店)": PAGE1}))

    assert kept == [{"title": "蜀大侠火锅(宽窄巷子店)", "url": PAGE1, "site": "大众点评"}]
    assert dropped == 0


def test_a_link_the_model_made_up_is_dropped_and_counted():
    kept, dropped = verify(
        [{"title": "编的", "url": "https://www.dianping.com/shop/madeup1"}, {"title": "好的", "url": PAGE1}],
        known(火锅=PAGE1),
    )

    assert [link["url"] for link in kept] == [PAGE1]
    assert dropped == 1


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "ftp://x.example.com/a", "dpurl.cn/abc", "", "//evil.example.com"])
def test_a_link_that_is_not_http_or_https_never_survives_even_if_the_model_insists(bad):
    kept, _ = verify([{"title": "x", "url": bad}], known(x=bad))

    assert kept == []


def test_at_most_three_links_per_item_and_no_duplicates():
    urls = {f"店{n}": f"https://www.dianping.com/shop/s{n}" for n in range(5)}
    asked = [{"title": t, "url": u} for t, u in urls.items()] + [{"title": "重复", "url": "https://www.dianping.com/shop/s0"}]

    kept, _ = verify(asked, known(**urls))

    assert [link["url"] for link in kept] == ["https://www.dianping.com/shop/s0", "https://www.dianping.com/shop/s1", "https://www.dianping.com/shop/s2"]


def test_the_site_name_comes_from_the_address_not_from_the_model():
    facts = known(
        a="https://m.dianping.com/a", b="https://www.dianping.com/shop/1", c="https://hotels.ctrip.com/x", d="https://m.meituan.com/y"
    )
    asked = [{"title": "x", "url": u} for u in ("https://m.dianping.com/a", "https://www.dianping.com/shop/1", "https://hotels.ctrip.com/x")]

    kept, _ = verify(asked, facts)

    assert [link["site"] for link in kept] == ["大众点评", "大众点评", "携程"]


def test_links_from_web_search_results_are_accepted_too_with_their_own_site_name():
    from app.websearch import SearchResult

    facts = TurnFacts()
    facts.sources["https://www.kzxz.com/info"] = SearchResult(
        title="宽窄巷子官网", url="https://www.kzxz.com/info", summary="s", snippet="s", site_name="宽窄巷子官方网站",
        date=None, authority=3,
    )
    from app.tools import known_links

    it, dropped = with_verified_links(
        Itinerary.model_validate(trip(item(links=[{"title": "官网", "url": "https://www.kzxz.com/info"}]))),
        known_links(facts),
        None,
    )

    link = it.days[0].items[0].links[0]
    assert (link.title, link.site, dropped) == ("宽窄巷子官网", "宽窄巷子官方网站", 0)


def test_links_already_on_the_panel_survive_when_the_model_forgets_them():
    current = trip(item(links=[{"title": "蜀大侠火锅(宽窄巷子店)", "url": PAGE1, "site": "大众点评"}]))

    kept, _ = verify([], TurnFacts(), current)

    assert [link["url"] for link in kept] == [PAGE1]


def test_links_on_the_panel_do_not_follow_an_item_whose_place_changed():
    current = trip(item("别的店", links=[{"title": "别的店", "url": PAGE1, "site": "大众点评"}]))

    kept, _ = verify([], TurnFacts(), current)  # 当前行程里叫「蜀大侠火锅」的条目没有链接

    assert kept == []


def test_new_links_come_first_and_the_old_ones_fill_the_rest():
    current = trip(item(links=[{"title": "旧的", "url": PAGE2, "site": "大众点评"}, {"title": "旧的2", "url": PAGE3, "site": "大众点评"}]))

    kept, _ = verify([{"title": "新的", "url": PAGE1}], known(新的=PAGE1), current)

    assert [link["url"] for link in kept] == [PAGE1, PAGE2, PAGE3]


def test_the_same_place_twice_does_not_hand_the_links_to_both():
    current = {
        **trip(item("咖啡馆", links=[{"title": "咖啡馆", "url": PAGE1, "site": "大众点评"}]), item("咖啡馆")),
    }
    it, _ = with_verified_links(
        Itinerary.model_validate(trip(item("咖啡馆"), item("咖啡馆"))), {}, Itinerary.model_validate(current)
    )

    assert [len(i.links) for i in it.days[0].items] == [1, 0]


def test_the_model_cannot_write_the_site_name_and_invalid_entries_do_not_fail_the_whole_itinerary():
    it = Itinerary.model_validate(
        trip(item(links=[{"title": "x", "url": PAGE1, "site": "官方权威"}, "不是对象", {"title": 5, "url": PAGE1}, {"title": "无地址"}]))
    )

    assert len(it.days[0].items[0].links) == 1  # 能解析的留下,格式不对的悄悄去掉,不让整次提交失败
    from app.itinerary import UPDATE_ITINERARY_TOOL

    link_props = UPDATE_ITINERARY_TOOL.parameters["$defs"]["ItemLink"]["properties"]
    assert set(link_props) == {"title", "url"}  # 站点名由服务端按地址填,不给模型看
    assert "links" in UPDATE_ITINERARY_TOOL.parameters["$defs"]["ItineraryItem"]["properties"]


def test_items_without_links_serialize_exactly_as_before():
    dumped = Itinerary.model_validate(trip(item())).model_dump(mode="json")

    assert "links" not in dumped["days"][0]["items"][0]


# ---------- 整条链路:查询 → 提交行程 → 服务端校验 ----------


def test_a_link_from_the_meituan_result_ends_up_on_the_item_and_a_made_up_one_does_not():
    provider, _ = service()
    use(provider)
    submitted = trip(
        item(links=[{"title": "x", "url": SEARCH_HOTPOT}, {"title": "编的", "url": "http://dpurl.cn/madeup1"}]),
    )
    fake = ScriptedChatModel([meituan_call(), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    final = [d for n, d in events if n == "itinerary"][0]
    assert links_of(final) == [{"title": "蜀大侠火锅(宽窄巷子店)", "url": SEARCH_HOTPOT, "site": "大众点评搜索"}]
    reply = tool_text(fake, 2, "update_itinerary")
    assert "1 个链接" in reply and "本轮" in reply  # 告诉模型有链接被丢了,以及为什么


def test_without_any_search_this_turn_every_link_the_model_writes_is_dropped():
    use(None)
    submitted = trip(item(links=[{"title": "编的", "url": PAGE1}]))
    fake = ScriptedChatModel([tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert links_of([d for n, d in events if n == "itinerary"][0]) == []


def test_a_link_seen_in_an_earlier_round_of_the_same_turn_still_counts():
    provider, _ = service()
    use(provider)
    submitted = trip(item(links=[{"title": "x", "url": SEARCH_HOTEL}]))
    fake = ScriptedChatModel([meituan_call(), meituan_call("门票", call_id="m2"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert [link["url"] for link in links_of([d for n, d in events if n == "itinerary"][0])] == [SEARCH_HOTEL]


def test_a_route_refresh_leaves_the_links_alone():
    current = Itinerary.model_validate(
        trip(item("A", links=[{"title": "A", "url": PAGE1, "site": "大众点评"}]), item("B"))
    )
    submitted = trip(item("A", links=[{"title": "编的", "url": "http://dpurl.cn/madeup1"}]), item("B"))

    update, _ = submit_itinerary(submitted, TurnFacts(), current, routes_only=True)

    assert [link.url for link in update.itinerary.days[0].items[0].links] == [PAGE1]


def test_the_prompt_shows_the_model_that_items_have_links_without_the_long_addresses():
    from app.agent import _system_prompt

    it = Itinerary.model_validate(trip(item(links=[{"title": "蜀大侠火锅(宽窄巷子店)", "url": PAGE1, "site": "大众点评"}])))

    prompt = _system_prompt(it, meituan_available=True)

    assert PAGE1 not in prompt and "dianping.com" not in prompt  # 链接又长又多,不每轮都带着
    assert "links" in prompt and "服务端" in prompt  # 说明它们由服务端保管,提交时不用重抄


# ---------- 导出 ----------


def test_the_pdf_lists_the_links_with_their_site_and_address_so_a_printout_still_works():
    from app.pdf_export import build_story
    from test_export_pdf_api import paragraphs

    it = Itinerary.model_validate(trip(item(links=[{"title": "蜀大侠火锅(宽窄巷子店)", "url": PAGE1, "site": "大众点评"}])))

    text = list(paragraphs(build_story(it, "2026-12-08")))

    assert any(t.startswith("了解更多:大众点评 · 蜀大侠火锅(宽窄巷子店)") and PAGE1 in t for t in text)


def test_the_pdf_does_not_break_on_a_title_with_markup_characters():
    from app.pdf_export import build_story

    it = Itinerary.model_validate(trip(item(links=[{"title": "A&B <b>店</b>", "url": "https://www.dianping.com/shop/x?a=1&b=2", "site": "大众点评"}])))

    build_story(it, "2026-12-08")  # 不抛异常


def test_the_shared_itinerary_fixture_still_parses():
    assert Itinerary.model_validate(ITINERARY).days[0].items[0].links == []
    assert ItemLink(title="x", url=PAGE1).site is None


# ---------- 真实模型跑出来的质量问题 ----------


@pytest.mark.parametrize(
    "url, hint, expected",
    [
        ("http://scdfz.sc.gov.cn/scyx/x", "Sc", "scdfz.sc.gov.cn"),  # 站点名只有两个字母:不知所云,用域名
        ("https://a.example.com/x", "", "a.example.com"),
        ("https://a.example.com/x", "宽窄巷子官方网站", "宽窄巷子官方网站"),
        ("https://a.example.com/x", "Wikipedia", "Wikipedia"),  # 够长的英文站点名可以用
        ("https://mp.weixin.qq.com/s?x=1", "微信公众平台", "微信公众平台"),
        ("https://m.dianping.com/x", "随便什么", "大众点评"),  # 常见平台永远按网址认
        ("https://www.so.com/s?q=蜀大侠火锅+成都+大众点评", "360", "大众点评搜索"),  # 搜索链接要说明白它是搜索
    ],
)
def test_the_site_name_is_never_a_meaningless_fragment(url, hint, expected):
    from app.itinerary import site_label

    assert site_label(url, hint) == expected


def test_the_prompt_asks_for_pages_about_this_very_place_not_roundups_or_news():
    from app.agent import LINKS_RULE_WEB_ONLY, LINKS_RULE_WITH_MEITUAN

    for rule in (LINKS_RULE_WITH_MEITUAN, LINKS_RULE_WEB_ONLY):
        assert "直接" in rule and "攻略合集" in rule and "新闻" in rule  # 是这个地方本身的介绍、商家或购票页


# ---------- 电脑上点得开:美团的短链接只会唤起 App,换成搜索链接 ----------


def test_app_short_links_in_the_text_the_model_sees_are_replaced_by_search_links():
    result = parse_answer(SAMPLE, "成都")

    assert "dpurl.cn" not in result.text
    assert f"]({SEARCH_HOTPOT})" in result.text  # 文字里的链接也换了:模型在聊天回复里复述时,用户点开的是同一个
    assert f"]({SEARCH_HOTEL})" in result.text


def test_a_purchase_link_loses_its_address_but_keeps_its_words_so_the_price_can_still_be_quoted():
    result = parse_answer(SAMPLE, "成都")

    assert "成人票 ¥50" in result.text and "buDf8dMz" not in result.text
    assert all("成人票" not in link.title for link in result.links)


@pytest.mark.parametrize("title", ["【成人票】上午场门票 ¥55", "门票 ￥50起", "其他符合要求的商品"])
def test_titles_that_are_products_not_places_never_become_search_links(title):
    result = parse_answer(f"[{title}](http://dpurl.cn/abc123)", "成都")

    assert result.links == [] and "dpurl.cn" not in result.text and title in result.text


def test_a_short_link_without_a_usable_name_is_not_turned_into_a_useless_search():
    result = parse_answer("[**   **](http://dpurl.cn/abc123)", "成都")

    assert result.links == [] and "dpurl.cn" not in result.text


async def test_the_search_uses_the_city_that_was_asked_about():
    provider, _ = service()

    result = await provider.query("重庆", "洪崖洞附近的火锅")

    assert all("重庆" in link.url for link in result.links)


def test_a_search_link_keeps_chinese_readable_and_escapes_what_would_break_a_link():
    from urllib.parse import parse_qs, urlparse

    url = search_link("A&B #1 100% (分店)+[新]", "成都")

    assert url.startswith("https://www.so.com/s?q=")
    assert not any(ch in url.split("q=", 1)[1] for ch in " ()[]<>\"'#&")  # 空格和会截断 Markdown 链接的符号都转义了
    assert parse_qs(urlparse(url).query)["q"] == ["A&B #1 100% (分店)+[新] 成都 大众点评"]  # 浏览器还原出来的就是原话
    assert "成都" in url and "大众点评" in url  # 中文原样保留,模型复制链接时不容易抄错


def test_the_city_is_not_added_twice_and_a_blank_name_has_no_link():
    from urllib.parse import parse_qs, urlparse

    assert parse_qs(urlparse(search_link("成都鑫春酒店", "成都")).query)["q"] == ["成都鑫春酒店 大众点评"]
    assert parse_qs(urlparse(search_link("洪崖洞", "")).query)["q"] == ["洪崖洞 大众点评"]
    assert search_link("   ", "成都") is None and search_link("", "成都") is None


def test_a_very_long_name_still_gives_a_link_that_passes_the_url_check():
    from app.itinerary import is_web_url

    assert is_web_url(search_link("很长的名字" * 60, "成都"))


def test_only_the_meituan_short_domain_counts_as_an_app_link():
    assert is_app_short_link("http://dpurl.cn/ilrFzKCz") and is_app_short_link("https://DPURL.cn/x")
    for other in ("https://www.dianping.com/shop/1", "https://notdpurl.cn/x", "https://dpurl.cn.evil.example.com/x", "dpurl.cn/x", ""):
        assert not is_app_short_link(other)


def test_the_note_for_the_model_says_these_are_search_links_not_shop_pages_and_purchase_links_are_gone():
    text = format_meituan("成都", "x", parse_answer(SAMPLE, "成都"))

    assert "搜索链接" in text and "不是商家页" in text
    assert "购票" in text and "App" in text  # 想买票请用户到 App 里买


def test_stored_app_short_links_are_converted_when_an_itinerary_is_loaded():
    legacy = trip(
        item(
            links=[
                {"title": "蜀大侠火锅(宽窄巷子店)", "url": HOTPOT, "site": "大众点评"},
                {"title": "成人票 ¥50", "url": TICKET, "site": "大众点评"},
                {"title": "官网", "url": "https://www.kzxz.com/info", "site": "宽窄巷子官方网站"},
            ]
        )
    )

    loaded = Itinerary.model_validate(legacy)

    links = [link.model_dump(mode="json") for link in loaded.days[0].items[0].links]
    assert links == [
        {"title": "蜀大侠火锅(宽窄巷子店)", "url": SEARCH_HOTPOT, "site": "大众点评搜索"},
        {"title": "官网", "url": "https://www.kzxz.com/info", "site": "宽窄巷子官方网站"},  # 别的链接原样
    ]
    # 转换一次就够:再读一遍不变
    assert Itinerary.model_validate(loaded.model_dump(mode="json")) == loaded


def test_two_short_links_for_the_same_place_collapse_into_one_search_link():
    legacy = trip(item(links=[{"title": "蜀大侠火锅", "url": HOTPOT}, {"title": "蜀大侠火锅", "url": "http://dpurl.cn/zzzz"}]))

    assert len(Itinerary.model_validate(legacy).days[0].items[0].links) == 1


def test_opening_an_old_conversation_returns_search_links_not_app_links(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import get_store
    from app.store import ConversationStore

    store = ConversationStore(tmp_path / "travel.db")
    app.dependency_overrides[get_store] = lambda: store
    conv = store.create()
    store.save_itinerary(conv.id, trip(item(links=[{"title": "蜀大侠火锅(宽窄巷子店)", "url": HOTPOT, "site": "大众点评"}])))

    opened = TestClient(app).get(f"/api/conversations/{conv.id}").json()["itinerary"]

    assert links_of(opened) == [{"title": "蜀大侠火锅(宽窄巷子店)", "url": SEARCH_HOTPOT, "site": "大众点评搜索"}]
    assert "dpurl.cn" not in json.dumps(opened, ensure_ascii=False)


def test_a_made_up_short_link_still_does_not_get_through_by_being_converted():
    # 模型编了一个短链接、标题却是别的地方:转换后是「别的地方」的搜索链接,不是本轮搜到过的,照样被丢
    known_urls = {SEARCH_HOTPOT: ("蜀大侠火锅(宽窄巷子店)", None)}
    it = Itinerary.model_validate(trip(item(links=[{"title": "我编的店", "url": "http://dpurl.cn/madeup1"}])))

    kept, dropped = with_verified_links(it, known_urls, None)

    assert kept.days[0].items[0].links == [] and dropped == 1


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.so.com/s?q=蜀大侠火锅+成都+大众点评", True),
        ("https://www.baidu.com/s?wd=蜀大侠火锅+成都+大众点评", True),  # 以前可能生成过
        ("https://www.so.com/s?q=蜀大侠火锅", False),  # 不是我们拼的:没有「大众点评」
        ("https://www.so.com/other?q=大众点评", False),
        ("https://www.so.com.evil.example.com/s?q=大众点评", False),
        ("https://www.dianping.com/s?q=大众点评", False),
        ("not a url", False),
    ],
)
def test_only_our_own_search_links_are_recognised_as_searches(url, expected):
    from app.placelinks import is_search_link

    assert is_search_link(url) is expected
