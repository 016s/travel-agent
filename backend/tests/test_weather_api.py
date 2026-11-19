"""天气工具在聊天接口这一层的行为:工具活动提示、失败降级、天气由服务端写入行程。

天气来源本身(天气通、高德)的解析在各自的测试文件里,这里用不访问任何服务的假来源。
"""

from app.llm import FakeLLMClient, LLMResponse, ToolCall
from app.main import app, get_weather_provider
from app.weather import WeatherError, WeatherNotCovered

from fakes import DAY1, DAY2, FakeWeather
from test_chat_api import make_client, parse_sse, teardown_function as _clear  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response


def weather_call(arguments: dict | None = None, call_id: str = "w1") -> LLMResponse:
    args = arguments or {"city": "成都", "start_date": DAY1, "days": 2}
    return LLMResponse(
        tool_calls=[ToolCall(id=call_id, name="get_weather", arguments=args)],
        finish_reason="tool_calls",
    )


def setup_weather(provider) -> None:
    app.dependency_overrides[get_weather_provider] = lambda: provider


def tool_events(events):
    return [data for name, data in events if name == "tool"]


def itinerary_events(events):
    return [data for name, data in events if name == "itinerary"]


def test_weather_tool_call_emits_tool_activity_and_feeds_forecast_to_model():
    weather = FakeWeather()
    fake = FakeLLMClient([weather_call(), "成都这两天先阴后雨"])
    client = make_client(fake)
    setup_weather(weather)

    events = parse_sse(post_chat(client).text)

    label = "正在查询成都天气"
    assert events[0] == ("tool", {"name": "get_weather", "status": "running", "label": label})
    assert events[1] == ("tool", {"name": "get_weather", "status": "done", "label": label})
    assert [n for n, _ in events[2:]] == ["delta", "done"]
    tool_message = fake.calls[1][-1]
    assert tool_message.role == "tool" and tool_message.tool_call_id == "w1"
    text = tool_message.content
    assert DAY1 in text and "阴" in text and "小雨" in text
    assert "18~26℃" in text and "降水概率 80%" in text
    assert "天气通" in text and "成都,四川,中国" in text  # 来源和实际解析到的地点
    assert weather.calls == [("成都", DAY1, 2)]


def test_weather_failure_does_not_break_chat_and_tells_model_data_is_missing():
    fake = FakeLLMClient([weather_call(), "抱歉,暂时查不到天气,行程先按常规安排"])
    client = make_client(fake)
    setup_weather(FakeWeather(error=WeatherError("天气通暂时不可用")))

    response = post_chat(client)
    events = parse_sse(response.text)

    assert response.status_code == 200
    assert tool_events(events)[-1]["status"] == "error"
    assert [n for n, _ in events][-2:] == ["delta", "done"]
    assert "error" not in [n for n, _ in events]
    assert "缺少成都的天气数据" in fake.calls[1][-1].content


def test_a_place_the_source_does_not_cover_is_reported_to_the_model_with_the_reason():
    fake = FakeLLMClient([weather_call({"city": "东京", "days": 2}), "没查到"])
    client = make_client(fake)
    setup_weather(FakeWeather(error=WeatherNotCovered("「东京」查不到天气(仅支持中国境内的地区)")))

    events = parse_sse(post_chat(client).text)

    assert tool_events(events)[-1]["status"] == "error"
    result = fake.calls[1][-1].content
    assert "中国境内" in result and "缺少东京的天气数据" in result


def two_day_itinerary(**overrides) -> dict:
    day2 = {**ITINERARY["days"][0], "day": 2, "date": DAY2}
    return {**ITINERARY, "days": [ITINERARY["days"][0], day2], **overrides}


FORECAST_DAY1 = {
    "summary": "阴",
    "temp_min": 18.1,
    "temp_max": 26.4,
    "precipitation_probability": 20,
    "source": "weather",
}
FORECAST_DAY2 = {
    "summary": "小雨",
    "temp_min": 17.0,
    "temp_max": 22.0,
    "precipitation_probability": 80,
    "source": "weather",
}


