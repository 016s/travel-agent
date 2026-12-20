"""地图能力:MapProvider 接口、腾讯地图实现,以及让模型查景点、路程、周边、跨城交通的工具。

数据来自腾讯位置服务 WebService API(接口说明见「api-docs/腾讯地图Web服务API_Markdown」)。
本项目是国内旅游助理,不接境外地图;台湾使用另一套坐标系,按「没有实时地图数据」处理。

和高德不同的几点,改这里时要小心:
- 坐标一律是 GCJ-02,字符串写成「纬度,经度」(高德是「经度,纬度」)。
- 路线规划的 duration 单位是分钟,距离矩阵的 duration 单位是秒。
- 个人开发者的额度很紧:地点搜索每天 200 次,而关键词提示、地理编码、路线、天气各 6000 次,
  每秒并发 5。所以把地名解析成坐标用关键词提示(额度大),只有「搜景点」「搜周边」才用地点搜索。
"""

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Literal, Protocol

import httpx

from .httpdiag import describe_http_error
from .llm import ToolSpec

logger = logging.getLogger(__name__)

Mode = Literal["walking", "transit", "driving", "bicycling"]
MODE_LABEL: dict[str, str] = {
    "walking": "步行",
    "transit": "公交/地铁",
    "driving": "驾车",
    "bicycling": "骑行",
}
# 距离矩阵支持的方式(没有公交)
MatrixMode = Literal["driving", "walking", "bicycling"]
MATRIX_MODES = ("driving", "walking", "bicycling")
MATRIX_MAX_PLACES = 6  # 6 个地点 = 30 对
# 距离矩阵的并发额度按「起终点对数」计:个人 Key 每秒 5 对,一次请求超过 5 对就报 120(真实验证过:
# 1×5 成功,1×6、2×3 失败)。额度不够一次算完时,改成每个起点一个请求,每个请求不超过这么多对
MATRIX_PAIRS_PER_REQUEST = 5
NEARBY_MAX_RADIUS = 1000  # 地点搜索的周边半径上限(米)
SOURCE_NAME = "腾讯地图数据"


class MapError(Exception):
    """地图查询失败(网络错误、服务返回错误、找不到地点等)。消息会交给模型,不含密钥。"""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code  # 腾讯返回的 status,例如 "121"


class NoCoverageError(MapError):
    """目的地没有地图数据:境外,或境内但没有数据的地方(如台湾)。"""


class PlaceNotFoundError(MapError):
    """解析不出这个地点的坐标(没有这个地名,或解析到了别的区域)。和额度用完、网络错误不同:换个地点就行。"""


class AreaTooBroadError(MapError):
    """查询范围太大,换成更具体的地方就能查(如省)。消息直接告诉模型怎么改,不当成「没有数据」。"""


@dataclass
class Place:
    name: str
    address: str
    category: str
    location: str  # "纬度,经度"
    poi_id: str = ""
    tel: str = ""
    distance_m: int | None = None  # 周边搜索时到中心点的直线距离


@dataclass
class Route:
    mode: Mode
    minutes: int
    distance_m: int
    toll_yuan: float | None = None  # 驾车:高速过路费
    fare_yuan: float | None = None  # 公交/地铁:预估票价


@dataclass
class TravelMatrix:
    mode: MatrixMode
    names: list[str]
    # minutes[i][j] 是 names[i] 到 names[j] 的耗时(分钟);算不出来(附近没有路)时为 None
    minutes: list[list[int | None]]
    meters: list[list[int | None]]


@dataclass
class IntercityOption:
    minutes: int
    distance_m: int
    price_yuan: float | None
    legs: list[str]  # 每一段的文字说明,如「火车 G8501 成都东→重庆北 08:12→09:50」


@dataclass
class Nearby:
    center: str  # 中心地点名
    places: list[Place]


class MapProvider(Protocol):
    async def search_places(self, city: str, keyword: str) -> list[Place]: ...

    async def search_nearby(self, city: str, place: str, keyword: str, radius: int) -> Nearby: ...

    async def route(self, city: str, origin: str, destination: str, mode: Mode) -> Route: ...

    async def travel_matrix(self, city: str, places: list[str], mode: MatrixMode) -> TravelMatrix: ...

    async def intercity(self, origin_city: str, destination_city: str) -> list[IntercityOption]: ...


SEARCH_PLACES_TOOL = ToolSpec(
    name="search_places",
    description=(
        "在中国境内城市搜索景点、餐厅、酒店等地点(腾讯地图数据)。"
        "台湾等没有数据的地方,以及境外城市,会返回无实时地图数据。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名,例如 成都"},
            "keyword": {"type": "string", "description": "搜索关键词,只能写一个,例如 景点、火锅、博物馆"},
        },
        "required": ["city", "keyword"],
    },
)

