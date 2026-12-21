"""长对话的上下文管理(#13):历史截断、超出上下文时的明确提示、行程基础信息不丢失。

历史现在保存在服务端的 checkpoint 线程里,测试用 seed_messages 往线程里预置历史。
"""

import pytest
from fastapi.testclient import TestClient

from app.agent import MAX_HISTORY_CHARS
from app.llm import ContextLengthError
from app.main import app, get_store

from fakes import ScriptedChatModel
from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, tool_call_response
from thread_helpers import seed_messages

OMITTED_NOTICE = "更早的对话"


def long_history(turns: int, size: int = 500) -> list[dict]:
    """turns 轮问答(每条 size 个字)。"""
    messages: list[dict] = []
    for i in range(turns):
        messages.append({"role": "user", "content": f"问{i}" + "甲" * size})
        messages.append({"role": "assistant", "content": f"答{i}" + "乙" * size})
    return messages


def post(client: TestClient, text: str = "最新的问题", itinerary: dict | None = ITINERARY, **extra):
    body = {"message": text, "itinerary": itinerary, **extra}
    return client.post("/api/chat", json=body)


def sent_history(fake: ScriptedChatModel, call: int = 0):
    """第 call 次模型调用收到的对话消息(去掉系统提示)。"""
    return fake.calls[call][1:]


def test_a_long_history_is_trimmed_to_the_budget_keeping_the_latest_messages():
    store = app.dependency_overrides[get_store]()
    conv = store.create()
    history = long_history(100)  # 约 10 万字,远超预算
    seed_messages(store, conv.id, history)
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    post(client, conversation_id=conv.id)

    sent = sent_history(fake)
    assert sum(len(m.content) for m in sent) <= MAX_HISTORY_CHARS
    assert sent[-1].content == "最新的问题"
    assert sent[-2].content == history[-1]["content"]  # 保留的是最近的,不是最早的
    assert len(sent) < len(history) + 1


def test_the_trimmed_history_starts_with_a_user_message():
    store = app.dependency_overrides[get_store]()
    conv = store.create()
    seed_messages(store, conv.id, long_history(100))
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    post(client, conversation_id=conv.id)

    assert sent_history(fake)[0].type == "human"


def test_the_current_itinerary_survives_trimming_and_the_model_is_told_history_was_cut():
    store = app.dependency_overrides[get_store]()
    conv = store.create()
    seed_messages(store, conv.id, long_history(100))
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    post(client, conversation_id=conv.id)

    system = fake.calls[0][0].content
    assert "宽窄巷子" in system  # 面板上的行程仍在系统提示里
    assert OMITTED_NOTICE in system


def test_a_short_history_is_sent_untouched_without_the_notice():
    store = app.dependency_overrides[get_store]()
    conv = store.create()
    history = long_history(3)
    seed_messages(store, conv.id, history)
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    post(client, conversation_id=conv.id)

    assert [m.content for m in sent_history(fake)] == [
        *(m["content"] for m in history),
        "最新的问题",
    ]
    assert OMITTED_NOTICE not in fake.calls[0][0].content


def test_the_latest_message_is_always_sent_even_when_it_alone_exceeds_the_budget():
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)
    huge = "丙" * (MAX_HISTORY_CHARS + 1000)

    post(client, text=huge)

    assert [m.content for m in sent_history(fake)] == [huge]


def test_trimming_only_affects_what_the_model_sees_the_saved_conversation_keeps_every_message():
    store = app.dependency_overrides[get_store]()
    conv = store.create()
    history = long_history(100)
    seed_messages(store, conv.id, history)
    fake = ScriptedChatModel(["收到"])
    client = make_client(fake)

    post(client, conversation_id=conv.id)

    saved = client.get(f"/api/conversations/{conv.id}").json()
    assert [m["content"] for m in saved["messages"]] == [
        *(m["content"] for m in history),
        "最新的问题",
        "收到",
    ]
    assert saved["itinerary"] == ITINERARY  # 模型没有改行程,面板上的行程原样保存


def test_a_turn_that_does_not_submit_an_itinerary_leaves_it_alone_after_a_long_conversation():
    store = app.dependency_overrides[get_store]()
    conv = store.create()
    seed_messages(store, conv.id, long_history(100))
    fake = ScriptedChatModel(["去成都不需要签证"])
    client = make_client(fake)

    events = parse_sse(post(client, conversation_id=conv.id).text)

    assert [name for name, _ in events if name != "synced"] == ["delta", "done"]


def submitted(itinerary: dict) -> dict:
    """模型提交 itinerary 后,服务端实际推送给前端的行程。"""
    fake = ScriptedChatModel([tool_call_response(itinerary), "好了"])
    client = make_client(fake)
    events = parse_sse(post(client, text="第二天轻松点").text)
    return dict(events)["itinerary"]


def test_basic_facts_the_model_forgets_to_resend_are_carried_over_from_the_panel_itinerary():
    forgetful = {**ITINERARY, "start_date": None, "travelers": None, "budget_level": None}

    result = submitted(forgetful)

    assert (result["start_date"], result["travelers"], result["budget_level"]) == (
        ITINERARY["start_date"],
        ITINERARY["travelers"],
        ITINERARY["budget_level"],
    )


def test_basic_facts_the_model_changes_on_purpose_are_not_overwritten():
    changed = {**ITINERARY, "travelers": 4, "budget_level": "经济"}

    result = submitted(changed)

    assert (result["travelers"], result["budget_level"]) == (4, "经济")


def test_basic_facts_are_not_carried_over_to_a_different_destination():
    elsewhere = {**ITINERARY, "destination": "重庆", "start_date": None, "travelers": None, "budget_level": None}

    result = submitted(elsewhere)

    assert (result["start_date"], result["travelers"], result["budget_level"]) == (None, None, None)


@pytest.mark.parametrize("code", ["context_too_long"])
def test_exceeding_the_model_context_is_reported_as_a_clear_actionable_error(code):
    client = make_client(ScriptedChatModel([ContextLengthError("上下文超限")]))

    events = parse_sse(post(client, text="你好").text)

    assert [name for name, _ in events] == ["error"]
    data = events[0][1]
    assert data["code"] == code
    assert "新对话" in data["message"]
    assert "上下文超限" not in data["message"]  # 上游文字不给用户
    assert "稍后重试" not in data["message"]  # 重试没用,不能让用户一直重试


def test_other_model_errors_carry_no_error_code():
    client = make_client(ScriptedChatModel([RuntimeError("boom")]))

    events = parse_sse(post(client, text="你好").text)

    error = [data for name, data in events if name == "error"][-1]
    assert error.keys() == {"message"}