def test_server_fills_each_day_weather_from_the_weather_tool_result():
    # 模型提交行程时没有写 weather
    fake = FakeLLMClient([weather_call(), tool_call_response(two_day_itinerary(), "u1"), "好了"])
    client = make_client(fake)
    setup_weather(FakeWeather())

    events = parse_sse(post_chat(client).text)

    days = itinerary_events(events)[0]["days"]
    assert days[0]["weather"] == FORECAST_DAY1
    assert days[1]["weather"] == FORECAST_DAY2


def test_weather_written_by_the_model_is_discarded_in_favour_of_the_forecast():
    invented = {"summary": "大晴天", "temp_min": 30, "temp_max": 40, "precipitation_probability": 0}
    itinerary = two_day_itinerary()
    itinerary["days"] = [{**d, "weather": invented} for d in itinerary["days"]]
    fake = FakeLLMClient([weather_call(), tool_call_response(itinerary, "u1"), "好了"])
    client = make_client(fake)
    setup_weather(FakeWeather())

    events = parse_sse(post_chat(client).text)

    assert itinerary_events(events)[0]["days"][0]["weather"] == FORECAST_DAY1


def test_weather_invented_by_the_model_without_a_forecast_is_removed():
    invented = {"summary": "大晴天", "temp_min": 30, "temp_max": 40}
    itinerary = {**ITINERARY, "days": [{**ITINERARY["days"][0], "weather": invented}]}
    fake = FakeLLMClient([tool_call_response(itinerary), "好了"])
    client = make_client(fake)

    events = parse_sse(post_chat(client).text)

    assert itinerary_events(events)[0]["days"][0]["weather"] is None


def test_failed_weather_lookup_leaves_days_without_weather_even_if_the_model_invents_it():
    invented = {"summary": "大晴天", "temp_min": 30, "temp_max": 40}
    itinerary = {**ITINERARY, "days": [{**ITINERARY["days"][0], "weather": invented}]}
    fake = FakeLLMClient([weather_call(), tool_call_response(itinerary, "u1"), "天气没查到"])
    client = make_client(fake)
    setup_weather(FakeWeather(error=WeatherError("天气通暂时不可用")))

    events = parse_sse(post_chat(client).text)

    assert itinerary_events(events)[0]["days"][0]["weather"] is None


def test_day_without_explicit_date_gets_weather_by_start_date_and_day_number():
    itinerary = two_day_itinerary()
    itinerary["days"] = [{**d, "date": None} for d in itinerary["days"]]
    fake = FakeLLMClient([weather_call(), tool_call_response(itinerary, "u1"), "好了"])
    client = make_client(fake)
    setup_weather(FakeWeather())

    events = parse_sse(post_chat(client).text)

    days = itinerary_events(events)[0]["days"]
    assert days[0]["weather"] == FORECAST_DAY1
    assert days[1]["weather"] == FORECAST_DAY2


def post_edit(client, current: dict):
    return client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "第二天轻松一点"}], "itinerary": current},
    )


def test_editing_an_itinerary_keeps_existing_weather_by_date_without_a_new_lookup():
    current = two_day_itinerary()
    current["days"] = [
        {**current["days"][0], "weather": FORECAST_DAY1},
        {**current["days"][1], "weather": FORECAST_DAY2},
    ]
    revised = two_day_itinerary(budget_level="经济")  # 模型整体重提交,不带 weather
    fake = FakeLLMClient([tool_call_response(revised), "改好了"])
    client = make_client(fake)

    events = parse_sse(post_edit(client, current).text)

    days = itinerary_events(events)[0]["days"]
    assert days[0]["weather"] == FORECAST_DAY1
    assert days[1]["weather"] == FORECAST_DAY2


def test_existing_weather_is_not_carried_over_to_a_different_destination():
    current = two_day_itinerary()
    current["days"] = [{**d, "weather": FORECAST_DAY1} for d in current["days"]]
    elsewhere = two_day_itinerary(destination="重庆")
    fake = FakeLLMClient([tool_call_response(elsewhere), "改去重庆了"])
    client = make_client(fake)

    events = parse_sse(post_edit(client, current).text)

    assert [d["weather"] for d in itinerary_events(events)[0]["days"]] == [None, None]


