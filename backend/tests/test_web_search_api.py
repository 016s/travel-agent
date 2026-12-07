"""联网搜索(#24):web_search 工具、来源校验、「未确认」。

搜索用 httpx.MockTransport 伪造 DeepSeek 的 Search 接口(响应字段照 search.md),
模型用假模型。搜索接口本身的行为靠冒烟脚本人工看。
"""

import json

import httpx

from fakes import ScriptedChatModel, tool_reply
from app.main import app, get_web_search
from app.websearch import DeepSeekSearch

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response


def hit(url: str, title: str = "标题", summary: str = "开放时间 8:00-18:00", date: str | None = "2026-03-10T16:00:00+00:00",
        authority: int = 3, site_name: str | None = "某网站", rerank: float = 2.0) -> dict:
    return {
        "rerank_score": rerank,
        "title": title,
        "url": url,
        "snippet": summary[:20],
        "summary": summary,
        "content": "",
        "site_name": site_name,
        "site_icon": None,
        "date": date,
        "authority": authority,
    }


def search_service(by_query: list[tuple[str, list[dict]]]):
    """按 query 里出现的关键字返回结果;记录每次请求。"""
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({"headers": dict(request.headers), "body": body, "url": str(request.url)})
        for needle, results in by_query:
            if needle in body["query"]:
                return httpx.Response(200, json={"results": results})
        return httpx.Response(200, json={"results": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return DeepSeekSearch("https://api.deepseek.com", "test-key", client), seen


def use(search) -> None:
    app.dependency_overrides[get_web_search] = lambda: search


def search_call(query: str, call_id: str = "s1"):
    return tool_reply((call_id, "web_search", {"query": query}))


def result_text(fake: ScriptedChatModel, call_index: int) -> str:
    """第 call_index 次调用模型时,最后一条工具结果的文字。"""
    return [m.content for m in fake.calls[call_index] if getattr(m, "name", None) == "web_search"][-1]


def test_the_search_tool_returns_summary_link_and_date_but_not_the_page_text():
    search, seen = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info", "宽窄巷子官网", "每日 8:00-22:00 开放")])])
    use(search)
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), "好的"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    text = result_text(fake, 1)
    assert "https://www.kzxz.com/info" in text and "每日 8:00-22:00 开放" in text
    assert "2026-03-11" in text  # 页面日期(2026-03-10 16:00 UTC = 中国 3 月 11 日)
    assert seen[0]["body"].get("need_content") in (None, False)  # 不要网页正文,只要摘要
    assert seen[0]["headers"]["authorization"] == "Bearer test-key"
    assert seen[0]["url"] == "https://api.deepseek.com/v1/tools/search"


# ---------- 条目上的事实(facts)与来源校验 ----------


def fact(kind: str, text: str, url: str | None = None, **extra) -> dict:
    data = {"kind": kind, "text": text}
    if url:
        data["url"] = url
    return {**data, **extra}


def trip_with(*facts: dict) -> dict:
    item = {**ITINERARY["days"][0]["items"][0], "facts": list(facts)}
    return {**ITINERARY, "days": [{**ITINERARY["days"][0], "items": [item]}]}


def submitted_facts(events) -> list[dict]:
    update = [d for n, d in events if n == "itinerary"][-1]
    return update["days"][0]["items"][0].get("facts", [])


def test_a_fact_whose_link_was_searched_this_turn_keeps_its_source_and_gets_the_query_date():
    from datetime import date

    search, _ = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info", "宽窄巷子官网", site_name="宽窄巷子官网")])])
    use(search)
    submitted = trip_with(fact("opening_hours", "每日 8:00-22:00", "https://www.kzxz.com/info"))
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["text"] == "每日 8:00-22:00"
    assert f["url"] == "https://www.kzxz.com/info"
    assert f["site_name"] == "宽窄巷子官网"
    assert f["page_date"] == "2026-03-11"  # 页面日期:服务端按搜索结果填(中国时区)
    assert f["checked_on"] == date.today().isoformat()  # 查询日期:服务端填
    assert "unconfirmed" not in f or f["unconfirmed"] is False


def test_a_fact_with_a_link_the_model_made_up_becomes_unconfirmed():
    search, _ = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info")])])
    use(search)
    # 模型搜了,但提交时用了一个没搜到过的链接,还自己写了日期
    submitted = trip_with(
        fact("opening_hours", "每日 8:00-22:00", "https://made-up.example.com/x", checked_on="2020-01-01")
    )
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["unconfirmed"] is True
    assert "url" not in f and "checked_on" not in f  # 编造的来源和日期都不保留


def test_a_fact_without_any_link_becomes_unconfirmed_even_if_nothing_was_searched():
    submitted = trip_with(fact("ticket_price", "门票 60 元"))
    fake = ScriptedChatModel([tool_call_response(submitted), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["unconfirmed"] is True


def test_the_source_can_be_a_link_searched_in_an_earlier_round_of_the_same_turn():
    search, _ = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info")]), ("武侯祠", [hit("https://www.wuhouci.net/p")])])
    use(search)
    submitted = trip_with(fact("opening_hours", "8:00-18:00", "https://www.kzxz.com/info"))
    fake = ScriptedChatModel(
        [search_call("宽窄巷子 开放时间", "s1"), search_call("武侯祠 开放时间", "s2"), tool_call_response(submitted, "u1"), "好"]
    )
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["url"] == "https://www.kzxz.com/info" and not f.get("unconfirmed")


def test_the_model_cannot_choose_the_dates_or_the_official_badge_even_for_a_real_link():
    from datetime import date

    search, _ = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info", date="2026-03-10T16:00:00+00:00")])])
    use(search)
    submitted = trip_with(
        fact(
            "opening_hours", "每日 8:00-22:00", "https://www.kzxz.com/info",
            checked_on="2020-01-01", page_date="2019-05-05", official=True, site_name="伪造的站名",
        )
    )
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["checked_on"] == date.today().isoformat()
    assert f["page_date"] == "2026-03-11"
    assert f["site_name"] == "某网站"  # 搜索结果里的站点名,不是模型写的
    assert "official" not in f  # kzxz.com 不是官方,模型自封的「官方」被丢掉


# ---------- 官方优先 ----------

GOV = hit("https://wlt.sc.gov.cn/notice", "成都博物馆恢复开放通知", "3月31日起恢复正常开放", site_name="四川省文旅厅")
OTA = hit("https://www.ctrip.com/x", "成都博物馆门票", "门票免费,需预约", site_name="携程", authority=4)


def test_it_searches_government_sites_first_and_skips_the_open_web_when_they_have_answers():
    search, seen = search_service([("site:gov.cn", [GOV]), ("成都博物馆", [OTA])])
    use(search)
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert [r["body"]["query"] for r in seen] == ["成都博物馆 开放时间 site:gov.cn"]  # 只搜了一次
    text = result_text(fake, 1)
    assert "https://wlt.sc.gov.cn/notice" in text and "官方" in text
    assert "ctrip.com" not in text


def test_it_falls_back_to_the_open_web_when_the_official_search_finds_nothing():
    search, seen = search_service([("成都博物馆", [OTA])])  # gov.cn 版本没有结果
    use(search)
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert [r["body"]["query"] for r in seen] == ["成都博物馆 开放时间 site:gov.cn", "成都博物馆 开放时间"]
    text = result_text(fake, 1)
    assert "https://www.ctrip.com/x" in text
    assert "没有找到官方来源" in text  # 明确告诉模型这些不是官方的


def test_a_query_that_already_limits_the_site_is_not_limited_again():
    search, seen = search_service([("site:dpm.org.cn", [hit("https://www.dpm.org.cn/a")])])
    use(search)
    fake = ScriptedChatModel([search_call("故宫 开放时间 site:dpm.org.cn"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert [r["body"]["query"] for r in seen] == ["故宫 开放时间 site:dpm.org.cn"]


def test_an_official_source_is_marked_official_on_the_fact_and_unofficial_ones_are_not():
    search, _ = search_service([("site:gov.cn", [GOV])])
    use(search)
    submitted = trip_with(fact("opening_hours", "3月31日起恢复开放", "https://wlt.sc.gov.cn/notice"))
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["official"] is True and f["site_name"] == "四川省文旅厅"


def test_the_official_site_rule_is_conservative():
    from app.websearch import is_official

    assert is_official("https://wlt.sc.gov.cn/a") and is_official("https://www.dpm.org.cn/x")
    assert is_official("https://m.panda.org.cn/y")  # 名单里的官网的子域
    assert not is_official("https://www.ctrip.com/x")
    assert not is_official("https://evilgov.cn/x")  # 不是 gov.cn 的子域
    assert not is_official("https://gov.cn.evil.com/x")
    assert not is_official("https://someassociation.org.cn/x")  # .org.cn 不整体算官方


# ---------- 没有联网搜索时 / 系统提示 ----------


def test_without_web_search_the_tool_is_not_offered_and_the_prompt_says_to_write_unconfirmed():
    app.dependency_overrides[get_web_search] = lambda: None
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert "web_search" not in fake.tools_offered[0]
    system = fake.calls[0][0].content
    assert "联网搜索当前不可用" in system and "未确认" in system


def test_with_web_search_the_tool_is_offered_and_the_prompt_states_the_source_rules():
    search, _ = search_service([])
    use(search)
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert "web_search" in fake.tools_offered[0]
    system = fake.calls[0][0].content
    for rule in ("开放时间", "门票", "闭馆", "facts", "未确认", "官方"):
        assert rule in system
    assert "联网搜索当前不可用" not in system


def test_web_search_shares_the_lookup_round_limit_and_a_late_search_is_not_executed():
    # 查询(天气、景点、路线、联网)共用轮数上限,用完后不再提供,模型硬要调也不会真的去搜
    from app.agent import MAX_LOOKUP_ROUNDS

    # 全网有结果、政府网站没有:每次搜索恰好 2 次请求(先官方,再全网)
    search, seen = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info")])])
    use(search)
    calls = [search_call("宽窄巷子 开放时间", f"s{i}") for i in range(MAX_LOOKUP_ROUNDS)]
    fake = ScriptedChatModel([*calls, search_call("宽窄巷子 再搜一次", "late"), tool_call_response(trip_with(), "u1"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert "web_search" in fake.tools_offered[MAX_LOOKUP_ROUNDS - 1]  # 最后一轮查询前还提供
    assert "web_search" not in fake.tools_offered[MAX_LOOKUP_ROUNDS]  # 用完后不再提供
    assert len(seen) == MAX_LOOKUP_ROUNDS * 2  # 迟到的那一次没有产生任何搜索请求


def test_a_previously_sourced_fact_is_kept_for_the_same_place_but_not_carried_to_another_place():
    kept = {"kind": "opening_hours", "text": "每日 8:00-22:00", "url": "https://www.kzxz.com/info",
            "site_name": "宽窄巷子官网", "page_date": "2026-03-10", "checked_on": "2026-11-01"}
    place = ITINERARY["days"][0]["items"][0]["place"]
    current = trip_with(kept)
    app.dependency_overrides[get_web_search] = lambda: None

    # 同一个地点、同样的链接和内容:不必重新搜索,保留原来的来源和查询日期
    fake = ScriptedChatModel([tool_call_response(trip_with(fact("opening_hours", kept["text"], kept["url"])), "u1"), "好"])
    client = make_client(fake)
    body = {"messages": [{"role": "user", "content": "继续"}], "itinerary": current}
    events = parse_sse(client.post("/api/chat", json=body).text)
    [f] = submitted_facts(events)
    assert f["checked_on"] == "2026-11-01" and f["url"] == kept["url"]

    # 模型把这个条目换成了另一个地点,却还带着旧的 fact:对新地点不成立,降成未确认
    moved = trip_with(fact("opening_hours", kept["text"], kept["url"]))
    moved["days"][0]["items"][0]["place"] = place + "(别处)"
    fake = ScriptedChatModel([tool_call_response(moved, "u1"), "好"])
    client = make_client(fake)
    events = parse_sse(client.post("/api/chat", json=body).text)
    [f] = submitted_facts(events)
    assert f["unconfirmed"] is True and "url" not in f


# ---------- 启用条件:只看有没有配置模型,不看主机名(ADR-0004:LLM_BASE_URL 可以指向代理) ----------


def test_the_search_uses_the_configured_base_url_so_a_proxy_works_too(monkeypatch):
    from app.main import get_web_search
    import app.main as main_module

    monkeypatch.setattr(main_module, "_web_search", None)
    monkeypatch.setenv("LLM_BASE_URL", "https://llm-proxy.example.com")
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_MODEL", "m")

    search = get_web_search()

    assert search is not None
    assert search._url == "https://llm-proxy.example.com/v1/tools/search"  # 搜索跟着配置的地址走


def test_the_search_is_not_available_when_the_model_is_not_configured(monkeypatch):
    import app.main as main_module

    monkeypatch.setattr(main_module, "_web_search", None)
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.setenv(name, "")

    assert main_module.get_web_search() is None


# ---------- 评审后补的:不留编造内容、来源不悄悄丢、刷新期间不搜索、搜索失败的降级 ----------


def test_an_unconfirmed_fact_does_not_keep_the_text_the_model_made_up():
    submitted = trip_with(fact("opening_hours", "8:00-17:00(凭印象)"))
    fake = ScriptedChatModel([tool_call_response(submitted), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["unconfirmed"] is True and f["text"] == "未确认"  # 数字不留在数据里,下一轮也不会再被模型看到


SOURCED = {
    "kind": "opening_hours", "text": "每日 8:00-22:00", "url": "https://www.kzxz.com/info",
    "site_name": "宽窄巷子官网", "page_date": "2026-03-11", "checked_on": "2026-11-01",
}


def test_sourced_facts_survive_an_ordinary_rewrite_even_when_the_model_forgets_to_copy_them():
    place = ITINERARY["days"][0]["items"][0]["place"]
    current = trip_with(SOURCED)
    rewritten = trip_with()  # 模型重新提交整份行程,这个条目没带 facts
    assert rewritten["days"][0]["items"][0]["place"] == place
    fake = ScriptedChatModel([tool_call_response(rewritten), "好"])
    client = make_client(fake)

    events = parse_sse(client.post("/api/chat", json={"messages": [{"role": "user", "content": "加一天"}], "itinerary": current}).text)

    [f] = submitted_facts(events)
    assert f["url"] == SOURCED["url"] and f["checked_on"] == "2026-11-01"  # 原来的来源和查询日期原样还在


def test_facts_cleared_on_purpose_by_changing_the_place_are_not_resurrected():
    current = trip_with(SOURCED)
    moved = trip_with()
    moved["days"][0]["items"][0]["place"] = "完全不同的地方"
    fake = ScriptedChatModel([tool_call_response(moved), "好"])
    client = make_client(fake)

    events = parse_sse(client.post("/api/chat", json={"messages": [{"role": "user", "content": "换个地方"}], "itinerary": current}).text)

    assert submitted_facts(events) == []


def test_the_page_date_is_the_china_date_not_the_utc_date():
    # 2026-03-10T16:00Z 在中国已经是 3 月 11 日
    search, _ = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info", date="2026-03-10T16:00:00+00:00")])])
    use(search)
    submitted = trip_with(fact("opening_hours", "x", "https://www.kzxz.com/info"))
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), tool_call_response(submitted, "u1"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    [f] = submitted_facts(events)
    assert f["page_date"] == "2026-03-11"
    assert "2026-03-11" in result_text(fake, 1)


def test_a_failing_search_becomes_a_plain_tool_error_with_a_specific_reason_and_no_secrets():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": {"message": "Insufficient Balance secret-key-123"}})

    search = DeepSeekSearch("https://api.deepseek.com", "secret-key-123", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    use(search)
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), "好"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    text = result_text(fake, 1)
    assert "余额不足" in text and "未确认" in text
    assert "secret-key-123" not in text and "Insufficient" not in text
    assert [n for n, _ in events if n == "error"] == []  # 对话照常结束


def test_if_the_government_site_search_fails_it_falls_back_to_the_open_web():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["query"]
        calls.append(query)
        if "site:gov.cn" in query:
            return httpx.Response(429, json={})
        return httpx.Response(200, json={"results": [hit("https://www.ctrip.com/x")]})

    search = DeepSeekSearch("https://api.deepseek.com", "k", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    use(search)
    fake = ScriptedChatModel([search_call("宽窄巷子 开放时间"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert calls == ["宽窄巷子 开放时间 site:gov.cn", "宽窄巷子 开放时间"]
    assert "https://www.ctrip.com/x" in result_text(fake, 1)


def test_a_long_query_is_shortened_before_site_is_appended_so_the_limit_never_cuts_it_off():
    search, seen = search_service([])
    use(search)
    long_query = "景" * 200
    fake = ScriptedChatModel([search_call(long_query), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    first = seen[0]["body"]["query"]
    assert first.endswith(" site:gov.cn") and len(first) <= 128


def test_the_server_filled_fields_are_hidden_from_the_model_in_the_submit_tool():
    from app.itinerary import UPDATE_ITINERARY_TOOL

    fact_props = UPDATE_ITINERARY_TOOL.parameters["$defs"]["Fact"]["properties"]
    assert set(fact_props) == {"kind", "text", "url"}  # 来源由服务端按搜索结果填,模型只写这三项


# ---------- 尽量找到最好的:官方结果不够好就补搜全网;把判断依据交给模型 ----------


def ago(days: int) -> str:
    from datetime import date, timedelta

    return (date.today() - timedelta(days=days)).isoformat() + "T04:00:00+00:00"


def test_each_result_shows_its_relevance_and_how_long_ago_the_page_is_dated():
    search, _ = search_service(
        [("site:gov.cn", [hit("https://wlt.sc.gov.cn/a", date=ago(3 * 365 + 10), rerank=1.9), hit("https://wlt.sc.gov.cn/b", date=ago(95), rerank=1.6), hit("https://wlt.sc.gov.cn/c", date=None, rerank=1.55)])]
    )
    use(search)
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    text = result_text(fake, 1)
    assert "相关度 1.9" in text and "约 3 年前" in text
    assert "相关度 1.6" in text and "约 3 个月前" in text
    assert "日期未知" in text


def test_when_the_official_results_are_weak_it_also_searches_the_open_web_and_merges_them_official_first():
    weak_gov = hit("https://edu.chengdu.gov.cn/x", "教育资源", "与景点无关", rerank=0.9, site_name="教育局")
    web = hit("https://www.ctrip.com/x", "成都博物馆门票", "免费,需预约", rerank=1.8, site_name="携程")
    search, seen = search_service([("site:gov.cn", [weak_gov]), ("成都博物馆", [web])])
    use(search)
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert [r["body"]["query"] for r in seen] == ["成都博物馆 开放时间 site:gov.cn", "成都博物馆 开放时间"]
    text = result_text(fake, 1)
    assert text.index("edu.chengdu.gov.cn") < text.index("ctrip.com")  # 官方排前面
    assert "https://www.ctrip.com/x" in text  # 全网的好结果没有被官方的弱结果挡住


def test_the_merge_drops_duplicates_and_keeps_the_result_list_short():
    gov = hit("https://wlt.sc.gov.cn/a", rerank=0.9)
    same = hit("https://wlt.sc.gov.cn/a", rerank=0.9)  # 全网搜索里又出现一次
    others = [hit(f"https://www.site{i}.com/p", rerank=1.0) for i in range(10)]
    search, _ = search_service([("site:gov.cn", [gov]), ("成都博物馆", [same, *others])])
    use(search)
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    text = result_text(fake, 1)
    assert text.count("https://wlt.sc.gov.cn/a") == 1
    assert text.count("链接:") <= 8


def test_a_failing_open_web_search_still_returns_the_weak_official_results():
    weak = hit("https://wlt.sc.gov.cn/a", rerank=0.9)

    def handler(request: httpx.Request) -> httpx.Response:
        if "site:gov.cn" in json.loads(request.content)["query"]:
            return httpx.Response(200, json={"results": [weak]})
        return httpx.Response(429, json={})

    search = DeepSeekSearch("https://api.deepseek.com", "k", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    use(search)
    fake = ScriptedChatModel([search_call("成都博物馆 开放时间"), "好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    assert "https://wlt.sc.gov.cn/a" in result_text(fake, 1)


def test_the_prompt_asks_the_model_to_judge_the_results_search_again_and_tell_the_user_to_verify():
    search, _ = search_service([])
    use(search)
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    parse_sse(post_chat(client).text)

    system = fake.calls[0][0].content
    for idea in ("相关度", "距今", "换一种说法", "核实", "官方公众号", "没有查到可靠来源"):
        assert idea in system
