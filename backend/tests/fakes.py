"""测试共用的假天气来源(文件名不以 test_ 开头,不会被 pytest 当成测试收集)。"""

from datetime import date, timedelta

from app.weather import DayForecast, Forecast

# 测试里"出发那天"和"第二天":永远是一周以后的日期。写死的日期总有一天会变成过去,
# 而天气查询会拦截整段已经过去的日期
DAY1 = (date.today() + timedelta(days=7)).isoformat()
DAY2 = (date.today() + timedelta(days=8)).isoformat()

# 第 i 个请求的日期对应第 i 行:(天气, 最低温, 最高温, 降水概率)
TABLE = [
    ("阴", 18.1, 26.4, 20),
    ("小雨", 17.0, 22.0, 80),
    ("晴", 15.0, 24.0, 0),
    ("多云", 14.0, 21.0, 10),
]


class FakeWeather:
    """不访问任何服务:按请求的日期返回 TABLE 里的预报,并记录每次调用。"""

    def __init__(self, error: Exception | None = None, place: str = "成都,四川,中国") -> None:
        self.error = error
        self.place = place
        self.calls: list[tuple[str, str | None, int]] = []

    async def forecast(self, city: str, start_date: str | None, days: int) -> Forecast:
        self.calls.append((city, start_date, days))
        if self.error is not None:
            raise self.error
        start = date.fromisoformat(start_date) if start_date else date.today()
        wanted = [(start + timedelta(days=i)).isoformat() for i in range(days)]
        rows = [
            DayForecast(d, *TABLE[i]) for i, d in enumerate(wanted) if i < len(TABLE)
        ]
        return Forecast(
            place=self.place,
            days=rows,
            unavailable=wanted[len(TABLE):],
            source="天气通",
        )
