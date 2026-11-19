"""地图能力:MapProvider 接口、高德实现,以及让模型查景点和路程的工具。

高德只覆盖中国大陆(港澳有数据,台湾没有景点数据),本项目是国内旅游助理,不接境外地图。"""

import asyncio
import logging
import time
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

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code  # 高德 infocode,例如 "10021"


class NoCoverageError(MapError):
    """目的地没有地图数据:境外,或境内但高德没有数据的地方(如台湾)。"""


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
        "在中国境内城市搜索景点、餐厅等地点(高德地图数据)。"
        "台湾等没有数据的地方,以及境外城市,会返回无实时地图数据。"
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
    "「{city}」无实时地图数据。"
    "如果它在中国境内(例如台湾):基于你自己的知识规划,条目 source 填 model,并把条目的 no_map_data "
    "设为 true,回复里告诉用户这部分没有实时地图数据;"
    "如果它在境外:不要规划这个行程,告诉用户目前只支持国内行程,并推荐几个风格相近的国内目的地。"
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


# 地理编码结果里 level 属于这些,才是"一个城市";境外地名常被解析成国内同名的
# 村庄/乡镇/兴趣点(东京→广西某村,大阪→内蒙古某镇),这些要当作无覆盖。
CITY_LEVELS = {"省", "市", "区县"}
# 触发"每秒请求数超限"时短暂等待后重试(个人 Key 的并发额度很低)
RATE_LIMIT_CODES = {"10021", "10019"}
GEOCODE_ENGINE_ERROR = "30001"  # 境外地名(巴黎、纽约……)会返回它,等同于查不到


@dataclass
class CityLocation:
    location: str  # "经度,纬度"
    adcode: str
    address: str  # 实际解析到的地点,如 "四川省成都市"
    level: str = "市"

    @property
    def region_prefix(self) -> str:
        """区域内地点的 adcode 都以它开头:省/直辖市取前 2 位,市和区县取前 4 位(区县可查整个市)。"""
        return self.adcode[:2] if self.level == "省" else self.adcode[:4]

    def contains(self, adcode: object) -> bool:
        """地点的 adcode 是否在这个区域内。没有 adcode 时无法判断,按在区域内处理。"""
        return not isinstance(adcode, str) or not adcode or adcode.startswith(self.region_prefix)


class AmapProvider:
    BASE = "https://restapi.amap.com"
    MAX_ATTEMPTS = 3

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        retry_delay: float = 0.6,
        min_interval: float = 0.35,
    ) -> None:
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=10)
        self._retry_delay = retry_delay
        # 个人 Key 的每秒额度很低,请求之间留出间隔,而不是撞上限流再重试
        self._min_interval = min_interval
        self._gate = asyncio.Lock()
        self._last_request = 0.0
        self._cities: dict[str, CityLocation] = {}  # 城市名 -> 定位,避免重复请求
        self._places: dict[tuple[str, str], str] = {}  # (城市, 地点名) -> 坐标

    async def _throttle(self) -> None:
        async with self._gate:
            wait = self._min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()

    async def get(self, path: str, params: dict) -> dict:
        """调用高德接口并返回 JSON。失败时记录原因(不含 key)并抛 MapError。"""
        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            await self._throttle()
            try:
                response = await self._client.get(
                    f"{self.BASE}{path}", params={**params, "key": self._key}
                )
                response.raise_for_status()
                data = response.json()
            except (httpx.HTTPError, ValueError) as e:
                # 不带上原始异常文本:里面的 URL 含有 key
                logger.warning("高德请求失败 %s:%s", path, describe_http_error(e))
                raise MapError("地图服务暂时不可用") from None
            if data.get("status") == "1":
                return data
            code = str(data.get("infocode") or "")
            logger.warning("高德返回错误 %s:%s(%s)", path, data.get("info"), code)
            if code in RATE_LIMIT_CODES and attempt < self.MAX_ATTEMPTS:
                await asyncio.sleep(self._retry_delay * attempt)
                continue
            raise MapError("地图服务返回错误,请稍后重试", code=code)
        raise AssertionError("unreachable")  # pragma: no cover

    async def locate_city(self, city: str) -> CityLocation:
        """定位一个城市;不是中国大陆的城市(含境外同名的小地方)抛 NoCoverageError。"""
        if city in self._cities:
            return self._cities[city]
        try:
            data = await self.get("/v3/geocode/geo", {"address": city})
        except MapError as e:
            if e.code == GEOCODE_ENGINE_ERROR:
                raise NoCoverageError(city) from None
            raise
        geocodes = data.get("geocodes") or []
        first = geocodes[0] if geocodes else {}
        adcode = first.get("adcode")
        if first.get("level") not in CITY_LEVELS or not isinstance(adcode, str) or not adcode:
            raise NoCoverageError(city)
        located = CityLocation(
            location=first["location"],
            adcode=adcode,
            address=first.get("formatted_address") or city,
            level=first["level"],
        )
        self._cities[city] = located
        return located

    async def _locate_place(self, city: CityLocation, name: str) -> str:
        """返回城市内某个地点(景点、地标)的坐标;解析到别的区域的同名地点视为找不到。"""
        key = (city.adcode, name)
        if key in self._places:
            return self._places[key]
        data = await self.get("/v3/geocode/geo", {"address": name, "city": city.adcode})
        geocodes = data.get("geocodes") or []
        if not geocodes or not city.contains(geocodes[0].get("adcode")):
            raise MapError(f"找不到地点「{name}」")
        self._places[key] = geocodes[0]["location"]
        return geocodes[0]["location"]

    async def search_places(self, city: str, keyword: str) -> list[Place]:
        located = await self.locate_city(city)
        data = await self.get(
            "/v5/place/text",
            {"keywords": keyword, "region": city, "city_limit": "true", "page_size": 8},
        )
        pois = data.get("pois") or []
        # 高德没有台湾等地区的兴趣点数据,会悄悄回退成别处的结果(搜台北返回北京的故宫),
        # 只保留真正在所查区域内的;全都不在,说明这个区域没有地图数据
        inside = [p for p in pois if located.contains(p.get("adcode"))]
        if pois and not inside:
            raise NoCoverageError(city)
        return [
            Place(
                name=p.get("name", ""),
                address=p.get("address") if isinstance(p.get("address"), str) else "",
                category=str(p.get("type", "")).split(";")[0],
                location=p.get("location", ""),
            )
            for p in inside
        ]

    async def route(self, city: str, origin: str, destination: str, mode: Mode) -> Route:
        located = await self.locate_city(city)  # 先确认城市在覆盖范围内
        o = await self._locate_place(located, origin)
        d = await self._locate_place(located, destination)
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