def test_new_lookup_replaces_existing_weather_for_the_same_dates():
    current = two_day_itinerary()
    stale = {**FORECAST_DAY1, "summary": "晴"}
    current["days"] = [{**d, "weather": stale} for d in current["days"]]
    fake = FakeLLMClient([weather_call(), tool_call_response(two_day_itinerary(), "u1"), "好了"])
    client = make_client(fake)
    setup_weather(FakeWeather())

    events = parse_sse(post_edit(client, current).text)

    assert itinerary_events(events)[0]["days"][0]["weather"]["summary"] == "阴"


def test_update_itinerary_tool_schema_does_not_ask_the_model_for_weather():
    from app.itinerary import UPDATE_ITINERARY_TOOL

    defs = UPDATE_ITINERARY_TOOL.parameters["$defs"]
    assert "weather" not in defs["ItineraryDay"]["properties"]
    assert "DayWeather" not in defs


def test_without_a_weather_source_the_tool_is_not_offered_and_the_model_is_told():
    fake = FakeLLMClient(["好"])
    client = make_client(fake)
    setup_weather(None)

    post_chat(client)

    assert "get_weather" not in fake.tools_offered[0]
    assert "天气工具当前不可用" in fake.calls[0][0].content


def test_with_a_weather_source_the_tool_is_offered_and_the_prompt_does_not_claim_otherwise():
    fake = FakeLLMClient(["好"])
    client = make_client(fake)

    post_chat(client)

    assert "get_weather" in fake.tools_offered[0]
    assert "天气工具当前不可用" not in fake.calls[0][0].content


def test_the_weather_source_follows_the_configured_services(monkeypatch):
    import app.main as main
    from app.weather import AmapWeatherProvider, FallbackWeatherProvider
    from app.weather_mcp import McpWeatherProvider

    def provider_with(mcp_url: str | None, amap_key: str | None):
        monkeypatch.setattr(main, "_weather", None)
        monkeypatch.setattr(main, "_maps", None)
        for name, value in (("WEATHER_MCP_URL", mcp_url), ("AMAP_API_KEY", amap_key)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        return main.get_weather_provider()

    mcp_url = "http://127.0.0.1:9/mcp/x"
    # 只配了天气通:单独使用
    assert isinstance(provider_with(mcp_url, None), McpWeatherProvider)
    # 天气通 + 高德:天气通为主,高德天气兜底
    both = provider_with(mcp_url, "amap-key")
    assert isinstance(both, FallbackWeatherProvider)
    assert isinstance(both._primary, McpWeatherProvider)
    assert isinstance(both._fallback, AmapWeatherProvider)
    # 只配了高德:用高德天气(今天起 4 天)
    assert isinstance(provider_with(None, "amap-key"), AmapWeatherProvider)
    # 都没配,或者地址只是空白:没有天气来源
    assert provider_with(None, None) is None
    assert provider_with("   ", None) is None


def test_dates_that_are_already_past_tell_the_model_to_check_the_year_and_retry():
    from datetime import date, timedelta

    last_year = (date.today() - timedelta(days=365)).isoformat()
    next_week = (date.today() + timedelta(days=7)).isoformat()
    weather = FakeWeather()
    fake = FakeLLMClient(
        [
            weather_call({"city": "成都", "start_date": last_year, "days": 3}, "w1"),
            weather_call({"city": "成都", "start_date": next_week, "days": 3}, "w2"),
            "查到了",
        ]
    )
    client = make_client(fake)
    setup_weather(weather)

    events = parse_sse(post_chat(client).text)

    first = fake.calls[1][-1].content
    assert "已经过去" in first and date.today().isoformat() in first and "年份" in first
    assert "缺少成都的天气数据" not in first  # 这不是"没有数据",是日期写错了,要重查
    assert weather.calls == [("成都", next_week, 3)]  # 过去的日期没有去问来源
    assert [t["status"] for t in tool_events(events)] == ["running", "error", "running", "done"]
    assert fake.calls[2][-1].content.startswith("成都天气预报")


def test_a_range_that_only_starts_in_the_past_is_still_looked_up():
    from datetime import date, timedelta

    yesterday = (date.today() - timedelta(days=1)).isoformat()
    weather = FakeWeather()
    fake = FakeLLMClient([weather_call({"city": "成都", "start_date": yesterday, "days": 3}), "好"])
    client = make_client(fake)
    setup_weather(weather)

    parse_sse(post_chat(client).text)

    assert weather.calls == [("成都", yesterday, 3)]  # 只有整段都过去了才拦截
