"""来源链接的匹配:模型转抄链接时少了一个 #1、末尾斜杠、写成 http 都算同一个页面,
但换了页面(路径或 ?id= 不同)、没搜到过的链接仍然不认,一律「未确认」。

起因(真实复现):Search 接口返回的链接末尾带 #1(或 #7#28#7),模型复制时常常丢掉它,
严格相等比较就把所有来源都判成「不是本轮搜到的」,条目下面全是「未确认」。
"""

import logging

from fakes import ScriptedChatModel
from app.websearch import clean_result_url, find_source, link_key

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response
from test_web_search_api import (
    PAGE_URL,
    fact,
    fetch_call,
    hit,
    result_text,
    search_call,
    search_service,
    service,
    submitted_facts,
    tool_result,
    trip_with,
    use,
)

SEARCHED = "https://www.kzxz.com/info?id=7"


# ---------- 单元:清理和比较 ----------


def test_the_serial_marker_the_search_api_appends_is_removed_from_result_links():
    assert clean_result_url("https://a.gov.cn/x.html#1") == "https://a.gov.cn/x.html"
    assert clean_result_url("https://a.gov.cn/x.pdf#7#28#7") == "https://a.gov.cn/x.pdf"
    assert clean_result_url("https://a.gov.cn/x?id=1#1") == "https://a.gov.cn/x?id=1"
    # 只去掉末尾的数字序号:页面自己的锚点(#section)不动
    assert clean_result_url("https://a.gov.cn/x#section") == "https://a.gov.cn/x#section"
    assert clean_result_url("https://a.gov.cn/x") == "https://a.gov.cn/x"


def test_link_key_ignores_scheme_case_www_slash_and_fragment_but_keeps_path_and_query():
    base = link_key("https://www.kzxz.com/info?id=7")
    for same in (
        "http://www.kzxz.com/info?id=7",
        "https://kzxz.com/info?id=7",
        "HTTPS://WWW.KZXZ.COM/info?id=7",
        "https://www.kzxz.com/info/?id=7",
        "https://www.kzxz.com/info?id=7#1",
        "  https://www.kzxz.com/info?id=7  ",
    ):
        assert link_key(same) == base, same
    for different in (
        "https://www.kzxz.com/info?id=8",  # 同一个路径、不同的页面(政府网站常见)
        "https://www.kzxz.com/info",
        "https://www.kzxz.com/other?id=7",
        "https://other.com/info?id=7",
    ):
        assert link_key(different) != base, different


def test_find_source_returns_the_original_link_and_never_matches_an_unsearched_page():
    known = {SEARCHED: "A"}
    assert find_source(known, SEARCHED) == (SEARCHED, "A")
    assert find_source(known, "http://kzxz.com/info/?id=7#1") == (SEARCHED, "A")
    assert find_source(known, "https://www.kzxz.com/info?id=8") is None
    assert find_source(known, "") is None
    assert find_source({}, SEARCHED) is None


# ---------- 提交行程时 ----------


def submit_with(url: str | None, searched: str = SEARCHED, extra_search_hits=()):
    search, _ = search_service([("宽窄巷子", [hit(searched), *extra_search_hits])])
    use(search)
    submitted = trip_with(fact("opening_hours", "每日 8:00-22:00", url))
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)
    return fake, parse_sse(post_chat(client).text)


def test_a_link_the_model_copied_without_the_serial_marker_still_gets_its_source():
    fake, events = submit_with(SEARCHED, searched=SEARCHED + "#1")  # 接口返回带 #1,模型复制时丢了

    [f] = submitted_facts(events)
    assert not f.get("unconfirmed")
    assert f["url"] == SEARCHED  # 条目上存的是干净的链接
    assert f["checked_on"]  # 查询日期由服务端填,说明走了「有来源」这条路


def test_the_model_shown_link_has_no_serial_marker_so_there_is_nothing_to_drop():
    fake, _ = submit_with(SEARCHED, searched=SEARCHED + "#1")

    assert SEARCHED in result_text(fake, 1) and "#1" not in result_text(fake, 1)