SEARCH_NEARBY_TOOL = ToolSpec(
    name="search_nearby",
    description=(
        "搜索某个地点周边的餐厅、酒店、厕所、停车场等(腾讯地图数据),结果带到中心点的距离。"
        "用于安排「景点附近吃什么、住哪里」。只搜 1 公里以内,更远的请用 search_places。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名,例如 成都"},
            "place": {"type": "string", "description": "中心地点名,例如 宽窄巷子"},
            "keyword": {"type": "string", "description": "要找的东西,只能写一个,例如 火锅、酒店、公共厕所"},
            "radius": {
                "type": "integer",
                "description": f"搜索半径(米),缺省和最大都是 {NEARBY_MAX_RADIUS}",
            },
        },
        "required": ["city", "place", "keyword"],
    },
)

GET_ROUTE_TOOL = ToolSpec(
    name="get_route",
    description=(
        "查询同一城市内两个地点之间的路程耗时(腾讯地图数据),用于填写条目的 travel(从这个条目到当天下一个条目的路程)。"
        "驾车会附带高速过路费,公交/地铁会附带预估票价。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名"},
            "origin": {"type": "string", "description": "起点地名"},
            "destination": {"type": "string", "description": "终点地名"},
            "mode": {
                "type": "string",
                "enum": ["walking", "transit", "driving", "bicycling"],
                "description": "出行方式,缺省 transit",
            },
        },
        "required": ["city", "origin", "destination"],
    },
)

GET_TRAVEL_MATRIX_TOOL = ToolSpec(
    name="get_travel_matrix",
    description=(
        "一次查出同一城市里几个地点两两之间的耗时和距离(腾讯地图数据),用来判断一天里先去哪个、后去哪个更顺路。"
        f"最多 {MATRIX_MAX_PLACES} 个地点。注意:这里不含公交,条目的 travel "
        "仍要用 get_route 查,这个工具只用来排顺序。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "城市名"},
            "places": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 2,
                "maxItems": MATRIX_MAX_PLACES,
                "description": "地点名列表",
            },
            "mode": {
                "type": "string",
                "enum": list(MATRIX_MODES),
                "description": "出行方式,缺省 driving",
            },
        },
        "required": ["city", "places"],
    },
)

GET_INTERCITY_ROUTE_TOOL = ToolSpec(
    name="get_intercity_route",
    description=(
        "查询两个城市之间的公共交通(火车、长途换乘),返回车次、发到时间、耗时和票价(腾讯地图数据)。"
        "用于回答用户问的「A 城到 B 城怎么去」(不用来排多城市行程,行程一次只规划一个城市)。同一城市内的路程用 get_route。"
        "车次和票价会变,告诉用户时请提醒以购票平台为准。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "origin_city": {"type": "string", "description": "出发城市,例如 成都"},
            "destination_city": {"type": "string", "description": "到达城市,例如 重庆"},
        },
        "required": ["origin_city", "destination_city"],
    },
)

NO_COVERAGE_TEXT = (
    "「{city}」无实时地图数据。"
    "如果它在中国境内(例如台湾):基于你自己的知识规划,条目 source 填 model,并把条目的 no_map_data "
    "设为 true,回复里告诉用户这部分没有实时地图数据;"
    "如果它在境外:不要规划这个行程,告诉用户目前只支持国内行程,并推荐几个风格相近的国内目的地。"
)


def _leaf(category: str) -> str:
    """腾讯的分类写成「美食:中餐厅:火锅店」,给模型看最具体的一级。"""
    return category.split(":")[-1] if category else ""


def format_places(city: str, places: list[Place]) -> str:
    if not places:
        return f"在{city}没有搜到相关地点(数据来源:{SOURCE_NAME})。"
    lines = [f"{city}的搜索结果(数据来源:{SOURCE_NAME},这些条目的 source 填 map):"]
    lines += [f"- {p.name}({_leaf(p.category)}),{p.address}" for p in places]
    return "\n".join(lines)


def format_nearby(city: str, keyword: str, radius: int, nearby: Nearby) -> str:
    if not nearby.places:
        return (
            f"在「{nearby.center}」周边 {radius} 米内没有搜到「{keyword}」(数据来源:{SOURCE_NAME})。"
            "可以换个关键词,或用 search_places 搜整个城市。"
        )
    lines = [
        f"「{nearby.center}」周边 {radius} 米内的{keyword}(数据来源:{SOURCE_NAME},这些条目的 source 填 map):"
    ]
    for p in nearby.places:
        away = f",距离约 {p.distance_m} 米" if p.distance_m is not None else ""
        phone = f",电话 {p.tel}" if p.tel else ""
        lines.append(f"- {p.name}({_leaf(p.category)}),{p.address}{away}{phone}")
    return "\n".join(lines)


