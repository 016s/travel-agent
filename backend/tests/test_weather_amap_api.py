import logging
from datetime import date, timedelta

import httpx

from app.llm import FakeLLMClient
from app.maps import AmapProvider
from app.weather import AmapWeatherProvider, FallbackWeatherProvider, OpenMeteoProvider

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


def amap_handler(*, mainland: bool = True, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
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
                        {"adcode": "510100", "formatted_address": "四川省成都市", "level": "市", "location": "104.066,30.572"}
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


def open_meteo_handler(seen: list[httpx.Request], *, fail: Exception | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if fail is not None:
            raise fail
        if "geocoding" in request.url.host:
            return httpx.Response(
                200,
                json={"results": [{"name": "东京", "latitude": 35.69, "longitude": 139.69, "country": "日本"}]},
            )
        start = date.fromisoformat(request.url.params["start_date"])
        end = date.fromisoformat(request.url.params["end_date"])
        dates = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
        n = len(dates)
        return httpx.Response(
            200,
            json={
                "daily": {
                    "time": dates,
                    "weather_code": [0] * n,
                    "temperature_2m_max": [30.0] * n,
                    "temperature_2m_min": [20.0] * n,
                    "precipitation_probability_max": [10] * n,
                }
            },
        )

    return handler


def providers(amap=None, open_meteo=None) -> tuple[FallbackWeatherProvider, list[httpx.Request]]:
    om_seen: list[httpx.Request] = []
    amap_client = httpx.AsyncClient(transport=httpx.MockTransport(amap or amap_handler()))
    om_client = httpx.AsyncClient(transport=httpx.MockTransport(open_meteo or open_meteo_handler(om_seen)))
    provider = FallbackWeatherProvider(
        AmapWeatherProvider(AmapProvider(KEY, amap_client)), OpenMeteoProvider(om_client)
    )
    return provider, om_seen


def run(provider, args: dict, follow_up: list | None = None):
    fake = FakeLLMClient([weather_call(args), *(follow_up or []), "好"])
    client = make_client(fake)
    setup_weather(provider)
    events = parse_sse(post_chat(client).text)
    return events, fake


def tool_statuses(events) -> list[str]:
    return [data["status"] for name, data in events if name == "tool"]


def test_mainland_city_forecast_comes_from_amap_without_touching_open_meteo():
    provider, om_seen = providers()

    events, fake = run(provider, {"city": "成都", "start_date": day(0), "days": 3})

    assert tool_statuses(events)[-1] == "done"
    result = fake.calls[1][-1].content
    assert "高德天气" in result
    assert "四川省成都市" in result  # 实际解析到的地点,便于发现查错
    assert f"{day(0)}:阴转小雨,9~15℃" in result
    assert day(2) in result and day(3) not in result  # 只返回请求的 3 天
    assert om_seen == []


def test_amap_forecast_is_written_into_the_itinerary_by_the_server():
    provider, _ = providers()
    itinerary = {
        **ITINERARY,
        "start_date": day(0),
        "days": [{**ITINERARY["days"][0], "date": day(0)}],
    }
    fake = FakeLLMClient([weather_call({"city": "成都", "start_date": day(0), "days": 1}), tool_call_response(itinerary, "u1"), "好"])
    client = make_client(fake)
    setup_weather(provider)

    events = parse_sse(post_chat(client).text)

    weather = [d for n, d in events if n == "itinerary"][0]["days"][0]["weather"]
    assert weather == {
        "summary": "阴转小雨",
        "temp_min": 9.0,
        "temp_max": 15.0,
        "precipitation_probability": None,
        "source": "weather",
    }


def test_dates_beyond_the_amap_window_are_filled_from_open_meteo():
    provider, om_seen = providers()

    events, fake = run(provider, {"city": "成都", "start_date": day(0), "days": 6})

    assert tool_statuses(events)[-1] == "done"
    result = fake.calls[1][-1].content
    assert f"{day(1)}:阴转小雨" in result  # 高德优先
    assert f"{day(5)}:晴" in result  # 第 5 天起由 Open-Meteo 补上(WMO 0 = 晴)
    assert "没有天气数据" not in result
    assert "高德天气" in result and "Open-Meteo" in result


def test_open_meteo_unreachable_keeps_amap_days_and_lists_the_rest_as_unavailable():
    seen: list[httpx.Request] = []
    provider, _ = providers(open_meteo=open_meteo_handler(seen, fail=httpx.ConnectTimeout("timed out")))

    events, fake = run(provider, {"city": "成都", "start_date": day(0), "days": 6})

    assert tool_statuses(events)[-1] == "done"  # 有部分数据,不算失败
    result = fake.calls[1][-1].content
    assert f"{day(3)}:阴转小雨" in result
    assert "没有天气数据" in result
    assert day(4) in result.split("没有天气数据")[1] and day(5) in result.split("没有天气数据")[1]
    assert "高德天气" in result and "4 天" in result


def test_overseas_city_is_looked_up_on_open_meteo():
    provider, om_seen = providers(amap=amap_handler(mainland=False))

    events, fake = run(provider, {"city": "东京", "start_date": day(0), "days": 2})

    assert tool_statuses(events)[-1] == "done"
    result = fake.calls[1][-1].content
    assert "Open-Meteo" in result and "东京" in result
    assert any("geocoding" in r.url.host for r in om_seen)


def test_amap_failure_falls_back_to_open_meteo():
    om_seen: list[httpx.Request] = []

    def open_meteo(request: httpx.Request) -> httpx.Response:
        return open_meteo_handler(om_seen)(request)

    provider, _ = providers(amap=amap_handler(status=500), open_meteo=open_meteo)

    events, fake = run(provider, {"city": "成都", "start_date": day(0), "days": 2})

    assert tool_statuses(events)[-1] == "done"
    assert "Open-Meteo" in fake.calls[1][-1].content


def test_both_services_failing_reports_missing_weather_and_chat_continues():
    om_seen: list[httpx.Request] = []
    provider, _ = providers(
        amap=amap_handler(status=500),
        open_meteo=open_meteo_handler(om_seen, fail=httpx.ConnectTimeout("timed out")),
    )

    events, fake = run(provider, {"city": "成都", "start_date": day(0), "days": 2})

    assert tool_statuses(events)[-1] == "error"
    assert "缺少成都的天气数据" in fake.calls[1][-1].content
    assert [n for n, _ in events][-2:] == ["delta", "done"]


def test_failure_causes_are_logged_without_leaking_the_amap_key(caplog):
    om_seen: list[httpx.Request] = []
    provider, _ = providers(
        amap=amap_handler(status=500),
        open_meteo=open_meteo_handler(om_seen, fail=httpx.ConnectTimeout("timed out")),
    )

    with caplog.at_level(logging.WARNING):
        run(provider, {"city": "成都", "start_date": day(0), "days": 2})

    assert "HTTP 500" in caplog.text  # 高德:状态码
    assert "ConnectTimeout" in caplog.text  # Open-Meteo:异常类型
    assert "api.open-meteo.com" in caplog.text  # 看得出是哪个服务
    assert KEY not in caplog.text


def test_amap_api_level_error_is_logged_with_its_code(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "0", "info": "INVALID_USER_KEY", "infocode": "10001"})

    om_seen: list[httpx.Request] = []
    provider, _ = providers(amap=handler, open_meteo=open_meteo_handler(om_seen))

    with caplog.at_level(logging.WARNING):
        run(provider, {"city": "成都", "start_date": day(0), "days": 1})

    assert "INVALID_USER_KEY" in caplog.text
    assert KEY not in caplog.text


def test_default_weather_source_depends_on_whether_an_amap_key_is_configured(monkeypatch):
    import app.main as main

    monkeypatch.setattr(main, "_weather", None)
    monkeypatch.setattr(main, "_maps", None)
    monkeypatch.delenv("WEATHER_MCP_URL", raising=False)  # 本机 .env 里配了的话,结果就不一样了
    monkeypatch.delenv("AMAP_API_KEY", raising=False)
    assert isinstance(main.get_weather_provider(), OpenMeteoProvider)

    monkeypatch.setattr(main, "_weather", None)
    monkeypatch.setenv("AMAP_API_KEY", KEY)
    assert isinstance(main.get_weather_provider(), FallbackWeatherProvider)
