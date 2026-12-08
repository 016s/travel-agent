"""通用助手:主要做国内旅游规划,但也能回答旅游以外的问题,需要最新信息时联网查。

用户反馈:问"苹果最新出到什么手机了",助手回答"我是旅游助手,不能完成这个任务"。
这里保证:提示词不再把助手限定成只能聊旅游;联网搜索对一般问题可用(直接全网搜一次,
不先限定政府网站,也不套用景点行程的「官方来源」说法);查询次数用完时不会硬逼模型提交行程。
"""

from fakes import ScriptedChatModel, tool_reply
from app.agent import GENERAL_ASSISTANT_RULE, LOOKUPS_EXHAUSTED_NOTICE, MAX_LOOKUP_ROUNDS, SYSTEM_PROMPT, WEB_SEARCH_RULE
from app.websearch import WEB_SEARCH_TOOL

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_web_search_api import hit, search_service, use


def ask(client, text: str):
    return client.post("/api/chat", json={"messages": [{"role": "user", "content": text}]})


def search_general(query: str, call_id: str = "g1"):
    return tool_reply((call_id, "web_search", {"query": query, "general": True}))


def test_the_assistant_is_not_introduced_as_travel_only():
    assert not SYSTEM_PROMPT.startswith("你是一个国内旅游规划助手")
    assert GENERAL_ASSISTANT_RULE in SYSTEM_PROMPT


def test_the_prompt_tells_the_model_to_answer_other_questions_and_to_search_for_fresh_facts():
    for needle in ("旅游以外", "不要说"):
        assert needle in GENERAL_ASSISTANT_RULE
    assert "web_search" not in GENERAL_ASSISTANT_RULE  # 搜索的说明只在有联网搜索时才写进提示词
    for needle in ("旅游以外", "最新信息", "general", "来源和日期"):
        assert needle in WEB_SEARCH_RULE


def test_the_system_prompt_sent_to_the_model_carries_the_general_rule_even_when_search_is_missing():
    from app.main import get_web_search
    from app.main import app

    app.dependency_overrides[get_web_search] = lambda: None
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    parse_sse(ask(client, "苹果最新出到什么手机了").text)

    system = fake.calls[0][0].content
    assert GENERAL_ASSISTANT_RULE in system
    assert "联网搜索当前不可用" in system
    # 没有联网时不能假装查到了:要说明可能不是最新的
    assert "最新" in system.split("联网搜索当前不可用")[1]


def test_a_general_question_is_searched_once_on_the_open_web_without_government_sites_first():
    search, seen = search_service([("iPhone", [hit("https://www.apple.com.cn/iphone/", "iPhone 官网", "最新机型")])])
    use(search)
    fake = ScriptedChatModel([search_general("苹果 最新 iPhone 型号"), "最新的是……"])
    client = make_client(fake)

    events = parse_sse(ask(client, "苹果最新出到什么手机了").text)

    assert len(seen) == 1  # 只搜一次全网,不额外搜一次 site:gov.cn
    assert "site:" not in seen[0]["body"]["query"]
    assert "".join(d["text"] for n, d in events if n == "delta") == "最新的是……"
    assert not [d for n, d in events if n == "itinerary"]


def test_a_general_search_result_is_not_framed_as_an_itinerary_fact_check():
    search, _ = search_service([("iPhone", [hit("https://www.apple.com.cn/iphone/", "iPhone 官网", "最新机型")])])
    use(search)
    fake = ScriptedChatModel([search_general("苹果 最新 iPhone 型号"), "好"])
    client = make_client(fake)

    parse_sse(ask(client, "苹果最新出到什么手机了").text)

    text = [m.content for m in fake.calls[1] if getattr(m, "name", None) == "web_search"][-1]
    assert "iPhone 官网" in text and "https://www.apple.com.cn/iphone/" in text
    assert "没有找到官方来源" not in text  # 那是写进行程时的提醒
    assert "未确认" not in text


