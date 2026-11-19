from datetime import date, timedelta

import httpx

from app.llm import FakeLLMClient, LLMResponse, ToolCall
from app.main import app, get_weather_provider
from app.weather import OpenMeteoProvider

from test_chat_api import make_client, parse_sse, teardown_function as _clear  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response

GEOCODE = {
    "results": [{"name": "成都", "latitude": 30.67, "longitude": 104.07, "country": "中国"}]
}
FORECAST = {
    "daily": {
        "time": ["2026-05-01", "2026-05-02"],
        "weather_code": [3, 61],
        "temperature_2m_max": [26.4, 22.0],
        "temperature_2m_min": [18.1, 17.0],
        "precipitation_probability_max": [20, 80],
    }
}


def mock_weather(handler=None) -> tuple[OpenMeteoProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def default(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "geocoding" in request.url.host:
            return httpx.Response(200, json=GEOCODE)
        return httpx.Response(200, json=FORECAST)

    transport = httpx.MockTransport(handler or default)
    return OpenMeteoProvider(httpx.AsyncClient(transport=transport)), seen


def weather_call(arguments: dict | None = None, call_id: str = "w1") -> LLMResponse:
    args = arguments or {"city": "成都", "start_date": "2026-05-01", "days": 2}
    return LLMResponse(
        tool_calls=[ToolCall(id=call_id, name="get_weather", arguments=args)],
        finish_reason="tool_calls",
    )


def setup_weather(provider) -> None:
    app.dependency_overrides[get_weather_provider] = lambda: provider


def test_weather_tool_call_emits_tool_activity_and_feeds_forecast_to_model():
    provider, seen = mock_weather()
    fake = FakeLLMClient([weather_call(), "成都这两天先晴后雨"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    assert events[0] == ("tool", {"name": "get_weather", "status": "running", "label": "正在查询成都天气"})
    assert events[1] == ("tool", {"name": "get_weather", "status": "done", "label": "正在查询成都天气"})
    assert [n for n, _ in events[2:]] == ["delta", "done"]
    tool_message = fake.calls[1][-1]
    assert tool_message.role == "tool" and tool_message.tool_call_id == "w1"
    assert "2026-05-01" in tool_message.content
    assert "阴" in tool_message.content  # WMO 3
    assert "小雨" in tool_message.content  # WMO 61
    assert "26" in tool_message.content and "18" in tool_message.content
    forecast_request = [r for r in seen if "geocoding" not in r.url.host][0]
    assert forecast_request.url.params["latitude"] == "30.67"
    assert forecast_request.url.params["start_date"] == "2026-05-01"
    assert forecast_request.url.params["end_date"] == "2026-05-02"


def test_weather_failure_does_not_break_chat_and_tells_model_data_is_missing():
    provider, _ = mock_weather(lambda request: httpx.Response(500))
    fake = FakeLLMClient([weather_call(), "抱歉,暂时查不到天气,行程先按常规安排"])
    client = make_client(fake)
    setup_weather(provider)

    response = post_chat(client)
    events = parse_sse(response.text)

    assert response.status_code == 200
    assert [e for e in events if e[0] == "tool"][-1][1]["status"] == "error"
    assert [n for n, _ in events][-2:] == ["delta", "done"]
    assert "error" not in [n for n, _ in events]
    tool_message = fake.calls[1][-1]
    assert "缺少成都的天气数据" in tool_message.content


def test_unknown_city_is_reported_to_model_as_missing_data():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})  # 地理编码无结果

    provider, _ = mock_weather(handler)
    fake = FakeLLMClient([weather_call({"city": "不存在城", "days": 1}), "没查到"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    assert [e for e in events if e[0] == "tool"][-1][1]["status"] == "error"
    assert "找不到城市" in fake.calls[1][-1].content


def test_overseas_city_is_looked_up_the_same_way():
    def handler(request: httpx.Request) -> httpx.Response:
        if "geocoding" in request.url.host:
            assert request.url.params["name"] == "东京"
            return httpx.Response(
                200, json={"results": [{"latitude": 35.69, "longitude": 139.69, "country": "日本"}]}
            )
        return httpx.Response(200, json=FORECAST)

    provider, _ = mock_weather(handler)
    fake = FakeLLMClient([weather_call({"city": "东京", "start_date": "2026-05-01", "days": 2}), "好"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    assert [e for e in events if e[0] == "tool"][-1][1]["status"] == "done"
    assert "东京天气预报" in fake.calls[1][-1].content


def test_each_day_of_the_itinerary_can_carry_weather_from_weather_service():
    itinerary = {
        **ITINERARY,
        "days": [
            {
                **ITINERARY["days"][0],
                "weather": {"summary": "阴", "temp_min": 18, "temp_max": 26, "precipitation_probability": 20},
            }
        ],
    }
    fake = FakeLLMClient([tool_call_response(itinerary), "好了"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    weather = events[0][1]["days"][0]["weather"]
    assert weather == {
        "summary": "阴",
        "temp_min": 18,
        "temp_max": 26,
        "precipitation_probability": 20,
        "source": "weather",
    }


OUT_OF_RANGE = "该日期超出可查询的预报范围(未来 16 天内)"


def in_days(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def forecast_requests(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in seen if "geocoding" not in r.url.host]


def test_date_beyond_forecast_window_is_reported_without_calling_the_forecast_api():
    provider, seen = mock_weather()
    fake = FakeLLMClient([weather_call({"city": "成都", "start_date": in_days(20), "days": 3}), "还查不到"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    assert [e for e in events if e[0] == "tool"][-1][1]["status"] == "error"
    tool_message = fake.calls[1][-1].content
    assert OUT_OF_RANGE in tool_message
    assert "暂时不可用" not in tool_message
    assert "缺少成都的天气数据" in tool_message
    assert forecast_requests(seen) == []


def test_last_day_of_the_window_is_still_queried():
    provider, seen = mock_weather()
    fake = FakeLLMClient([weather_call({"city": "成都", "start_date": in_days(15), "days": 1}), "好"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    assert [e for e in events if e[0] == "tool"][-1][1]["status"] == "done"
    assert forecast_requests(seen)[0].url.params["end_date"] == in_days(15)


def test_range_partly_beyond_the_window_is_truncated_and_the_gap_is_stated():
    provider, seen = mock_weather()
    fake = FakeLLMClient([weather_call({"city": "成都", "start_date": in_days(14), "days": 4}), "只能查到前两天"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    assert [e for e in events if e[0] == "tool"][-1][1]["status"] == "done"
    request = forecast_requests(seen)[0]
    assert request.url.params["start_date"] == in_days(14)
    assert request.url.params["end_date"] == in_days(15)
    tool_message = fake.calls[1][-1].content
    assert in_days(16) in tool_message and OUT_OF_RANGE in tool_message