def format_route(origin: str, destination: str, route: Route) -> str:
    extra = ""
    if route.toll_yuan:
        extra = f",高速过路费约 {route.toll_yuan:g} 元"
    elif route.fare_yuan:
        extra = f",预估票价约 {route.fare_yuan:g} 元"
    return (
        f"{origin} → {destination}:{MODE_LABEL[route.mode]},约 {route.minutes} 分钟,"
        f"{route.distance_m} 米{extra}(数据来源:{SOURCE_NAME},条目 source 填 map)。"
    )


def _distance_text(meters: int) -> str:
    return f"{meters / 1000:.1f} 公里" if meters >= 1000 else f"{meters} 米"


def format_matrix(city: str, matrix: TravelMatrix) -> str:
    lines = [
        f"{city}里这几个地点两两之间的{MODE_LABEL[matrix.mode]}耗时(数据来源:{SOURCE_NAME}),"
        "只用来判断顺路程度、安排先后顺序;条目的路程仍要用 get_route 查:"
    ]
    n = len(matrix.names)
    for i in range(n):
        parts = []
        for j in range(n):
            if i == j:
                continue
            minutes, meters = matrix.minutes[i][j], matrix.meters[i][j]
            if minutes is None:
                parts.append(f"{matrix.names[j]}(附近没有路,直线约 {_distance_text(meters or 0)})")
            else:
                parts.append(f"{matrix.names[j]} {minutes} 分钟/{_distance_text(meters or 0)}")
        lines.append(f"- 从「{matrix.names[i]}」出发:" + ";".join(parts))
    return "\n".join(lines)


def _hours(minutes: int) -> str:
    return f"{minutes // 60} 小时 {minutes % 60} 分钟" if minutes >= 60 else f"{minutes} 分钟"


def format_intercity(origin: str, destination: str, options: list[IntercityOption]) -> str:
    if not options:
        return (
            f"没有查到{origin}到{destination}的公共交通方案(数据来源:{SOURCE_NAME})。"
            "可以用 web_search 查车次,或者请用户自己确认。"
        )
    lines = [
        f"{origin}到{destination}的公共交通方案(数据来源:{SOURCE_NAME};车次和票价会变,"
        "告诉用户时提醒以购票平台为准):"
    ]
    for n, option in enumerate(options, 1):
        price = f",票价约 {option.price_yuan:g} 元" if option.price_yuan else ""
        lines.append(f"方案{n}:全程约 {_hours(option.minutes)}{price}")
        lines += [f"  - {leg}" for leg in option.legs]
    return "\n".join(lines)


# ---------------------------------------------------------------------------------
# 腾讯地图的返回码(WebService API 状态码说明)

RATE_LIMIT_CODES = {"120"}  # 每秒请求量到上限:稍等重试
QUOTA_CODES = {"121"}  # 每日调用量到上限
# Key 无效、没开 WebService、功能没授权、签名/来源/IP 不对:都是部署配置问题,不是用户能处理的
CONFIG_CODES = {"110", "111", "112", "113", "160", "161", "190", "199", "301", "311"}
NO_RESULT_CODES = {"347", "387", "393"}  # 查询没有结果

# 路线规划失败的原因(给模型和用户看得懂的话)
ROUTE_FAILURES = {
    "326": "两地距离太近,不需要专门的路线(步行即可)",
    "374": "两地距离太近、坐标不合法或没有道路相连,没有查到可用的路线",
    "373": "两地距离太远,这种出行方式规划不了",
    "327": "起点附近没有公交站",
    "344": "附近没有火车站",
    "328": "两地之间没有可达的公交路线",
    "329": "两地之间没有可达的火车路线",
    "335": "这个城市暂不支持公交查询,可以改用打车或步行",
    "377": "没有查到可用的驾车路线",
    "378": "没有查到可用的步行路线",
    "379": "没有查到可用的公交路线",
    "384": "没有查到可用的骑行路线",
}
CITY_ADCODE = re.compile(r"\d{6}")
TAIWAN_PREFIX = "71"  # 台湾:用另一套坐标系,按没有实时地图数据处理
# 直辖市和港澳:行政区划代码和省一样(110000),但能像城市一样搜索;普通的省不行(真实接口返回 0 个结果)
CITY_LIKE_PROVINCES = {"11", "12", "31", "50", "81", "82"}


