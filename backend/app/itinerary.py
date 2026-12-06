"""结构化行程的数据模型,以及让模型生成/修改行程的 update_itinerary 工具。"""

from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_serializer

from .llm import ToolSpec

Period = Literal["morning", "afternoon", "evening"]
# map = 地图数据,weather = 天气服务,model = 模型知识
Source = Literal["map", "weather", "model"]


class ItineraryItem(BaseModel):
    period: Period
    # 用户在面板里起的时段名(如"夜宵")。有它的条目不参与上午/下午/晚上的自动排序,停在用户放的位置;
    # period 仍须是三个之一,只为兼容。没有设置时整个字段不输出
    period_label: str | None = Field(
        default=None,
        description=(
            "用户自定义的时段名,如「夜宵」。已有条目原样保留;新增条目除非用户明确要求自定义时段,不要填。"
        ),
    )
    place: str
    description: str = ""
    transport: str | None = None
    travel_minutes: int | None = Field(default=None, ge=0)
    source: Source
    # 没有实时地图数据的条目(如台湾、没配高德):内容来自模型知识,面板上会标注"无实时地图数据"
    no_map_data: bool = False
    # 以下两个是用户在面板里编辑留下的标记,由服务端维护,不让模型填写(见 with_user_marks):
    # user_edited = 条目是用户手动写或改过的;stale = 用户改动后,条目里的路程等工具数据可能已不准
    user_edited: bool | None = None
    stale: bool | None = None

    @field_validator("period_label")
    @classmethod
    def _blank_label_is_none(cls, v: str | None) -> str | None:
        v = v.strip() if v else None
        return v or None

    @model_serializer(mode="wrap")
    def _omit_unset_marks(self, handler):
        """没设置的面板标记不输出,这样没有用户改动的行程和以前的序列化结果完全一样。"""
        data = handler(self)
        for key in ("period_label", "user_edited", "stale"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class DayWeather(BaseModel):
    summary: str
    temp_min: float | None = None
    temp_max: float | None = None
    precipitation_probability: int | None = Field(default=None, ge=0, le=100)
    source: Literal["weather"] = "weather"  # 天气只来自天气服务


class ItineraryDay(BaseModel):
    day: int = Field(ge=1)
    date: str | None = None
    # 由服务端按日期从 get_weather 的结果填入;模型提交的值会被丢弃,查不到时为空
    weather: DayWeather | None = None
    items: list[ItineraryItem] = Field(default_factory=list)


class Itinerary(BaseModel):
    destination: str
    start_date: str | None = None
    travelers: int | None = Field(default=None, ge=1)
    budget_level: str | None = None
    # 用户没说、由模型按默认值补上的信息(天数、人数、预算、日期等),每条一句话
    assumptions: list[str] = Field(default_factory=list)
    days: list[ItineraryDay] = Field(default_factory=list)


def day_date(itinerary: "Itinerary", day: ItineraryDay) -> str | None:
    """这一天的日期:优先用 day.date,否则由 start_date 和第几天推出。"""
    if day.date:
        return day.date
    if itinerary.start_date:
        try:
            return (date.fromisoformat(itinerary.start_date) + timedelta(days=day.day - 1)).isoformat()
        except ValueError:
            return None
    return None


def weather_by_date(itinerary: "Itinerary") -> dict[str, DayWeather]:
    result: dict[str, DayWeather] = {}
    for day in itinerary.days:
        key = day_date(itinerary, day)
        if key and day.weather:
            result[key] = day.weather
    return result


def with_weather(itinerary: "Itinerary", weather: dict[str, DayWeather]) -> "Itinerary":
    """用 weather(日期 -> 预报)重写每一天的天气:有预报就填入,没有就清空,不信任模型写的值。"""
    days = []
    for day in itinerary.days:
        key = day_date(itinerary, day)
        days.append(day.model_copy(update={"weather": weather.get(key) if key else None}))
    return itinerary.model_copy(update={"days": days})


def without_map_claims(itinerary: "Itinerary") -> "Itinerary":
    """没有地图工具时:所有条目都只能来自模型知识,并标注无实时地图数据。"""
    days = [
        day.model_copy(
            update={
                "items": [
                    item.model_copy(update={"source": "model", "no_map_data": True}) for item in day.items
                ]
            }
        )
        for day in itinerary.days
    ]
    return itinerary.model_copy(update={"days": days})


def with_verified_travel(
    itinerary: "Itinerary", route_minutes: set[int], current: "Itinerary | None"
) -> "Itinerary":
    """source=map 的条目,交通方式和耗时必须来自地图查询,否则清空。

    可信的耗时有两种:本轮 get_route 返回的(route_minutes),以及面板上已有行程里
    同一个地点、同样数值的(编辑时不必重新查询)。source=model 的条目本来就标明了
    是模型知识,估算值保留。
    """
    carried = {
        (item.place, item.travel_minutes)
        for day in (current.days if current else [])
        for item in day.items
        if item.source == "map" and item.travel_minutes is not None
    }
    days = []
    for day in itinerary.days:
        items = []
        for item in day.items:
            unverified = (
                item.source == "map"
                and item.travel_minutes is not None
                and item.travel_minutes not in route_minutes
                and (item.place, item.travel_minutes) not in carried
            )
            items.append(
                item.model_copy(update={"transport": None, "travel_minutes": None})
                if unverified
                else item
            )
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


def same_item_layout(a: "Itinerary", b: "Itinerary") -> bool:
    """两份行程的目的地、每天有哪些条目、什么顺序是否完全一样(不看路程等其他内容)。"""

    def layout(it: "Itinerary"):
        return it.destination, [(d.day, [i.place for i in d.items]) for d in it.days]

    return layout(a) == layout(b)


def with_user_text_kept(itinerary: "Itinerary", current: "Itinerary") -> "Itinerary":
    """用户改过的条目,地点和描述用面板上的原文写回(两份行程的条目布局必须一样,见 same_item_layout)。"""
    days = []
    for day, old_day in zip(itinerary.days, current.days):
        items = [
            item.model_copy(update={"place": old.place, "description": old.description})
            if old.user_edited
            else item
            for item, old in zip(day.items, old_day.items)
        ]
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


def with_stale_cleared(itinerary: "Itinerary", routes: dict[str, set[int]]) -> "Itinerary":
    """「待更新」的条目更新过了就不再待更新:这个条目的耗时是本轮 get_route 重新查到的
    (routes:终点 -> 本轮查到过的耗时)。模型自己写的数字不算:没有查询依据的,「待更新」保留。"""
    days = []
    for day in itinerary.days:
        items = []
        for item in day.items:
            refreshed = item.travel_minutes is not None and item.travel_minutes in routes.get(item.place, ())
            items.append(item.model_copy(update={"stale": None}) if item.stale and refreshed else item)
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


def with_user_marks(itinerary: "Itinerary", current: "Itinerary | None") -> "Itinerary":
    """面板编辑留下的标记以服务端为准:模型提交的行程里,user_edited / stale 一律丢弃,
    再按"同一个地点"从当前行程里带回来;period_label 模型没写就沿用当前的,写了就用模型的。

    current 为 None(新行程,或目的地变了)时没有可带的,标记全部清空。
    同一地点出现多次时按先后顺序一一对应,不会让一个标记被两个条目重复领走。
    """
    pool: dict[str, list[ItineraryItem]] = {}
    for day in current.days if current else []:
        for item in day.items:
            pool.setdefault(item.place, []).append(item)

    days = []
    for day in itinerary.days:
        items = []
        for item in day.items:
            matches = pool.get(item.place)
            old = matches.pop(0) if matches else None
            update: dict = {
                "user_edited": old.user_edited if old else None,
                "stale": old.stale if old else None,
            }
            if old and item.period_label is None:
                update["period_label"] = old.period_label
            items.append(item.model_copy(update=update))
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


def _tool_parameters() -> dict:
    """update_itinerary 的参数 schema。weather、user_edited、stale 由服务端维护,不让模型看到这些字段。"""
    schema = Itinerary.model_json_schema()
    schema["$defs"]["ItineraryDay"]["properties"].pop("weather", None)
    schema["$defs"].pop("DayWeather", None)
    for mark in ("user_edited", "stale"):
        schema["$defs"]["ItineraryItem"]["properties"].pop(mark, None)
    return schema


UPDATE_ITINERARY_TOOL = ToolSpec(
    name="update_itinerary",
    description=(
        "创建或修改用户的行程。每次调用都传入完整的最新行程(会整体替换面板上的旧行程)。"
        "每个条目必须标明数据来源 source:map=地图数据,weather=天气服务,model=你自己的知识。"
        "period 取 morning/afternoon/evening。每天的天气由系统自动填入,不需要你写。"
    ),
    parameters=_tool_parameters(),
)
