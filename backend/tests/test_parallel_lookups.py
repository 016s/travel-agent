"""同一轮里模型发起的几个查询并发执行(以前是逐个等):总耗时接近最慢的一个,而不是全部加起来。

并发只用在互不依赖的查询上。提交行程(update_itinerary)、记笔记要等本轮查询全部做完再按原顺序处理,
这样提交时能用到同一轮查到的天气、来源;结果也按模型调用的顺序一一对应,不乱。
"""

import asyncio
import time

import httpx

from app.agent import MAX_PARALLEL_LOOKUPS, MAX_PARALLEL_MEITUAN
from app.main import app, get_chat_model, get_meituan, get_weather_provider
from app.meituan import MeituanResult, MeituanSearch
from app.weather import DayForecast, Forecast, WeatherError

from fakes import DAY1, ScriptedChatModel, tool_reply
from test_chat_api import make_client, parse_sse, teardown_function as _clear  # noqa: F401
from test_itinerary_api import ITINERARY, post_chat, tool_call_response

DELAY = 0.3


class SlowWeather:
    """每次查询睡一会儿,并记录同时有几个在进行、各自什么时候开始。cities_failing 里的城市查询失败。"""

    def __init__(self, delay: float = DELAY, failing: tuple[str, ...] = ()) -> None:
        self.delay = delay
        self.failing = failing
        self.running = 0
        self.peak = 0
        self.started: list[tuple[str, float]] = []

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        self.started.append((city, time.monotonic()))
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.running -= 1
        if city in self.failing:
            raise WeatherError(f"{city}的天气服务出错了")
        return Forecast(place=city, days=[DayForecast(start_date or DAY1, f"{city}晴", 10, 20, 5)], unavailable=[], source="天气通")


def weather_calls(*cities: str):
    return tool_reply(*[(f"w{i}", "get_weather", {"city": c, "start_date": DAY1, "days": 1}) for i, c in enumerate(cities)])


def run(fake: ScriptedChatModel, weather) -> tuple[float, list, ScriptedChatModel]:
    client = make_client(fake)
    app.dependency_overrides[get_weather_provider] = lambda: weather
    t = time.monotonic()
    events = parse_sse(post_chat(client).text)
    return time.monotonic() - t, events, fake


def weather_results(fake: ScriptedChatModel, call_index: int) -> list[str]:
    return [m.content for m in fake.calls[call_index] if getattr(m, "name", None) == "get_weather"]


def test_queries_in_the_same_round_run_at_the_same_time_not_one_after_another():
    delay = 0.6  # 每个查询 0.6 秒:串行至少 1.8 秒;并发约 0.6 秒加上请求本身的固定开销(约 0.3 秒)
    weather = SlowWeather(delay=delay)
    fake = ScriptedChatModel([weather_calls("成都", "重庆", "西安"), "好"])

    elapsed, _, _ = run(fake, weather)

    assert weather.peak == 3  # 三个同时在进行
    assert elapsed < delay * 2 + 0.3  # 远小于串行的 1.8 秒
    starts = [t for _, t in weather.started]
    assert max(starts) - min(starts) < delay / 2  # 几乎同时开始,不是等前一个结束


def test_results_come_back_in_the_order_the_model_asked_even_if_they_finish_out_of_order():
    class Reversed(SlowWeather):
        async def forecast(self, city, start_date, days):
            self.delay = {"成都": 0.3, "重庆": 0.1, "西安": 0.2}[city]  # 先问的最慢
            return await super().forecast(city, start_date, days)

    fake = ScriptedChatModel([weather_calls("成都", "重庆", "西安"), "好"])

    run(fake, Reversed())

    texts = weather_results(fake, 1)
    assert [("成都" in t, "重庆" in t, "西安" in t) for t in texts] == [(True, False, False), (False, True, False), (False, False, True)]
    ids = [m.tool_call_id for m in fake.calls[1] if getattr(m, "name", None) == "get_weather"]
    assert ids == ["w0", "w1", "w2"]


def test_one_failing_query_does_not_stop_the_others():
    weather = SlowWeather(failing=("重庆",))
    fake = ScriptedChatModel([weather_calls("成都", "重庆", "西安"), "好"])

    _, events, _ = run(fake, weather)

    texts = weather_results(fake, 1)
    assert "成都晴" in texts[0] and "西安晴" in texts[2]
    assert "错误" in texts[1] and "重庆" in texts[1]
    statuses = sorted(d["status"] for n, d in events if n == "tool")
    assert statuses == ["done", "done", "error", "running", "running", "running"]


def test_the_number_of_queries_running_at_once_is_capped():
    weather = SlowWeather(delay=0.1)
    cities = [f"城市{i}" for i in range(MAX_PARALLEL_LOOKUPS + 3)]
    fake = ScriptedChatModel([weather_calls(*cities), "好"])

    run(fake, weather)

    assert weather.peak == MAX_PARALLEL_LOOKUPS
    assert len(weather_results(fake, 1)) == len(cities)  # 超出上限的排队,一个不丢


def test_submitting_the_itinerary_waits_for_the_lookups_in_the_same_message_even_if_it_is_listed_first():
    weather = SlowWeather()
    submitted = {**ITINERARY, "start_date": DAY1}
    # 模型把提交排在查询前面:以前提交时还没有天气,现在要等查询做完
    first = tool_reply(("u1", "update_itinerary", submitted), ("w0", "get_weather", {"city": "成都", "start_date": DAY1, "days": 1}))
    fake = ScriptedChatModel([first, "好"])

    _, events, fake = run(fake, weather)

    update = [d for n, d in events if n == "itinerary"][-1]
    day = next(d for d in update["days"] if d.get("date") == DAY1)
    assert day["weather"]["summary"] == "成都晴"
    names = [m.name for m in fake.calls[1] if getattr(m, "name", None) in ("update_itinerary", "get_weather")]
    assert names == ["update_itinerary", "get_weather"]  # 结果仍按模型调用的顺序


class SlowMeituan:
    def __init__(self) -> None:
        self.running = 0
        self.peak = 0

    async def query(self, city: str, query: str) -> MeituanResult:
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(0.1)
        finally:
            self.running -= 1
        return MeituanResult(text=f"{query}的结果", links=[])


def test_meituan_queries_have_their_own_lower_limit_because_each_is_slow_and_rate_limited():
    meituan = SlowMeituan()
    calls = tool_reply(*[(f"m{i}", "search_meituan", {"city": "成都", "query": f"第{i}家"}) for i in range(5)])
    fake = ScriptedChatModel([calls, "好"])
    client = make_client(fake)
    app.dependency_overrides[get_meituan] = lambda: meituan

    parse_sse(post_chat(client).text)

    assert meituan.peak == MAX_PARALLEL_MEITUAN
    results = [m.content for m in fake.calls[1] if getattr(m, "name", None) == "search_meituan"]
    assert len(results) == 5 and all(f"第{i}家" in r for i, r in enumerate(results))