def sign(path: str, params: dict[str, object], secret_key: str) -> str:
    """WebService 的签名校验:md5(路径 + "?" + 按参数名升序拼的原始参数 + SK),小写 32 位。
    同名参数(值是列表)按顺序各算一次;文档没有说明重复参数怎么签,这个写法没有用开了签名校验的 Key 验证过。

    参数用原始值(不做 URL 编码);值里有 # % & 时,文档的方案二是先把这三个字符编码再算。
    路径要和实际请求的一致(末尾有没有 / 都行,但必须一致)。"""

    def raw(value: object) -> str:
        return str(value).replace("%", "%25").replace("#", "%23").replace("&", "%26")

    def values(value: object) -> list[object]:
        return list(value) if isinstance(value, (list, tuple)) else [value]

    query = "&".join(f"{k}={raw(v)}" for k in sorted(params) if k != "sig" for v in values(params[k]))
    return hashlib.md5(f"{path}?{query}{secret_key}".encode()).hexdigest()


@dataclass
class CityLocation:
    location: str  # "纬度,经度",行政区的中心点
    adcode: str
    address: str  # 全称,如 "成都市"
    name: str = ""

    @property
    def is_province(self) -> bool:
        return self.adcode[2:] == "0000"

    @property
    def is_broad(self) -> bool:
        """普通的省:地点搜索不支持省级范围(接口什么都不返回),要换成省内的城市。"""
        return self.is_province and self.adcode[:2] not in CITY_LIKE_PROVINCES

    @property
    def is_district(self) -> bool:
        """区县(不含省直辖县):搜索时限制在这个区县里,而不是整个市。"""
        return self.adcode[4:] != "00" and self.adcode[2:4] != "90"

    @property
    def region_prefix(self) -> str:
        """区域内地点的 adcode 都以它开头:省/直辖市取前 2 位,市和区县取前 4 位(区县可查整个市)。"""
        return self.adcode[:2] if self.is_province else self.adcode[:4]

    def contains(self, adcode: object) -> bool:
        """地点的 adcode 是否在这个区域内。没有 adcode 时无法判断,按在区域内处理。"""
        text = str(adcode) if adcode not in (None, "") else ""
        return not text or text.startswith(self.region_prefix)


@dataclass
class Located:
    """一个解析好的地点:坐标,以及腾讯的 POI ID(有它时规划路线会走景区、园区的出入口)。"""

    name: str
    location: str  # "纬度,经度"
    poi_id: str = ""


def _latlng(obj: object) -> str:
    if not isinstance(obj, dict) or obj.get("lat") is None or obj.get("lng") is None:
        raise ValueError("缺少坐标")
    return f"{obj['lat']},{obj['lng']}"


def _adcode_of(item: dict) -> object:
    info = item.get("ad_info")
    return (info.get("adcode") if isinstance(info, dict) else None) or item.get("adcode")


def _place(item: dict) -> Place:
    address = item.get("address")
    distance = item.get("_distance")
    tel = item.get("tel")
    return Place(
        name=str(item.get("title", "")),
        address=address if isinstance(address, str) else "",
        category=str(item.get("category", "")),
        location=_latlng(item.get("location")),
        poi_id=str(item.get("id") or ""),
        tel=tel if isinstance(tel, str) and tel.lower() != "null" else "",
        distance_m=round(distance) if isinstance(distance, (int, float)) else None,
    )


def _is_poi(item: dict) -> bool:
    """0 普通地点,1 公交站,2 地铁站 才是能去的地方;3 公交线路、4 行政区划不是。"""
    return item.get("type") in (None, 0, 1, 2)


