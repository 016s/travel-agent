"""agent 图本身的行为:节点之间怎么流转、一轮里的多个工具怎么执行、轮数用完后怎么收场。

都从 /api/chat 进入,和其他测试一样不访问任何服务。
"""

from langchain_core.messages import AIMessage

from app.agent import MAX_LOOKUP_ROUNDS, MAX_TOOL_ROUNDS

from fakes import DAY1, FakeWeather, ScriptedChatModel, tool_reply
from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat
from test_weather_api import setup_weather, weather_call


def test_an_unknown_tool_is_reported_to_the_model_and_the_turn_continues():
    fake = ScriptedChatModel([tool_reply(("x1", "no_such_tool", {})), "好的"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert [name for name, _ in events] == ["delta", "done"]
    result = fake.calls[1][-1]
    assert result.type == "tool" and result.tool_call_id == "x1"
    assert "未知工具 no_such_tool" in result.content


def test_text_before_a_tool_call_streams_before_the_tool_activity():
    args = {"city": "成都", "start_date": DAY1, "days": 1}
    fake = ScriptedChatModel([tool_reply(("w1", "get_weather", args), content="我先查天气"), "排好了"])
    client = make_client(fake)
    setup_weather(FakeWeather())

    events = parse_sse(post_chat(client).text)

    assert [(name, data.get("status") or data.get("text")) for name, data in events] == [
        ("delta", "我先查天气"),
        ("tool", "running"),
        ("tool", "done"),
        ("delta", "排好了"),
        ("done", None),
    ]


def test_several_tool_calls_in_one_reply_run_in_order_and_share_what_was_found():
    # 同一条回复里先查天气、再提交行程:提交时要能用到刚查到的天气
    weather_args = {"city": "成都", "start_date": DAY1, "days": 1}
    provider = FakeWeather()
    fake = ScriptedChatModel(
        [
            tool_reply(("w1", "get_weather", weather_args), ("u1", "update_itinerary", ITINERARY)),
            "好了",
        ]
    )
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    names = [name for name, _ in events]
    assert names == ["tool", "tool", "itinerary", "delta", "done"]
    itinerary = dict(events)["itinerary"]
    assert itinerary["days"][0]["weather"]["summary"] == "阴"
    # 两个工具的结果按调用顺序回传给模型
    results = [(m.tool_call_id, m.name) for m in fake.calls[1] if m.type == "tool"]
    assert results == [("w1", "get_weather"), ("u1", "update_itinerary")]
    assert provider.calls == [("成都", DAY1, 1)]


def test_a_lookup_requested_after_the_budget_is_refused_without_calling_the_service():
    provider = FakeWeather()
    lookups = [weather_call(None, f"w{i}") for i in range(MAX_LOOKUP_ROUNDS)]
    fake = ScriptedChatModel([*lookups, weather_call(None, "late"), "好"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    assert events[-1] == ("done", {})
    assert len(provider.calls) == MAX_LOOKUP_ROUNDS  # 超出预算的那次没有真的去查
    refusal = next(m for m in fake.calls[MAX_LOOKUP_ROUNDS + 1] if getattr(m, "tool_call_id", None) == "late")
    assert refusal.tool_call_id == "late"
    assert refusal.content == "错误:查询次数已用完,请直接提交行程。"


def test_the_turn_ends_after_the_last_round_even_if_the_model_keeps_calling_tools():
    fake = ScriptedChatModel([weather_call(None, f"w{i}") for i in range(MAX_TOOL_ROUNDS)])
    client = make_client(fake)
    setup_weather(FakeWeather())

    events = parse_sse(post_chat(client).text)

    assert len(fake.calls) == MAX_TOOL_ROUNDS  # 没有第 MAX_TOOL_ROUNDS + 1 次模型调用
    assert "error" not in [name for name, _ in events]
    assert events[-1] == ("done", {})


def test_a_truncated_tool_call_is_a_clear_error_instead_of_an_empty_reply():
    """输出被截断时工具参数是残的(LangChain 还会把它补成合法 JSON),不能拿去执行。

    call_model 靠 finish_reason=length 识别,报一条用户看得懂的错误,而不是静默提交一份残缺行程。
    """
    truncated = AIMessage(
        "",
        tool_calls=[{"id": "u1", "name": "update_itinerary", "args": {"destination": "成"}, "type": "tool_call"}],
        response_metadata={"finish_reason": "length"},
    )
    fake = ScriptedChatModel([truncated])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert [name for name, _ in events] == ["error"]  # 没有 itinerary:坏调用没有执行
    assert "模型" in events[0][1]["message"] and "重试" in events[0][1]["message"]
    assert len(fake.calls) == 1  # 没有带着坏调用再进一轮
