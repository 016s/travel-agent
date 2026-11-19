"""结构化行程的数据模型,以及让模型生成/修改行程的 update_itinerary 工具。"""

from typing import Literal

from pydantic import BaseModel, Field

from .llm import ToolSpec

Period = Literal["morning", "afternoon", "evening"]
# map = 地图数据,weather = 天气服务,model = 模型知识
Source = Literal["map", "weather", "model"]


class ItineraryItem(BaseModel):
    period: Period
    place: str
    description: str = ""
    transport: str | None = None
    travel_minutes: int | None = Field(default=None, ge=0)
    source: Source
    # 境外等没有实时地图数据的条目:内容来自模型知识,面板上会标注"无实时地图数据"
    no_map_data: bool = False


class DayWeather(BaseModel):
    summary: str
    temp_min: float | None = None
    temp_max: float | None = None
    precipitation_probability: int | None = Field(default=None, ge=0, le=100)
    source: Literal["weather"] = "weather"  # 天气只来自天气服务


class ItineraryDay(BaseModel):
    day: int = Field(ge=1)
    date: str | None = None
    weather: DayWeather | None = None  # 来自 get_weather 工具的当天预报;查不到时留空,不要编造
    items: list[ItineraryItem] = Field(default_factory=list)


class Itinerary(BaseModel):
    destination: str
    start_date: str | None = None
    travelers: int | None = Field(default=None, ge=1)
    budget_level: str | None = None
    # 用户没说、由模型按默认值补上的信息(天数、人数、预算、日期等),每条一句话
    assumptions: list[str] = Field(default_factory=list)
    days: list[ItineraryDay] = Field(default_factory=list)


UPDATE_ITINERARY_TOOL = ToolSpec(
    name="update_itinerary",
    description=(
        "创建或修改用户的行程。每次调用都传入完整的最新行程(会整体替换面板上的旧行程)。"
        "每个条目必须标明数据来源 source:map=地图数据,weather=天气服务,model=你自己的知识。"
        "period 取 morning/afternoon/evening。"
    ),
    parameters=Itinerary.model_json_schema(),
)