def test_harmless_spelling_differences_in_the_link_are_accepted():
    for written in (
        "http://www.kzxz.com/info?id=7",
        "https://kzxz.com/info?id=7",
        "https://www.kzxz.com/info/?id=7",
        "https://www.kzxz.com/info?id=7#1",
        "https://www.kzxz.com/info",  # 漏掉查询,本轮搜到的链接里只有这一个路径
    ):
        _, events = submit_with(written)
        [f] = submitted_facts(events)
        assert not f.get("unconfirmed"), written
        assert f["url"] == SEARCHED, written


def test_a_different_page_on_the_same_site_is_still_not_accepted():
    for written in (
        "https://www.kzxz.com/info?id=8",  # 只差一个参数,是另一个页面
        "https://www.kzxz.com/other?id=7",
        "https://www.kzxz.com/info2",
    ):
        _, events = submit_with(written)
        [f] = submitted_facts(events)
        assert f["unconfirmed"] is True, written
        assert "url" not in f, written


def test_the_wrong_page_does_not_borrow_the_source_of_another_searched_page():
    other = "https://www.kzxz.com/info?id=9"
    _, events = submit_with(other, extra_search_hits=[hit(other, site_name="别的站")])
    [f] = submitted_facts(events)
    assert f["url"] == other and f["site_name"] == "别的站"  # 各用各的结果,不串


# ---------- 读网页和「了解更多」链接也一样 ----------


