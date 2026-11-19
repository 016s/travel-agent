from datetime import date

from app.agent import MAX_LOOKUP_ROUNDS
from fakes import ScriptedChatModel

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response
from test_weather_api import setup_weather, weather_call

from fakes import FakeWeather


def test_system_prompt_tells_the_model_todays_date_so_dates_without_a_year_resolve():
    fake = ScriptedChatModel(["好"])
    client = make_client(fake)

    post_chat(client)

    assert date.today().isoformat() in fake.calls[0][0].content


def test_lookups_cannot_use_up_every_round_the_itinerary_is_still_submitted_and_answered():
    provider = FakeWeather()
    lookups = [weather_call(None, f"w{i}") for i in range(MAX_LOOKUP_ROUNDS)]
    fake = ScriptedChatModel([*lookups, tool_call_response(ITINERARY, "u1"), "行程排好了"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    names = [n for n, _ in events]
    assert "itinerary" in names
    assert ("delta", {"text": "行程排好了"}) in events
    assert names[-1] == "done"


def test_after_the_lookup_budget_only_submitting_the_itinerary_is_offered():
    provider = FakeWeather()
    lookups = [weather_call(None, f"w{i}") for i in range(MAX_LOOKUP_ROUNDS)]
    fake = ScriptedChatModel([*lookups, tool_call_response(ITINERARY, "u1"), "好"])
    client = make_client(fake)
    setup_weather(provider)

    post_chat(client)

    assert "get_weather" in fake.tools_offered[0]
    assert fake.tools_offered[MAX_LOOKUP_ROUNDS] == ["update_itinerary"]
    notice = [m.content for m in fake.calls[MAX_LOOKUP_ROUNDS] if m.type == "system"][-1]
    assert "不要再查询" in notice
