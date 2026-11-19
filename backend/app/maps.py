"""地图能力:MapProvider 接口、高德实现,以及让模型查景点和路程的工具。仅覆盖中国大陆。"""

import logging
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from .httpdiag import describe_http_error
from .llm import ToolSpec

logger = logging.getLogger(__name__)

Mode = Literal["walking", "transit", "driving"]
MODE_LABEL: dict[str, str] = {"walking": "步行", "transit": "公交/地铁", "driving": "驾车"}


class MapError(Exception):
    """地图查询失败(网络错误、服务返回错误、找不到地点等)。消息会交给模型,不含密钥。"""


class NoCoverageError(MapError):
    """目的地不在地图覆盖范围(中国大陆以外)。"""


@dataclass
class Place:
    name: str
    address: str
    category: str
    location: str  # "经度,纬度"


@dataclass
class Route:
    mode: Mode
    minutes: int
    distance_m: int


class MapProvider(Protocol):
    async def search_places(self, city: str, keyword: str) -> list[Place]: ...

    async def route(self, city: str, origin: str, destination: str, mode: Mode) -> Route: ...


SEARCH_PLACES_TOOL = ToolSpec(
    name="search_places",
    description=(
        "在中国大陆城市内搜索景点、餐厅等地点(高德地图数据)。"
        "境外城市会返回无覆盖,此时改用你自己的知识规划。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名,例如 成都"},
            "keyword": {"type": "string", "description": "搜索关键词,例如 景点、火锅、博物馆"},
        },
        "required": ["city", "keyword"],
    },
)

GET_ROUTE_TOOL = ToolSpec(
    name="get_route",
    description="查询同一城市内两个地点之间的路程耗时(高德地图数据),用于填写条目的 transport 和 travel_minutes。",
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名"},
            "origin": {"type": "string", "description": "起点地名"},
            "destination": {"type": "string", "description": "终点地名"},
            "mode": {
                "type": "string",
                "enum": ["walking", "transit", "driving"],
                "description": "出行方式,缺省 transit",
            },
        },
        "required": ["city", "origin", "destination"],
    },
)

NO_COVERAGE_TEXT = (
    "「{city}」不在地图覆盖范围内(仅支持中国大陆),无实时地图数据。"
    "请基于你自己的知识规划该地行程,条目 source 填 model,并把条目的 no_map_data 设为 true;"
    "回复里也要告诉用户这部分没有实时地图数据。"
)


def format_places(city: str, places: list[Place]) -> str:
    if not places:
        return f"在{city}没有搜到相关地点(数据来源:高德地图)。"
    lines = [f"{city}的搜索结果(数据来源:高德地图数据,这些条目的 source 填 map):"]
    lines += [f"- {p.name}({p.category}),{p.address}" for p in places]
    return "\n".join(lines)


def format_route(origin: str, destination: str, route: Route) -> str:
    return (
        f"{origin} → {destination}:{MODE_LABEL[route.mode]},约 {route.minutes} 分钟,"
        f"{route.distance_m} 米(数据来源:高德地图数据,条目 source 填 map)。"
    )


class AmapProvider:
    BASE = "https://restapi.amap.com"

    def __init__(self, api_key: str, client: httpx.AsyncClient | None = None) -> None:
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=10)

    async def get(self, path: str, params: dict) -> dict:
        """调用高德接口并返回 JSON。失败时记录原因(不含 key)并抛 MapError。"""
        try:
            response = await self._client.get(f"{self.BASE}{path}", params={**params, "key": self._key})
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as e:
            # 不带上原始异常文本:里面的 URL 含有 key
            logger.warning("高德请求失败 %s:%s", path, describe_http_error(e))
            raise MapError("地图服务暂时不可用") from None
        if data.get("status") != "1":
            logger.warning("高德返回错误 %s:%s(%s)", path, data.get("info"), data.get("infocode"))
            raise MapError("地图服务返回错误,请稍后重试")
        return data

    async def _locate(self, city: str, name: str | None = None) -> str:
        """返回地点坐标;城市查不到视为无覆盖。"""
        data = await self.get("/v3/geocode/geo", {"address": name or city, "city": city})
        geocodes = data.get("geocodes") or []
        if not geocodes:
            if name is None:
                raise NoCoverageError(city)
            raise MapError(f"找不到地点「{name}」")
        return geocodes[0]["location"]

    async def search_places(self, city: str, keyword: str) -> list[Place]:
        await self._locate(city)
        data = await self.get(
            "/v5/place/text",
            {"keywords": keyword, "region": city, "city_limit": "true", "page_size": 8},
        )
        return [
            Place(
                name=p.get("name", ""),
                address=p.get("address") if isinstance(p.get("address"), str) else "",
                category=str(p.get("type", "")).split(";")[0],
                location=p.get("location", ""),
            )
            for p in data.get("pois") or []
        ]

    async def route(self, city: str, origin: str, destination: str, mode: Mode) -> Route:
        await self._locate(city)  # 先确认城市在覆盖范围内
        o = await self._locate(city, origin)
        d = await self._locate(city, destination)
        params = {"origin": o, "destination": d}
        try:
            if mode == "transit":
                data = await self.get("/v3/direction/transit/integrated", {**params, "city": city})
                best = data["route"]["transits"][0]
            else:
                data = await self.get(f"/v3/direction/{mode}", params)
                best = data["route"]["paths"][0]
            return Route(
                mode=mode,
                minutes=round(int(best["duration"]) / 60),
                distance_m=int(best["distance"]),
            )
        except (KeyError, IndexError, TypeError, ValueError):
            raise MapError("没有查到可用的路线") from None
