from fastapi.testclient import TestClient

from app.llm import FakeLLMClient, LLMResponse, ToolCall
from app.main import app

from fakes import DAY1

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401

ITINERARY = {
    "destination": "成都",
    "start_date": DAY1,
    "travelers": 2,
    "budget_level": "中等",
    "assumptions": [],
    "days": [
        {
            "day": 1,
            "date": DAY1,
            "weather": None,
            "items": [
                {
                    "period": "morning",
                    "place": "宽窄巷子",
                    "description": "逛老街、喝盖碗茶",
                    "transport": "地铁",
                    "travel_minutes": 20,
                    "source": "model",
                    "no_map_data": False,
                }
            ],
        }
    ],
}


def tool_call_response(arguments: dict, call_id: str = "call_1") -> LLMResponse:
    return LLMResponse(
        tool_calls=[ToolCall(id=call_id, name="update_itinerary", arguments=arguments)],
        finish_reason="tool_calls",
    )


def post_chat(client: TestClient, text: str = "想去成都玩几天"):
    return client.post("/api/chat", json={"messages": [{"role": "user", "content": text}]})


def test_itinerary_tool_call_produces_itinerary_event_then_final_reply():
    fake = FakeLLMClient([tool_call_response(ITINERARY), "已为你安排好成都行程"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert events == [
        ("itinerary", ITINERARY),
        ("delta", {"text": "已为你安排好成都行程"}),
        ("done", {}),
    ]


def test_tool_result_is_sent_back_to_model_and_tool_is_offered():
    fake = FakeLLMClient([tool_call_response(ITINERARY), "好了"])
    client = make_client(fake)

    post_chat(client)

    second_call = fake.calls[1]
    assert second_call[-2].role == "assistant"
    assert second_call[-2].tool_calls[0].id == "call_1"
    assert second_call[-1].role == "tool"
    assert second_call[-1].tool_call_id == "call_1"


def test_invalid_itinerary_arguments_are_reported_to_model_without_event():
    bad = {"destination": "成都", "days": [{"day": 1, "items": [{"period": "noon", "place": "x", "source": "model"}]}]}
    fake = FakeLLMClient([tool_call_response(bad), "抱歉,我重新安排"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert [name for name, _ in events] == ["delta", "done"]
    tool_message = fake.calls[1][-1]
    assert tool_message.role == "tool"
    assert "错误" in tool_message.content


def test_later_update_replaces_itinerary_in_event_stream():
    revised = {**ITINERARY, "budget_level": "经济"}
    fake = FakeLLMClient([tool_call_response(ITINERARY), tool_call_response(revised, "call_2"), "改好了"])
    client = make_client(fake)

    events = parse_sse(post_chat(client, "第二天轻松一点").text)

    assert [e for e in events if e[0] == "itinerary"] == [("itinerary", ITINERARY), ("itinerary", revised)]


def test_current_itinerary_is_given_to_model_so_edits_build_on_it():
    fake = FakeLLMClient(["好的"])
    client = make_client(fake)

    client.post(
        "/api/chat",
        json={
            "messages": [{"role": "user", "content": "第二天轻松一点"}],
            "itinerary": ITINERARY,
        },
    )

    system_prompt = fake.calls[0][0]
    assert system_prompt.role == "system"
    assert "宽窄巷子" in system_prompt.content


def test_without_current_itinerary_system_prompt_has_no_itinerary_section():
    fake = FakeLLMClient(["好的"])
    client = make_client(fake)

    post_chat(client)

    assert "当前行程" not in fake.calls[0][0].content


def test_assumptions_are_pushed_with_the_itinerary_event():
    draft = {**ITINERARY, "assumptions": ["默认玩 3 天", "默认 2 人出行", "预算中等"]}
    fake = FakeLLMClient([tool_call_response(draft), "我先按这些假设排了一版,对吗?"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert events[0] == ("itinerary", draft)


def test_pure_question_turn_produces_no_itinerary_event():
    fake = FakeLLMClient(["去成都不需要签证,带身份证即可"])
    client = make_client(fake)

    events = parse_sse(post_chat(client, "去成都需要签证吗?").text)

    assert [name for name, _ in events] == ["delta", "done"]


def test_system_prompt_asks_for_draft_with_assumptions_and_confirmation():
    fake = FakeLLMClient(["好"])
    client = make_client(fake)

    post_chat(client)

    prompt = fake.calls[0][0].content
    assert "assumptions" in prompt
    assert "追问" in prompt