def test_fetch_page_accepts_the_link_without_the_serial_marker_and_reads_the_real_page():
    search, _, fetched = service([("成都", [hit(PAGE_URL + "#1")])], {PAGE_URL: {"title": "须知", "content": "每日 9:00 开放"}})
    use(search)
    # 模型写的是带 #1 的原样链接,也可能是不带的变体:两种都读得到同一个页面
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), fetch_call(PAGE_URL + "/"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    # 抓取用的是搜索结果里干净的原始链接,不是模型写的变体
    assert [f["body"]["url"] for f in fetched] == [PAGE_URL]
    assert "每日 9:00 开放" in tool_result(fake, 2, "fetch_page")


def test_a_learn_more_link_the_model_copied_a_little_differently_is_kept_with_the_real_address():
    search, _ = search_service([("宽窄巷子", [hit(SEARCHED + "#1", "宽窄巷子官网")])])
    use(search)
    item = {**ITINERARY["days"][0]["items"][0], "links": [{"title": "随便写的标题", "url": "http://kzxz.com/info/?id=7"}]}
    submitted = {**ITINERARY, "days": [{**ITINERARY["days"][0], "items": [item]}]}
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    update = [d for n, d in events if n == "itinerary"][-1]
    [link] = update["days"][0]["items"][0]["links"]
    assert link["url"] == SEARCHED and link["title"] == "宽窄巷子官网"  # 标题和地址都是搜索结果里的


def test_a_learn_more_link_that_was_never_searched_is_still_dropped():
    search, _ = search_service([("宽窄巷子", [hit(SEARCHED)])])
    use(search)
    item = {**ITINERARY["days"][0]["items"][0], "links": [{"title": "x", "url": "https://evil.example.com/pay"}]}
    submitted = {**ITINERARY, "days": [{**ITINERARY["days"][0], "items": [item]}]}
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    update = [d for n, d in events if n == "itinerary"][-1]
    assert update["days"][0]["items"][0].get("links", []) == []


# ---------- 没拿到来源时:告诉模型,也留下日志 ----------


def submit_result_text(fake: ScriptedChatModel) -> str:
    return tool_result(fake, 2, "update_itinerary")


def test_the_model_is_told_which_facts_lost_their_source_and_why():
    fake, events = submit_with("https://made-up.example.com/x")

    text = submit_result_text(fake)
    assert "1 条现实信息没有有效来源" in text and "未确认" in text
    assert "开放时间" in text and "不是本轮 web_search 返回过的页面" in text
    assert "原样复制" in text  # 告诉它怎么改


def test_a_fact_with_no_link_at_all_is_reported_as_missing_the_link():
    fake, _ = submit_with(None)

    assert "没有写 url" in submit_result_text(fake)


def test_nothing_is_said_when_every_fact_got_its_source():
    fake, _ = submit_with(SEARCHED)

    assert "没有有效来源" not in submit_result_text(fake)


def test_a_fact_the_model_itself_wrote_as_unconfirmed_is_not_reported_as_lost():
    search, _ = search_service([("宽窄巷子", [hit(SEARCHED)])])
    use(search)
    submitted = trip_with(fact("opening_hours", "未确认"))
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert "没有有效来源" not in submit_result_text(fake)


def test_lost_sources_are_logged_without_keys_so_unconfirmed_facts_can_be_traced(caplog):
    with caplog.at_level(logging.INFO, logger="app.tools"):
        submit_with("https://made-up.example.com/x")

    lines = [r.getMessage() for r in caplog.records if "没有有效来源" in r.getMessage()]
    assert len(lines) == 1 and "opening_hours" in lines[0] and "test-key" not in lines[0]


# ---------- 提示词 ----------


def test_the_prompt_tells_the_model_to_copy_links_verbatim_and_keep_hours_and_prices_out_of_the_description():
    from app.agent import WEB_SEARCH_RULE

    assert "原样复制" in WEB_SEARCH_RULE and "不要截断" in WEB_SEARCH_RULE
    assert "只写在 facts 里" in WEB_SEARCH_RULE and "不要在 description 里重复" in WEB_SEARCH_RULE


# ---------- 漏掉网站的随机查询参数 ----------

RANDOM_PARAM = "https://www.shhuangpu.gov.cn/zt/007021/20260930/31a8.html?WxUg5ztDmi=1793010254638"


def test_a_link_missing_only_the_sites_random_query_is_accepted_when_the_path_is_unique():
    assert find_source({RANDOM_PARAM: "A"}, "https://www.shhuangpu.gov.cn/zt/007021/20260930/31a8.html") == (RANDOM_PARAM, "A")


def test_a_link_missing_its_query_is_not_guessed_when_several_pages_share_the_path():
    known = {
        "https://x.gov.cn/CMP/news_view.ac?id=aaa": "A",
        "https://x.gov.cn/CMP/news_view.ac?id=bbb": "B",
    }
    assert find_source(known, "https://x.gov.cn/CMP/news_view.ac") is None  # 猜不出是哪一篇
    assert find_source(known, "https://x.gov.cn/CMP/news_view.ac?id=ccc") is None  # 抄错了一位的 id 不认


def test_a_garbled_id_is_rejected_and_the_model_is_told_so_it_can_resubmit_with_the_right_link():
    real = "https://cmp.whlyj.sh.gov.cn/CMP/news_view.ac?id=b02d8bc0f56d4f15827bd50b87989437"
    garbled = real[:-1] + "0"  # 抄长链接时写错最后一位
    search, _ = search_service([("宽窄巷子", [hit(real)])])
    use(search)
    wrong = trip_with(fact("ticket_price", "30 元", garbled))
    right = trip_with(fact("ticket_price", "30 元", real))
    fake = ScriptedChatModel([search_call("宽窄巷子 门票"), tool_call_response(wrong, "u1"), tool_call_response(right, "u2"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert "没有有效来源" in tool_result(fake, 2, "update_itinerary")  # 第一次提交后模型被告知
    [f] = submitted_facts(events)  # 最后一次提交的是正确链接
    assert not f.get("unconfirmed") and f["url"] == real
    assert any(n == "delta" for n, _ in events)  # 纠错之后仍然有最后的文字回复


def test_the_repair_round_does_not_cost_anything_when_nothing_needs_repair():
    from app.agent import MAX_LOOKUP_ROUNDS, MAX_TOOL_ROUNDS

    assert MAX_TOOL_ROUNDS == MAX_LOOKUP_ROUNDS + 3
    fake, _ = submit_with(SEARCHED)
    assert len(fake.calls) == 3  # 搜索、提交、回复:没有多出来的模型调用


def test_the_prompt_says_where_facts_go_which_places_need_them_and_what_to_do_when_the_user_asks():
    from app.agent import WEB_SEARCH_RULE as rule
    from app.itinerary import Itinerary, ItineraryItem

    for idea in ("只有一个正确的位置", "博物馆", "不需要查的", "不要写进 description", "删掉", "不要只在回复文字里回答",
                 "重新搜索", "逐个条目检查", "免费", "预约"):
        assert idea in rule, idea
    schema = Itinerary.model_json_schema()
    item = schema["$defs"]["ItineraryItem"]["properties"]
    assert "不要写开放时间" in item["description"]["description"]
    assert "不要写进 description" in item["facts"]["description"]


# ---------- 来源页面必须讲这个地点 ----------


def mismatch_run(page: dict | None, summary_names_place: bool = False, title: str = "2025年度社区生活圈优秀案例网络投票", summary: str | None = None):
    """摘要里没有地名的搜索结果 + 服务端读到的页面原文(page 为 None 表示读不到)。返回 (事件, 假模型, 抓取记录)。"""
    url = "https://www.shbsq.gov.cn/notice/1"
    other = hit(url, title, summary or ("宽窄巷子 10:00-18:00" if summary_names_place else "来源:规划宝山 投票时间 10:00-18:00"))
    search, _, fetched = service([("宽窄巷子", [other])], {url: page} if page else {})
    use(search)
    submitted = trip_with(fact("opening_hours", "每日 10:00-18:00", url))
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)
    return parse_sse(post_chat(client).text), fake, fetched


def test_a_page_that_the_server_read_and_that_is_about_another_place_is_not_a_source_for_this_one():
    # 真实出现过:给「上海城市规划展示馆」挂了一篇社区活动投票的通知。链接是本轮搜到的,但讲的不是它
    events, fake, fetched = mismatch_run({"title": "投票", "content": "规划宝山 2025年度社区生活圈优秀案例网络投票,投票时间 10:00-18:00"})

    [f] = submitted_facts(events)
    assert f["unconfirmed"] is True and "url" not in f and f["text"] == "未确认"  # 编的时间也不保留
    assert len(fetched) == 1  # 摘要里没有地名,服务端自己把页面读了一遍才下的结论
    told = tool_result(fake, 2, "update_itinerary")
    assert "这个页面讲的不是这个地点" in told and "宽窄巷子" in told and "提交完整的行程" in told


def test_a_page_that_names_the_place_in_its_text_is_accepted_even_if_the_summary_does_not():
    events, _, fetched = mismatch_run({"title": "须知", "content": "宽窄巷子景区参观须知:每日 10:00-18:00"})

    [f] = submitted_facts(events)
    assert not f.get("unconfirmed") and f["url"] == "https://www.shbsq.gov.cn/notice/1"
    assert len(fetched) == 1


def test_a_page_that_cannot_be_read_is_not_rejected_because_nothing_proves_it_is_wrong():
    events, _, fetched = mismatch_run(None)  # 抓取接口 404

    [f] = submitted_facts(events)
    assert not f.get("unconfirmed")
    assert len(fetched) == 1


def test_a_summary_that_already_names_the_place_needs_no_extra_read():
    events, _, fetched = mismatch_run(None, summary_names_place=True)

    [f] = submitted_facts(events)
    assert not f.get("unconfirmed")
    assert fetched == []


def test_an_english_page_is_not_rejected_for_lacking_the_chinese_name():
    events, _, _ = mismatch_run({"title": "Shanghai Museum East", "content": "Opening hours 9:00-17:00"}, title="Shanghai Museum East Branch", summary="Open 9:00-17:00 Tuesday to Sunday")

    [f] = submitted_facts(events)
    assert not f.get("unconfirmed")


def test_place_name_matching_handles_brackets_spacing_and_separators():
    from app.websearch import mentions_place, place_names

    assert place_names("上海博物馆(东馆)") == ["上海博物馆东馆", "上海博物馆"]
    assert mentions_place("上海博物馆(东馆)", "上海博物馆东馆 参观须知")
    assert mentions_place("上海博物馆(东馆)", "上海博物馆 开放时间")  # 同一家馆的页面算
    assert mentions_place("龙美术馆(西岸馆)", "龙 美术馆 西岸馆")  # 空白不影响
    assert mentions_place("外滩·南京路", "外滩南京路步行街")
    assert not mentions_place("上海城市规划展示馆", "2025年度上海“15分钟社区生活圈”优秀案例", "来源:规划宝山")
    assert mentions_place("A", "随便什么页面")  # 名字太短认不出来,不拦
    assert mentions_place("", "随便什么页面")


def test_the_prompt_asks_for_a_source_that_is_about_the_place_itself():
    from app.agent import WEB_SEARCH_RULE

    assert "直接讲这个地点的页面" in WEB_SEARCH_RULE and "不要拿别的景点" in WEB_SEARCH_RULE
