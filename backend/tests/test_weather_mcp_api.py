"""天气通 MCP 服务作为天气来源。

数据形状取自真实服务的返回:"未来7日"给今天起第 1~7 天(日期写成 "19日(今天)" 这类),
"未来15日"给第 8~15 天(写成 "周四(26日)"),两者都是 JSON 后面拖着一段"返回参数说明"文字,
日期没有月份,气温有的带 ℃ 有的不带。
"""

import json
import logging
from datetime import date, timedelta

from app.llm import FakeLLMClient
from app.weather import DayForecast, FallbackWeatherProvider, Forecast, WeatherError
from app.weather_mcp import McpWeatherProvider

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response
from test_weather_amap_api import run, tool_statuses
from test_weather_api import setup_weather, weather_call

WEEK_TOOL = "未来7日天气预报"
LONG_TOOL = "未来15日天气预报"
TODAY = date(2026, 11, 25)  # 周三;往后 7 天会跨月(12 月 1 日)
SECRET = "SECRETTOKEN-abc123"

TRAILER = (
    "  - 以下是返回参数说明\n"
    "  - 参数名称: code, 参数类型: integer, 参数描述: 0, 参数示例: 无示例\n"
    "  - 参数名称: desc, 参数类型: string, 参数描述: 成功, 参数示例: 无示例\n"
)