class TencentMapProvider:
    BASE = "https://apis.map.qq.com"
    MAX_ATTEMPTS = 3

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        retry_delay: float = 0.6,
        min_interval: float = 0.25,
        secret_key: str | None = None,
        chunk_pause: float = 1.1,
    ) -> None:
        self._key = api_key
        self._secret = secret_key or None  # 控制台里给这个 Key 开了「签名校验」才需要
        self._client = client or httpx.AsyncClient(timeout=10)
        self._retry_delay = retry_delay
        # 个人 Key 每秒并发只有 5,请求之间留出间隔,而不是撞上限流再重试
        self._min_interval = min_interval
        self._gate = asyncio.Lock()
        self._last_request = 0.0
        self._chunk_pause = chunk_pause  # 分批算距离矩阵时,两个请求之间的间隔(秒):并发额度按秒计
        self._matrix_in_chunks = False  # 一次算完被限流过,之后直接分批
        self._cities: dict[str, CityLocation] = {}  # 城市名 -> 定位,避免重复请求
        self._places: dict[tuple[str, str], Located] = {}  # (城市 adcode, 地点名) -> 坐标
        self.route_maps: dict[tuple[str, tuple[str, ...]], object] = {}  # 画好的路线图,见 routemap.py

    async def _throttle(self) -> None:
        async with self._gate:
            wait = self._min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()

    async def get(self, path: str, params: dict[str, object], attempts: int | None = None) -> dict:
        """调用腾讯接口并返回 JSON(status 为 0)。失败时记录原因(不含 key)并抛 MapError,
        code 是腾讯的 status;网络问题 code 为 None。attempts:遇到每秒限流时最多试几次(缺省 3)。"""
        result = await self._call(path, params, attempts, image=False)
        assert isinstance(result, dict)
        return result

    async def get_image(self, path: str, params: dict[str, object], attempts: int | None = None) -> bytes:
        """调用返回图片的接口(静态图):成功时是图片本身,失败时和 get 一样抛 MapError。"""
        result = await self._call(path, params, attempts, image=True)
        assert isinstance(result, bytes)
        return result

    async def _call(
        self, path: str, params: dict[str, object], attempts: int | None, image: bool
    ) -> dict | bytes:
        max_attempts = attempts or self.MAX_ATTEMPTS
        full: dict[str, object] = {**params, "key": self._key}
        if self._secret:
            full["sig"] = sign(path, full, self._secret)
        for attempt in range(1, max_attempts + 1):
            await self._throttle()
            try:
                response = await self._client.get(f"{self.BASE}{path}", params=full)
                response.raise_for_status()
                if image and response.headers.get("content-type", "").startswith("image/"):
                    return response.content
                data = response.json()
            except (httpx.HTTPError, ValueError) as e:
                # 不带上原始异常文本:里面的 URL 含有 key
                logger.warning("腾讯地图请求失败 %s:%s", path, describe_http_error(e))
                raise MapError("地图服务暂时不可用") from None
            if not isinstance(data, dict):
                raise MapError("地图服务返回了无法解析的数据")
            status = str(data.get("status"))
            if status == "0":
                if image:  # 要图片却收到了 JSON 成功体:不是我们认得的响应
                    raise MapError("地图服务返回了无法解析的数据")
                return data
            logger.warning("腾讯地图返回错误 %s:%s(%s)", path, data.get("message"), status)
            if status in RATE_LIMIT_CODES:
                if attempt < max_attempts:
                    await asyncio.sleep(self._retry_delay * attempt)
                    continue
                raise MapError("地图服务请求太频繁,请稍后重试", code=status)
            if status in QUOTA_CODES:
                raise MapError("地图服务今天的调用额度已用完", code=status)
            if status in CONFIG_CODES:
                raise MapError("地图服务没有配置好或没有开通这项功能", code=status)
            raise MapError("地图服务返回错误,请稍后重试", code=status)
        raise AssertionError("unreachable")  # pragma: no cover

    async def locate_city(self, city: str) -> CityLocation:
        """定位一个城市(或省、区县);不是中国大陆的(含境外同名的小地方、台湾)抛 NoCoverageError。

        用行政区划搜索:它只匹配行政区,不会像地址解析那样把「东京」解析成国内某个同名的村。
        同名时的取舍见下面的 rank。"""
        if city in self._cities:
            return self._cities[city]
        try:
            data = await self.get("/ws/district/v1/search", {"keyword": city})
        except MapError as e:
            if e.code in NO_RESULT_CODES:
                raise NoCoverageError(city) from None
            raise
        groups = data.get("result") or []
        candidates = [
            item
            for group in groups
            for item in (group if isinstance(group, list) else [group])
            if isinstance(item, dict)
            and CITY_ADCODE.fullmatch(str(item.get("id", "")))  # 6 位才是省市区县,更长的是乡镇街道
            and city.strip() in {str(item.get("name", "")), str(item.get("fullname", ""))}
            | {str(item.get("fullname", "")).rstrip("省市区县")}
        ]
        if not candidates:
            raise NoCoverageError(city)

        def rank(item: dict) -> int:
            # 同名时市优先(模型传来的 city 多半指城市:吉林 -> 吉林市),其次省,最后区县
            # (西安 -> 西安市,而不是辽源的西安区)
            code = str(item["id"])
            return 1 if code[2:] == "0000" else 0 if code[4:] == "00" else 2

        best = min(candidates, key=rank)
        adcode = str(best["id"])
        if adcode.startswith(TAIWAN_PREFIX):
            raise NoCoverageError(city)
        try:
            location = _latlng(best.get("location"))
        except ValueError:
            raise NoCoverageError(city) from None
        located = CityLocation(
            location=location,
            adcode=adcode,
            address=str(best.get("fullname") or best.get("name") or city),
            name=str(best.get("name") or city),
        )
        self._cities[city] = located
        return located

    async def _locate_place(self, city: CityLocation, name: str) -> Located:
        """返回城市内某个地点(景点、地标)的坐标和 POI ID;解析到别的区域的同名地点视为找不到。

        先用关键词提示(额度大,专门解析地名),不行再用地址解析(要求可信度不低)。"""
        key = (city.adcode, name)
        if key in self._places:
            return self._places[key]
        found: Located | None = None
        try:
            data = await self.get(
                "/ws/place/v1/suggestion",
                {"keyword": name, "region": city.adcode, "region_fix": 1, "page_index": 1, "page_size": 5},
            )
            for item in data.get("data") or []:
                if isinstance(item, dict) and _is_poi(item) and city.contains(_adcode_of(item)):
                    try:
                        found = Located(name, _latlng(item.get("location")), str(item.get("id") or ""))
                    except ValueError:
                        continue
                    break
        except MapError as e:
            # 没结果,或者这个接口的额度用完、没有授权:换地址解析(它的额度是单独计的)再试一次
            if e.code not in NO_RESULT_CODES | QUOTA_CODES | {"113"}:
                raise
        if found is None:
            found = await self._geocode(city, name)
        self._places[key] = found
        return found

    async def _geocode(self, city: CityLocation, name: str) -> Located:
        try:
            data = await self.get("/ws/geocoder/v1/", {"address": f"{city.address}{name}"})
        except MapError as e:
            if e.code in NO_RESULT_CODES or e.code in {"300", "306", "310", "320", "330", "348", "395"}:
                raise PlaceNotFoundError(f"找不到地点「{name}」") from None
            raise
        result = data.get("result") or {}
        reliability = result.get("reliability")
        in_city = city.contains((result.get("ad_info") or {}).get("adcode"))
        try:
            location = _latlng(result.get("location"))
        except ValueError:
            raise PlaceNotFoundError(f"找不到地点「{name}」") from None
        # 可信度 1~10,不到 7 说明地址没解析准;解析到别的区域的同名地点也不要
        if not in_city or not isinstance(reliability, (int, float)) or reliability < 7:
            raise PlaceNotFoundError(f"找不到地点「{name}」")
        return Located(name, location)

    async def locate_points(self, city: str, names: list[str]) -> list[str | None]:
        """按顺序把一组地名解析成「纬度,经度」,解析不到的是 None(重名、没有这个地名、空名字)。

        城市不在覆盖范围内抛 NoCoverageError;额度用完、限流、网络错误等抛 MapError,
        由调用方决定怎么降级。一个地名解析不到不影响其他地名。"""
        located = await self.locate_city(city)
        points: list[str | None] = []
        for name in names:
            if not name.strip():
                points.append(None)
                continue
            try:
                points.append((await self._locate_place(located, name.strip())).location)
            except PlaceNotFoundError:
                points.append(None)
        return points

    async def search_places(self, city: str, keyword: str) -> list[Place]:
        located = await self.locate_city(city)
        if located.is_broad:
            raise AreaTooBroadError(
                f"「{city}」是省级区域,地图搜索只能在城市里进行。请改成省内要去的具体城市"
                "(例如省会或景点所在的城市)再搜索,不要说成没有数据"
            )
        # auto_extend:区县限制在区县内(2),其余只在本地区内(0);默认的 1 会在没结果时扩大到别的城市。
        # 给了中心点,「酒店」「超市」这类泛词会优先就近
        extend = "2" if located.is_district else "0"
        near = "" if located.is_province else f",{located.location}"
        try:
            data = await self.get(
                "/ws/place/v1/search",
                {
                    "keyword": keyword,
                    "boundary": f"region({located.adcode},{extend}{near})",
                    "page_size": 10,
                    "page_index": 1,
                },
            )
        except MapError as e:
            if e.code in NO_RESULT_CODES:
                return []
            raise
        pois = [p for p in data.get("data") or [] if isinstance(p, dict) and _is_poi(p)]
        # 防御:只保留真正在所查区域内的;全都不在,说明这个区域没有地图数据
        inside = [p for p in pois if located.contains(_adcode_of(p))]
        if pois and not inside:
            raise NoCoverageError(city)
        return self._places_from(inside)

    @staticmethod
    def _places_from(items: list[dict]) -> list[Place]:
        places: list[Place] = []
        for item in items:
            try:
                places.append(_place(item))
            except ValueError:
                continue  # 没有坐标的条目没法用
        return places

    async def search_nearby(self, city: str, place: str, keyword: str, radius: int) -> Nearby:
        located = await self.locate_city(city)
        center = await self._locate_place(located, place)
        radius = max(10, min(radius, NEARBY_MAX_RADIUS))
        try:
            data = await self.get(
                "/ws/place/v1/search",
                {
                    "keyword": keyword,
                    # 最后的 0 是不自动扩大范围:默认会一路扩到全城,结果就不是「周边」了
                    "boundary": f"nearby({center.location},{radius},0)",
                    "orderby": "_distance",
                    "page_size": 10,
                    "page_index": 1,
                },
            )
        except MapError as e:
            if e.code in NO_RESULT_CODES:
                return Nearby(center.name, [])
            raise
        items = [p for p in data.get("data") or [] if isinstance(p, dict) and _is_poi(p)]
        return Nearby(center.name, self._places_from(items))

    async def route(self, city: str, origin: str, destination: str, mode: Mode) -> Route:
        located = await self.locate_city(city)  # 先确认城市在覆盖范围内
        o = await self._locate_place(located, origin)
        d = await self._locate_place(located, destination)
        return await self._route_between(o, d, mode)

    async def _route_between(self, o: Located, d: Located, mode: Mode) -> Route:
        params: dict[str, object] = {"from": o.location, "to": d.location}
        # 景区、园区的 POI ID 能让路线走到出入口,而不是区域中心点
        if o.poi_id:
            params["from_poi"] = o.poi_id
        if d.poi_id:
            params["to_poi"] = d.poi_id
        if mode == "driving":
            params["no_step"] = 1  # 只要耗时和距离,不要逐段的路线引导
        if mode == "transit":
            params["price_unit"] = 1  # 价格统一成「分」(默认遇到火车是元、否则是分)
        try:
            data = await self.get(f"/ws/direction/v1/{mode}/", params)
        except MapError as e:
            if e.code in ROUTE_FAILURES or e.code in NO_RESULT_CODES:
                raise MapError(ROUTE_FAILURES.get(e.code or "", "没有查到可用的路线"), code=e.code) from None
            raise
        return self._parse_route(data, mode)

    @staticmethod
    def _parse_route(data: dict, mode: Mode) -> Route:
        try:
            best = data["result"]["routes"][0]
            toll = best.get("toll") if mode == "driving" else None
            price = best.get("price") if mode == "transit" else None
            return Route(
                mode=mode,
                minutes=round(float(best["duration"])),  # 路线规划的 duration 是分钟
                distance_m=round(float(best["distance"])),
                toll_yuan=float(toll) if isinstance(toll, (int, float)) and toll > 0 else None,
                fare_yuan=price / 100 if isinstance(price, (int, float)) and price > 0 else None,  # 单位:分
            )
        except (KeyError, IndexError, TypeError, ValueError):
            raise MapError("没有查到可用的路线") from None

    async def travel_matrix(self, city: str, places: list[str], mode: MatrixMode) -> TravelMatrix:
        names = list(dict.fromkeys(p.strip() for p in places if p and p.strip()))  # 去掉空的和重复的
        if len(names) < 2:
            raise ValueError("至少要给出两个不同的地点")
        if len(names) > MATRIX_MAX_PLACES:
            raise ValueError(f"最多一次查 {MATRIX_MAX_PLACES} 个地点,请分批或精简")
        if mode not in MATRIX_MODES:
            raise ValueError(f"距离矩阵不支持出行方式 {mode},可选:{'、'.join(MATRIX_MODES)}")
        located = await self.locate_city(city)
        points = [await self._locate_place(located, name) for name in names]
        locations = [p.location for p in points]
        if not self._matrix_in_chunks:
            coords = ";".join(locations)
            try:
                # 先试一次算完:并发额度大的 Key(商业授权)一个请求就够;失败时不重试,马上改分批
                data = await self.get(
                    "/ws/distance/v1/matrix", {"mode": mode, "from": coords, "to": coords}, attempts=1
                )
                return self._parse_matrix(data, mode, names)
            except MapError as e:
                if e.code in RATE_LIMIT_CODES:
                    self._matrix_in_chunks = True  # 一次的对数超过了并发额度,记下来,以后直接分批
                else:
                    raise self._matrix_error(e) from None
        return await self._matrix_by_rows(mode, names, locations)

    @staticmethod
    def _matrix_error(e: MapError) -> MapError:
        if e.code in {"333", "396", "397"}:
            return MapError("有的地点附近没有道路,算不出路面距离", code=e.code)
        return e

    async def _matrix_by_rows(self, mode: MatrixMode, names: list[str], locations: list[str]) -> TravelMatrix:
        """每个起点一个请求(终点再按每次最多 MATRIX_PAIRS_PER_REQUEST 对切开),请求之间留出一秒左右,
        不超过每秒的并发额度。自己到自己不用查,耗时和距离都是 0。"""
        n = len(names)
        minutes: list[list[int | None]] = [[0] * n for _ in range(n)]
        meters: list[list[int | None]] = [[0] * n for _ in range(n)]
        first = True
        for i in range(n):
            others = [j for j in range(n) if j != i]
            for start in range(0, len(others), MATRIX_PAIRS_PER_REQUEST):
                chunk = others[start : start + MATRIX_PAIRS_PER_REQUEST]
                if not first:
                    await asyncio.sleep(self._chunk_pause)
                first = False
                try:
                    data = await self.get(
                        "/ws/distance/v1/matrix",
                        {"mode": mode, "from": locations[i], "to": ";".join(locations[j] for j in chunk)},
                    )
                except MapError as e:
                    raise self._matrix_error(e) from None
                try:
                    elements = data["result"]["rows"][0]["elements"]
                    for j, element in zip(chunk, elements, strict=True):
                        minutes[i][j], meters[i][j] = self._element(element)
                except (KeyError, IndexError, TypeError, AttributeError, ValueError):
                    raise MapError("没有查到这些地点之间的路程") from None
        return TravelMatrix(mode, names, minutes, meters)

    @staticmethod
    def _element(element: dict) -> tuple[int | None, int | None]:
        """矩阵里一对地点的 (耗时分钟, 距离米)。距离矩阵的 duration 是秒;status 为 4 是附近没有路:
        distance 是直线距离,没有 duration。"""
        distance = element.get("distance")
        duration = element.get("duration")
        ok = not element.get("status") and isinstance(duration, (int, float))
        return (
            round(duration / 60) if ok else None,
            round(distance) if isinstance(distance, (int, float)) else None,
        )

    @classmethod
    def _parse_matrix(cls, data: dict, mode: MatrixMode, names: list[str]) -> TravelMatrix:
        try:
            rows = data["result"]["rows"]
            minutes: list[list[int | None]] = []
            meters: list[list[int | None]] = []
            for i in range(len(names)):
                pairs = [cls._element(rows[i]["elements"][j]) for j in range(len(names))]
                minutes.append([m for m, _ in pairs])
                meters.append([d for _, d in pairs])
            return TravelMatrix(mode, names, minutes, meters)
        except (KeyError, IndexError, TypeError, AttributeError):
            raise MapError("没有查到这些地点之间的路程") from None

    async def intercity(self, origin_city: str, destination_city: str) -> list[IntercityOption]:
        a = await self.locate_city(origin_city)
        b = await self.locate_city(destination_city)
        try:
            data = await self.get(
                "/ws/direction/v1/transit/",
                {"from": a.location, "to": b.location, "price_unit": 1, "policy": "RECOMMEND"},
            )
        except MapError as e:
            if e.code in ROUTE_FAILURES or e.code in NO_RESULT_CODES:
                return []  # 查不到:由调用方告诉模型换个办法(联网查车次)
            raise
        options: list[IntercityOption] = []
        for route in (data.get("result") or {}).get("routes") or []:
            try:
                options.append(self._parse_intercity(route))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # 个别方案的数据不完整,跳过它,不影响别的方案
            if len(options) == 3:
                break
        return options

    @staticmethod
    def _parse_intercity(route: dict) -> IntercityOption:
        legs: list[str] = []
        for step in route.get("steps") or []:
            if step.get("mode") == "WALKING":
                meters = round(step.get("distance") or 0)
                if meters >= 300:  # 站内换乘的几十米不值得一提
                    legs.append(f"步行约 {_distance_text(meters)}")
                continue
            line = (step.get("lines") or [{}])[0]
            vehicle = {"RAIL": "火车", "SUBWAY": "地铁", "BUS": "公交"}.get(str(line.get("vehicle")), "公共交通")
            title = str(line.get("title") or "")
            frm = (line.get("geton") or {}).get("title") or "?"
            to = (line.get("getoff") or {}).get("title") or "?"
            when = ""
            # 到达时间的字段名:文档写 arrival_time,真实返回是 arrive_time,两个都认。
            # days_count 文档和真实取值对不上(同日到达时真实返回 0),所以跨夜靠比较发到时间判断
            depart = str(line.get("departure_time") or "")
            arrive = str(line.get("arrival_time") or line.get("arrive_time") or "")
            if depart and arrive:
                when = f" {depart}→{arrive}" + ("(次日)" if arrive < depart else "")
            legs.append(f"{vehicle} {title} {frm}→{to}{when}".replace("  ", " "))
        price = route.get("price")
        return IntercityOption(
            minutes=round(float(route["duration"])),
            distance_m=round(float(route["distance"])),
            price_yuan=price / 100 if isinstance(price, (int, float)) and price > 0 else None,
            legs=legs,
        )