def test_a_failed_general_search_does_not_tell_the_model_to_write_unconfirmed_facts():
    from app.websearch import SearchError

    class Broken:
        unsupported = False

        async def search(self, query):
            raise SearchError("联网搜索暂时不可用", kind="unavailable")

        async def fetch(self, url):
            raise AssertionError("不该读网页")

    use(Broken())
    fake = ScriptedChatModel([search_general("苹果 最新 iPhone 型号"), "我没能联网查到"])
    client = make_client(fake)

    parse_sse(ask(client, "苹果最新出到什么手机了").text)

    text = [m.content for m in fake.calls[1] if getattr(m, "name", None) == "web_search"][-1]
    assert "未确认" not in text and "facts" not in text
    assert "不是最新" in text or "可能" in text


def test_an_itinerary_search_still_goes_through_the_official_sources_first():
    search, seen = search_service([("宽窄巷子", [hit("https://www.kzxz.com/info")])])
    use(search)
    fake = ScriptedChatModel([tool_reply(("s1", "web_search", {"query": "宽窄巷子 开放时间"})), "好"])
    client = make_client(fake)

    parse_sse(ask(client, "宽窄巷子几点开门").text)

    assert len(seen) == 2  # 先搜政府网站,再搜全网
    assert "site:gov.cn" in seen[0]["body"]["query"]


def test_the_search_tool_offers_a_general_flag_and_is_not_described_as_travel_only():
    properties = WEB_SEARCH_TOOL.parameters["properties"]
    assert properties["general"]["type"] == "boolean"
    assert "required" in WEB_SEARCH_TOOL.parameters and "general" not in WEB_SEARCH_TOOL.parameters["required"]
    assert "新闻" in WEB_SEARCH_TOOL.description or "产品" in WEB_SEARCH_TOOL.description


def test_when_lookups_run_out_the_model_is_not_forced_to_submit_an_itinerary_for_a_plain_question():
    assert "不要提交行程" in LOOKUPS_EXHAUSTED_NOTICE or "直接回答" in LOOKUPS_EXHAUSTED_NOTICE
    search, _ = search_service([("iPhone", [hit("https://www.apple.com.cn/iphone/")])])
    use(search)
    calls = [search_general(f"iPhone 第 {i} 次", f"g{i}") for i in range(MAX_LOOKUP_ROUNDS)]
    fake = ScriptedChatModel([*calls, "综合下来,最新的是……"])
    client = make_client(fake)

    events = parse_sse(ask(client, "苹果最新出到什么手机了").text)

    assert "".join(d["text"] for n, d in events if n == "delta") == "综合下来,最新的是……"
    assert not [d for n, d in events if n == "itinerary"]
    last_call = fake.calls[-1]
    assert any(LOOKUPS_EXHAUSTED_NOTICE == getattr(m, "content", None) for m in last_call)


# --- 一次只规划一个城市(多城市行程暂不支持:路线图、天气都按一个城市查) ---


def test_the_prompt_limits_an_itinerary_to_one_city_and_tells_the_model_how_to_handle_several():
    from app.agent import ONE_CITY_RULE

    assert ONE_CITY_RULE in SYSTEM_PROMPT
    for needle in ("一个城市", "另开", "不要"):
        assert needle in ONE_CITY_RULE
    # 以前的提示词教模型排多城市行程,和这条矛盾,不能再留着
    assert "多城市行程里,城市之间怎么走" not in SYSTEM_PROMPT


def test_the_intercity_tool_is_for_answering_questions_not_for_planning_multi_city_trips():
    from app.maps import GET_INTERCITY_ROUTE_TOOL

    assert "多城市行程里安排" not in GET_INTERCITY_ROUTE_TOOL.description
    assert "怎么去" in GET_INTERCITY_ROUTE_TOOL.description or "回答" in GET_INTERCITY_ROUTE_TOOL.description


def test_the_one_city_rule_reaches_the_model_on_every_turn():
    from app.agent import ONE_CITY_RULE
    from app.main import get_web_search, app

    app.dependency_overrides[get_web_search] = lambda: None
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    parse_sse(ask(client, "想去成都和重庆玩五天").text)

    assert ONE_CITY_RULE in fake.calls[0][0].content
