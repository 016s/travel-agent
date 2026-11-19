"""高德天气:天气通的兜底来源(今天起 4 天,没有降水概率);没配天气通时单独使用。"""

import logging
from datetime import date, timedelta

import httpx

from fakes import ScriptedChatModel
from app.maps import AmapProvider
from app.weather import AmapWeatherProvider

from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response
from test_weather_api import setup_weather, weather_call

KEY = "test-amap-key"


def day(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def amap_casts(count: int = 4) -> list[dict]:
    return [
        {
            "date": day(i),
            "dayweather": "阴",
            "nightweather": "小雨",
            "daytemp": "15",
            "nighttemp": "9",
        }
        for i in range(count)
    ]


def amap_handler(*, mainland: bool = True, status: int = 200, seen: list[httpx.Request] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if status != 200:
            return httpx.Response(status)
        path = request.url.path
        if path.endswith("/geocode/geo"):
            if not mainland:
                return httpx.Response(200, json={"status": "1", "count": "0", "geocodes": []})
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "count": "1",
                    "geocodes": [
                        {
                            "adcode": "510100",
                            "formatted_address": "四川省成都市",
                            "level": "市",
                            "location": "104.066,30.572",
                        }
                    ],
                },
            )
        assert path.endswith("/weather/weatherInfo")
        assert request.url.params["city"] == "510100"
        assert request.url.params["extensions"] == "all"
        return httpx.Response(
            200, json={"status": "1", "forecasts": [{"city": "成都市", "casts": amap_casts()}]}
        )

    return handler


def amap_weather(handler=None) -> AmapWeatherProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler or amap_handler()))
    return AmapWeatherProvider(AmapProvider(KEY, client, retry_delay=0, min_interval=0))


def run(provider, args: dict, follow_up: list | None = None):
    fake = ScriptedChatModel([weather_call(args), *(follow_up or []), "好"])
    client = make_client(fake)
    setup_weather(provider)
    events = parse_sse(post_chat(client).text)
    return events, fake


def tool_statuses(events) -> list[str]:
    return [data["status"] for name, data in events if name == "tool"]


def test_mainland_city_forecast_comes_from_amap_with_the_resolved_place():
    events, fake = run(amap_weather(), {"city": "成都", "start_date": day(0), "days": 3})

    assert tool_statuses(events)[-1] == "done"
    result = fake.calls[1][-1].content
    assert "高德天气" in result
    assert "四川省成都市" in result  # 实际解析到的地点,便于发现查错
    assert f"{day(0)}:阴转小雨,9~15℃" in result
    assert day(2) in result and day(3) not in result  # 只返回请求的 3 天


def test_amap_forecast_is_written_into_the_itinerary_by_the_server():
    itinerary = {
        **ITINERARY,
        "start_date": day(0),
        "days": [{**ITINERARY["days"][0], "date": day(0)}],
    }
    fake = ScriptedChatModel(
        [weather_call({"city": "成都", "start_date": day(0), "days": 1}), tool_call_response(itinerary, "u1"), "好"]
    )
    client = make_client(fake)
    setup_weather(amap_weather())

    events = parse_sse(post_chat(client).text)

    weather = [d for n, d in events if n == "itinerary"][0]["days"][0]["weather"]
    assert weather == {
        "summary": "阴转小雨",
        "temp_min": 9.0,
        "temp_max": 15.0,
        "precipitation_probability": None,
        "source": "weather",
    }


def test_dates_beyond_the_four_day_window_are_listed_as_unavailable():
    events, fake = run(amap_weather(), {"city": "成都", "start_date": day(0), "days": 6})

    assert tool_statuses(events)[-1] == "done"  # 有部分数据,不算失败
    result = fake.calls[1][-1].content
    assert f"{day(3)}:阴转小雨" in result
    missing = result.split("没有天气数据")[1]
    assert day(4) in missing and day(5) in missing
    assert "超出高德天气可查询的预报范围" in missing


def test_a_range_entirely_beyond_the_window_is_reported_as_missing():
    events, fake = run(amap_weather(), {"city": "成都", "start_date": day(10), "days": 2})

    assert tool_statuses(events)[-1] == "error"
    result = fake.calls[1][-1].content
    assert "超出高德天气可查询的预报范围" in result and "缺少成都的天气数据" in result


def test_a_city_outside_mainland_china_is_reported_as_not_covered_without_asking_for_weather():
    seen: list[httpx.Request] = []

    events, fake = run(
        amap_weather(amap_handler(mainland=False, seen=seen)),
        {"city": "东京", "start_date": day(0), "days": 2},
    )

    assert tool_statuses(events)[-1] == "error"
    result = fake.calls[1][-1].content
    assert "不在高德天气覆盖范围内" in result and "缺少东京的天气数据" in result
    assert not any(r.url.path.endswith("/weather/weatherInfo") for r in seen)


def test_amap_failure_reports_missing_weather_and_chat_continues():
    events, fake = run(amap_weather(amap_handler(status=500)), {"city": "成都", "start_date": day(0), "days": 2})

    assert tool_statuses(events)[-1] == "error"
    assert "缺少成都的天气数据" in fake.calls[1][-1].content
    assert [n for n, _ in events][-2:] == ["delta", "done"]
    assert "error" not in [n for n, _ in events]


def test_failure_cause_is_logged_without_leaking_the_amap_key(caplog):
    with caplog.at_level(logging.WARNING):
        run(amap_weather(amap_handler(status=500)), {"city": "成都", "start_date": day(0), "days": 2})

    assert "HTTP 500" in caplog.text  # 状态码
    assert KEY not in caplog.text


def test_amap_api_level_error_is_logged_with_its_code(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "0", "info": "INVALID_USER_KEY", "infocode": "10001"})

    with caplog.at_level(logging.WARNING):
        run(amap_weather(handler), {"city": "成都", "start_date": day(0), "days": 1})

    assert "INVALID_USER_KEY" in caplog.text
    assert KEY not in caplog.text
