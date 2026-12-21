"""发给模型的历史消息(恢复 2.0 之前的形态):以前轮次只留用户/助手的文字,
本轮的消息(含工具调用和结果)原样保留,裁剪只作用于以前轮次的历史。"""

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent import MAX_HISTORY_CHARS, history_for_model
from app.main import app, get_store

from fakes import DAY1, ScriptedChatModel, tool_reply
from test_chat_api import make_client, teardown_function  # noqa: F401
from thread_helpers import seed_messages

WEATHER_ARGS = {"city": "成都", "start_date": DAY1, "days": 1}


def new_conversation() -> str:
    return TestClient(app).post("/api/conversations").json()["id"]


def test_a_follow_up_turn_does_not_resend_previous_tool_calls_or_results():
    conv_id = new_conversation()
    first = ScriptedChatModel([tool_reply(("w1", "get_weather", WEATHER_ARGS)), "今天成都晴"])
    make_client(first).post("/api/chat", json={"conversation_id": conv_id, "message": "成都天气"})
    second = ScriptedChatModel(["不客气"])
    make_client(second).post("/api/chat", json={"conversation_id": conv_id, "message": "谢谢"})

    sent = second.calls[0]
    assert sent[0].type == "system"
    assert [(m.type, m.content) for m in sent[1:]] == [
        ("human", "成都天气"),
        ("ai", "今天成都晴"),
        ("human", "谢谢"),
    ]
    assert all(not getattr(m, "tool_calls", None) for m in sent)


def test_text_said_before_a_tool_call_is_kept_as_plain_assistant_text_in_later_turns():
    conv_id = new_conversation()
    first = ScriptedChatModel(
        [tool_reply(("w1", "get_weather", WEATHER_ARGS), content="我先查天气"), "排好了"]
    )
    make_client(first).post("/api/chat", json={"conversation_id": conv_id, "message": "排个行程"})
    second = ScriptedChatModel(["好"])
    make_client(second).post("/api/chat", json={"conversation_id": conv_id, "message": "谢谢"})

    sent = second.calls[0]
    assert [(m.type, m.content) for m in sent[1:]] == [
        ("human", "排个行程"),
        ("ai", "我先查天气排好了"),
        ("human", "谢谢"),
    ]
    assert all(not getattr(m, "tool_calls", None) for m in sent)


def test_the_current_turn_still_sends_its_tool_calls_and_results():
    fake = ScriptedChatModel([tool_reply(("w1", "get_weather", WEATHER_ARGS)), "晴"])
    make_client(fake).post("/api/chat", json={"message": "成都天气"})

    sent = fake.calls[1]
    assert sent[0].type == "system"
    assert sent[1].type == "human" and sent[1].content == "成都天气"
    assert sent[2].type == "ai" and [c["name"] for c in sent[2].tool_calls] == ["get_weather"]
    assert sent[3].type == "tool" and sent[3].tool_call_id == "w1"


def test_only_past_history_is_trimmed_and_the_current_turn_is_kept_in_full():
    past = []
    for i in range(100):
        past.append(HumanMessage(content=f"问{i}" + "甲" * 300))
        past.append(AIMessage(content=f"答{i}" + "乙" * 300))
    current = [
        HumanMessage(content="本轮问题"),
        AIMessage(
            content="",
            tool_calls=[{"id": "t1", "name": "web_search", "args": {}, "type": "tool_call"}],
        ),
        ToolMessage(content="搜索结果" * 1000, tool_call_id="t1", name="web_search"),
        AIMessage(content="本轮回答"),
    ]
    state = {"messages": [*past, *current], "turn_start": len(past)}

    kept, cur, trimmed = history_for_model(state)

    assert trimmed is True
    assert sum(len(m.content) for m in kept) <= MAX_HISTORY_CHARS
    assert kept[0].type == "human"
    assert all(m.type in ("human", "ai") for m in kept)
    assert cur == current
    # 本轮消息不计入裁剪预算
    assert sum(len(m.content) for m in kept) + sum(len(m.content) for m in cur) > MAX_HISTORY_CHARS


def test_past_tool_messages_are_dropped_and_past_ai_text_loses_tool_calls():
    messages = [
        HumanMessage(content="旧问题"),
        AIMessage(
            content="先说一句",
            tool_calls=[{"id": "old", "name": "web_search", "args": {}, "type": "tool_call"}],
        ),
        ToolMessage(content="旧工具结果", tool_call_id="old", name="web_search"),
        AIMessage(content="旧回答"),
        HumanMessage(content="新问题"),
    ]

    kept, cur, _ = history_for_model({"messages": messages, "turn_start": 4})

    assert [(m.type, m.content) for m in kept] == [("human", "旧问题"), ("ai", "先说一句旧回答")]
    assert all(not getattr(m, "tool_calls", None) for m in kept)
    assert [m.content for m in cur] == ["新问题"]


def test_history_without_turn_start_uses_the_last_user_message_as_the_turn_boundary():
    messages = [
        HumanMessage(content="旧问题"),
        AIMessage(
            content="",
            tool_calls=[{"id": "t1", "name": "get_route", "args": {}, "type": "tool_call"}],
        ),
        ToolMessage(content="旧结果", tool_call_id="t1", name="get_route"),
        AIMessage(content="旧回答"),
        HumanMessage(content="当前问题"),
        AIMessage(
            content="",
            tool_calls=[{"id": "t2", "name": "get_route", "args": {}, "type": "tool_call"}],
        ),
        ToolMessage(content="本轮结果", tool_call_id="t2", name="get_route"),
    ]

    kept, cur, _ = history_for_model({"messages": messages})

    assert [(m.type, m.content) for m in kept] == [("human", "旧问题"), ("ai", "旧回答")]
    assert [m.type for m in cur] == ["human", "ai", "tool"]


def test_a_long_history_is_trimmed_while_the_current_turn_keeps_its_tool_loop():
    store = app.dependency_overrides[get_store]()
    conv = store.create()
    history = [
        item
        for i in range(100)
        for item in (
            {"role": "user", "content": f"问{i}" + "甲" * 300},
            {"role": "assistant", "content": f"答{i}" + "乙" * 300},
        )
    ]
    seed_messages(store, conv.id, history)
    fake = ScriptedChatModel([tool_reply(("w1", "get_weather", WEATHER_ARGS)), "好"])
    make_client(fake).post("/api/chat", json={"conversation_id": conv.id, "message": "最新问题"})

    sent = fake.calls[1]
    assert "更早的对话" in sent[0].content
    current_start = next(
        i for i, m in enumerate(sent) if m.type == "human" and m.content == "最新问题"
    )
    past = sent[1:current_start]
    assert sum(len(m.content) for m in past) <= MAX_HISTORY_CHARS
    assert all(m.type in ("human", "ai") for m in past)
    assert [m.type for m in sent[current_start:]] == ["human", "ai", "tool"]