def iso(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def weather_of(n: int) -> str:
    return ["晴", "晴转多云", "多云转小雨", "小雨", "阴", "阴转雨", "晴转阴"][(n - 1) % 7]


def tmin(n: int) -> int:
    return 5 + n


def tmax(n: int) -> int:
    return 15 + n


def day_entry(n: int, tool: str) -> dict:
    d = TODAY + timedelta(days=n - 1)
    weekday = "一二三四五六日"[d.weekday()]
    if tool == WEEK_TOOL:
        tail = {1: "今天", 2: "明天", 3: "后天"}.get(n, f"周{weekday}")
        return {
            "time": f"{d.day}日({tail})".replace("(", "（").replace(")", "）"),
            "weather": weather_of(n),
            "temperature_min": f"{tmin(n)}℃",
            "temperature_max": f"{tmax(n)}",  # 7 日接口的最高温不带单位
            "wind_day": "东风",
            "wind_night": "东风",
            "wind_pow": "<3级",
            "day_weather_pic": "d00",
            "night_weather_pic": "n00",
        }
    return {
        "time": f"周{weekday}（{d.day}日）",
        "weather": weather_of(n),
        "temperature_min": f"{tmin(n)}℃",
        "temperature_max": f"{tmax(n)}℃",
        "wind": "东风",
        "wind_pow": "<3级",
        "day_weather_pic": "d00",
        "night_weather_pic": "n00",
    }


def city_info(city: str = "成都", prov: str = "四川") -> dict:
    return {"areaCn": city, "nationCn": "中国", "provCn": prov, "areaCode": "510100", "areaId": "101270101"}


def payload(tool: str, city: str = "成都", prov: str = "四川") -> str:
    days = range(1, 8) if tool == WEEK_TOOL else range(8, 16)
    data = {f"d{n}": day_entry(n, tool) for n in days}
    data["cityInfo"] = city_info(city, prov)
    return json.dumps({"data": data, "desc": "成功", "code": 0}, ensure_ascii=False) + "  " + TRAILER


def failure_payload(code: int, desc: str) -> str:
    return json.dumps({"data": {}, "desc": desc, "code": code}, ensure_ascii=False) + "  " + TRAILER


class FakeMcp:
    """按工具名返回真实形状的响应,并记录每次调用。"""

    def __init__(self, replies: dict[str, str] | None = None, error: Exception | None = None) -> None:
        self.replies = replies or {}
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    async def call(self, tool: str, arguments: dict) -> str:
        self.calls.append((tool, dict(arguments)))
        if self.error is not None:
            raise self.error
        return self.replies.get(tool) or payload(tool, arguments.get("areaCn") or "成都")

    def tools_called(self) -> set[str]:
        return {tool for tool, _ in self.calls}


class StubBackup:
    def __init__(self, result: Forecast | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple] = []

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        self.calls.append((city, start_date, days))
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def mcp_provider(caller: FakeMcp) -> McpWeatherProvider:
    return McpWeatherProvider(caller, today=lambda: TODAY)


def chain(caller: FakeMcp, backup: StubBackup) -> FallbackWeatherProvider:
    return FallbackWeatherProvider(mcp_provider(caller), backup, fill_gaps=False)


def query(start_offset: int, days: int, city: str = "成都") -> dict:
    return {"city": city, "start_date": iso(start_offset), "days": days}


def line(offset: int) -> str:
    n = offset + 1
    return f"{iso(offset)}:{weather_of(n)},{tmin(n)}~{tmax(n)}℃"


def test_forecast_for_the_coming_days_comes_from_tianqitong_with_the_resolved_place():
    caller = FakeMcp()

    events, fake = run(mcp_provider(caller), query(0, 3))

    assert tool_statuses(events)[-1] == "done"
    result = fake.calls[1][-1].content
    assert "天气通" in result
    assert "成都,四川,中国" in result  # 实际解析到的地点,便于发现同名城市查错
    for offset in range(3):
        assert line(offset) in result
    assert iso(3) not in result  # 只返回请求的 3 天
    assert caller.calls == [(WEEK_TOOL, {"areaCn": "成都"})]  # 前 7 天只需要一个工具


def test_a_trip_longer_than_a_week_merges_both_tools_and_crosses_the_month_end():
    caller = FakeMcp()

    events, fake = run(mcp_provider(caller), query(0, 10))

    assert caller.tools_called() == {WEEK_TOOL, LONG_TOOL}
    result = fake.calls[1][-1].content
    for offset in range(10):
        assert line(offset) in result  # 11 月 25 日 ~ 12 月 4 日,"1日"要对应成 12 月 1 日
    assert iso(6) == "2026-12-01"
    assert "没有天气数据" not in result
    assert tool_statuses(events)[-1] == "done"


def test_days_in_the_second_week_only_call_the_15_day_tool():
    caller = FakeMcp()

    _, fake = run(mcp_provider(caller), query(8, 2))

    assert caller.tools_called() == {LONG_TOOL}
    result = fake.calls[1][-1].content
    assert line(8) in result and line(9) in result


def test_the_server_writes_tianqitong_weather_into_the_itinerary_days():
    itinerary = {
        **ITINERARY,
        "start_date": iso(0),
        "days": [
            {**ITINERARY["days"][0], "day": 1, "date": iso(0)},
            {**ITINERARY["days"][0], "day": 2, "date": iso(1)},
        ],
    }
    fake = FakeLLMClient([weather_call(query(0, 2)), tool_call_response(itinerary, "u1"), "好"])
    client = make_client(fake)
    setup_weather(mcp_provider(FakeMcp()))

    events = parse_sse(post_chat(client).text)

    days = [d for n, d in events if n == "itinerary"][0]["days"]
    assert days[0]["weather"] == {
        "summary": weather_of(1),
        "temp_min": float(tmin(1)),
        "temp_max": float(tmax(1)),
        "precipitation_probability": None,  # 天气通不提供降水概率
        "source": "weather",
    }
    assert days[1]["weather"]["summary"] == weather_of(2)


def test_dates_beyond_the_15_day_window_are_reported_without_calling_any_service():
    caller, backup = FakeMcp(), StubBackup(error=WeatherError("不该被调用"))

    events, fake = run(chain(caller, backup), query(20, 3))

    assert tool_statuses(events)[-1] == "error"
    result = fake.calls[1][-1].content
    assert "未来 15 天" in result and "缺少成都的天气数据" in result
    assert caller.calls == [] and backup.calls == []  # 备用来源的预报范围更短,问了也没用


def test_a_range_partly_beyond_the_window_lists_the_missing_dates():
    caller, backup = FakeMcp(), StubBackup(error=WeatherError("不该被调用"))

    events, fake = run(chain(caller, backup), query(13, 4))

    assert tool_statuses(events)[-1] == "done"
    result = fake.calls[1][-1].content
    assert line(13) in result and line(14) in result
    missing = result.split("没有天气数据")[1]
    assert iso(15) in missing and iso(16) in missing
    assert "未来 15 天" in missing
    assert backup.calls == []  # 窗口外的缺口是真缺口,不再向备用来源要


def test_past_dates_are_listed_as_unavailable():
    events, fake = run(mcp_provider(FakeMcp()), query(-2, 4))

    result = fake.calls[1][-1].content
    assert line(0) in result and line(1) in result
    missing = result.split("没有天气数据")[1]
    assert iso(-2) in missing and iso(-1) in missing


def test_a_place_tianqitong_does_not_know_is_reported_as_not_covered():
    unknown = failure_payload(3, "地区代码或名称错误，请参考基础数据")
    caller = FakeMcp(replies={WEEK_TOOL: unknown, LONG_TOOL: unknown})

    events, fake = run(mcp_provider(caller), query(0, 3, city="东京"))

    assert tool_statuses(events)[-1] == "error"
    result = fake.calls[1][-1].content
    assert "东京" in result and "中国境内" in result
    assert "缺少东京的天气数据" in result


def test_when_tianqitong_fails_the_backup_provider_answers():
    backup_result = Forecast(
        place="四川省成都市",
        days=[DayForecast(iso(0), "晴", 6.0, 18.0, None)],
        unavailable=[],
        source="高德天气",
    )
    caller = FakeMcp(error=RuntimeError("连接失败"))
    backup = StubBackup(result=backup_result)

    events, fake = run(chain(caller, backup), query(0, 1))

    assert tool_statuses(events)[-1] == "done"
    assert "高德天气" in fake.calls[1][-1].content
    assert backup.calls == [("成都", iso(0), 1)]


def test_when_both_sources_fail_the_chat_continues_and_says_data_is_missing():
    caller = FakeMcp(error=RuntimeError("连接失败"))
    backup = StubBackup(error=WeatherError("高德天气暂时不可用"))

    events, fake = run(chain(caller, backup), query(0, 2))

    assert tool_statuses(events)[-1] == "error"
    assert "缺少成都的天气数据" in fake.calls[1][-1].content
    assert [n for n, _ in events][-2:] == ["delta", "done"]
    assert "error" not in [n for n, _ in events]


def test_failure_cause_is_logged_without_leaking_the_service_address(caplog):
    caller = FakeMcp(error=RuntimeError(f"connect failed http://gateway.example/{SECRET}"))

    with caplog.at_level(logging.WARNING):
        events, fake = run(mcp_provider(caller), query(0, 2))

    assert "RuntimeError" in caplog.text and "天气通" in caplog.text  # 排查需要的线索
    assert SECRET not in caplog.text
    assert SECRET not in fake.calls[1][-1].content and SECRET not in str(events)


def test_a_response_that_is_not_json_is_reported_as_unreadable(caplog):
    caller = FakeMcp(replies={WEEK_TOOL: "服务升级中,请稍后再试", LONG_TOOL: "服务升级中,请稍后再试"})

    events, fake = run(mcp_provider(caller), query(0, 2))

    assert tool_statuses(events)[-1] == "error"
    assert "无法解析" in fake.calls[1][-1].content


def test_a_service_error_code_is_logged_but_not_passed_on_as_user_text(caplog):
    broken = failure_payload(1000, "套餐已用完")
    caller = FakeMcp(replies={WEEK_TOOL: broken, LONG_TOOL: broken})

    with caplog.at_level(logging.WARNING):
        events, fake = run(mcp_provider(caller), query(0, 2))

    assert tool_statuses(events)[-1] == "error"
    assert "code=1000" in caplog.text and "套餐已用完" in caplog.text
    assert "套餐已用完" not in fake.calls[1][-1].content


def test_a_direct_call_resolves_each_day_to_its_real_date():
    import asyncio

    forecast = asyncio.run(mcp_provider(FakeMcp()).forecast("成都", iso(5), 3))

    assert [f.date for f in forecast.days] == [iso(5), iso(6), iso(7)]
    assert forecast.days[1].date == "2026-12-01"
    assert (forecast.days[1].summary, forecast.days[1].temp_min, forecast.days[1].temp_max) == (
        weather_of(7),
        float(tmin(7)),
        float(tmax(7)),
    )
    assert forecast.place == "成都,四川,中国" and forecast.source == "天气通"


def test_the_weather_source_follows_the_configured_keys(monkeypatch):
    import app.main as main
    from app.weather import AmapWeatherProvider

    def provider_with(mcp_url: str | None, amap_key: str | None):
        monkeypatch.setattr(main, "_weather", None)
        monkeypatch.setattr(main, "_maps", None)
        for name, value in (("WEATHER_MCP_URL", mcp_url), ("AMAP_API_KEY", amap_key)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        return main.get_weather_provider()

    # 只配了天气通:单独使用
    assert isinstance(provider_with("http://127.0.0.1:9/mcp/x", None), McpWeatherProvider)
    # 天气通 + 高德:天气通为主,高德天气兜底
    both = provider_with("http://127.0.0.1:9/mcp/x", "amap-key")
    assert isinstance(both, FallbackWeatherProvider)
    assert isinstance(both._primary, McpWeatherProvider)
    assert isinstance(both._fallback, AmapWeatherProvider)
    # 没配天气通:不碰它
    assert not isinstance(provider_with(None, None), McpWeatherProvider)
    # 地址是空白也算没配
    assert not isinstance(provider_with("   ", None), McpWeatherProvider)
