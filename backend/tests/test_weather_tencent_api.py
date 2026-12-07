"""腾讯天气:天气通的兜底来源(今天起 7 天,没有降水概率);没配天气通时单独使用。还能查此刻的气象预警。"""

import logging

import httpx

from fakes import ScriptedChatModel
from app.weather import TencentWeatherProvider

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response
from test_weather_api import setup_weather, weather_call
from tencent_fakes import NO_CITY, day, error, forecast_info, realtime_body, tencent_map, weather_body

KEY = "test-key"


def tencent_weather(overrides=None, handler=None, seen=None) -> TencentWeatherProvider:
    provider, requests = tencent_map(overrides, handler)
    if seen is not None:
        seen.append(requests)
    return TencentWeatherProvider(provider)


def run(provider, args: dict, follow_up: list | None = None):
    fake = ScriptedChatModel([weather_call(args), *(follow_up or []), "好"])
    client = make_client(fake)
    setup_weather(provider)
    events = parse_sse(post_chat(client).text)
    return events, fake


def tool_statuses(events) -> list[str]:
    return [data["status"] for name, data in events if name == "tool"]


def test_mainland_city_forecast_comes_from_tencent_with_the_resolved_place():
    events, fake = run(tencent_weather(), {"city": "成都", "start_date": day(0), "days": 3})

    assert tool_statuses(events)[-1] == "done"
    result = fake.calls[1][-1].content
    assert "腾讯天气" in result
    assert "四川省成都市锦江区" in result  # 实际查到的区县,便于发现查错
    assert f"{day(0)}:阴转小雨,9~15℃" in result
    assert day(2) in result and day(3) not in result  # 只返回请求的 3 天


def test_the_forecast_is_asked_by_the_city_center_for_seven_days():
    seen: list = []

    run(tencent_weather(seen=seen), {"city": "成都", "start_date": day(0), "days": 2})

    future = next(r for r in seen[0] if r.url.path == "/ws/weather/v1/" and r.url.params["type"] == "future")
    assert future.url.params["location"] == "30.572815,104.066801"  # 纬度在前
    assert future.url.params["get_md"] == "1"  # 当天加未来 6 天


def test_the_same_weather_for_day_and_night_is_not_written_as_a_change():
    body = {"/ws/weather/v1/": lambda r: weather_body(day_weather="晴", night_weather="晴", high=8, low=14)
            if r.url.params["type"] == "future" else realtime_body()}

    _, fake = run(tencent_weather(body), {"city": "成都", "start_date": day(0), "days": 1})

    # 白天比夜里冷也照实写:取两者的较小、较大值
    assert f"{day(0)}:晴,8~14℃" in fake.calls[1][-1].content


def test_tencent_forecast_is_written_into_the_itinerary_by_the_server():
    itinerary = {
        **ITINERARY,
        "start_date": day(0),
        "days": [{**ITINERARY["days"][0], "date": day(0)}],
    }
    fake = ScriptedChatModel(
        [weather_call({"city": "成都", "start_date": day(0), "days": 1}), tool_call_response(itinerary, "u1"), "好"]
    )
    client = make_client(fake)
    setup_weather(tencent_weather())

    events = parse_sse(post_chat(client).text)

    weather = [d for n, d in events if n == "itinerary"][0]["days"][0]["weather"]
    assert weather == {
        "summary": "阴转小雨",
        "temp_min": 9.0,
        "temp_max": 15.0,
        "precipitation_probability": None,
        "source": "weather",
    }


def test_dates_beyond_the_seven_day_window_are_listed_as_unavailable():
    events, fake = run(tencent_weather(), {"city": "成都", "start_date": day(0), "days": 9})

    assert tool_statuses(events)[-1] == "done"  # 有部分数据,不算失败
    result = fake.calls[1][-1].content
    assert f"{day(6)}:阴转小雨" in result
    missing = result.split("没有天气数据")[1]
    assert day(7) in missing and day(8) in missing
    assert "超出腾讯天气可查询的预报范围" in missing


def test_a_range_entirely_beyond_the_window_is_reported_as_missing():
    events, fake = run(tencent_weather(), {"city": "成都", "start_date": day(12), "days": 2})

    assert tool_statuses(events)[-1] == "error"
    result = fake.calls[1][-1].content
    assert "超出腾讯天气可查询的预报范围" in result and "缺少成都的天气数据" in result


def test_a_city_outside_mainland_china_is_reported_as_not_covered_without_asking_for_weather():
    seen: list = []

    events, fake = run(
        tencent_weather({"/ws/district/v1/search": NO_CITY}, seen=seen),
        {"city": "东京", "start_date": day(0), "days": 2},
    )

    assert tool_statuses(events)[-1] == "error"
    result = fake.calls[1][-1].content
    assert "不在腾讯天气覆盖范围内" in result and "缺少东京的天气数据" in result
    assert not any(r.url.path == "/ws/weather/v1/" for r in seen[0])


def test_tencent_failure_reports_missing_weather_and_chat_continues():
    events, fake = run(
        tencent_weather(handler=lambda r: httpx.Response(500)), {"city": "成都", "start_date": day(0), "days": 2}
    )

    assert tool_statuses(events)[-1] == "error"
    assert "缺少成都的天气数据" in fake.calls[1][-1].content
    assert [n for n, _ in events][-2:] == ["delta", "done"]
    assert "error" not in [n for n, _ in events]


def test_failure_cause_is_logged_without_leaking_the_tencent_key(caplog):
    with caplog.at_level(logging.WARNING):
        run(tencent_weather(handler=lambda r: httpx.Response(500)), {"city": "成都", "start_date": day(0), "days": 2})

    assert "HTTP 500" in caplog.text  # 状态码
    assert KEY not in caplog.text


def test_tencent_api_level_error_is_logged_with_its_code(caplog):
    with caplog.at_level(logging.WARNING):
        run(
            tencent_weather({"/ws/district/v1/search": error(190, "无效的KEY")}),
            {"city": "成都", "start_date": day(0), "days": 1},
        )

    assert "190" in caplog.text and "无效的KEY" in caplog.text
    assert KEY not in caplog.text


# --- 气象预警 -----------------------------------------------------------------------


def alerting(*titles: str):
    return {
        "/ws/weather/v1/": lambda r: realtime_body(*titles)
        if r.url.params["type"] == "now"
        else weather_body()
    }


def test_current_weather_alerts_are_passed_to_the_model_so_it_can_warn_the_user():
    events, fake = run(
        tencent_weather(alerting("成都市发布暴雨黄色预警", "成都市发布大风蓝色预警")),
        {"city": "成都", "start_date": day(0), "days": 2},
    )

    result = fake.calls[1][-1].content
    assert "气象预警" in result
    assert "成都市发布暴雨黄色预警" in result and "成都市发布大风蓝色预警" in result
    assert "出行日期较远时仅供参考" in result  # 预警只反映此刻


def test_alerts_are_asked_for_with_the_alarm_field():
    seen: list = []

    run(tencent_weather(alerting("x"), seen=seen), {"city": "成都", "start_date": day(0), "days": 1})

    now = next(r for r in seen[0] if r.url.path == "/ws/weather/v1/" and r.url.params["type"] == "now")
    assert now.url.params["added_fields"] == "alarm"


def test_no_alert_line_when_there_are_none():
    _, fake = run(tencent_weather(), {"city": "成都", "start_date": day(0), "days": 2})

    assert "气象预警" not in fake.calls[1][-1].content


def test_a_failing_alert_lookup_does_not_take_the_forecast_down_with_it():
    body = {
        "/ws/weather/v1/": lambda r: error(113, "此功能未被授权")
        if r.url.params["type"] == "now"
        else weather_body()
    }

    events, fake = run(tencent_weather(body), {"city": "成都", "start_date": day(0), "days": 2})

    assert tool_statuses(events)[-1] == "done"
    assert f"{day(0)}:阴转小雨" in fake.calls[1][-1].content
