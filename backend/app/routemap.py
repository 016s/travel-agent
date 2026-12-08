"""每天的路线图:把当天的地名按顺序打成带编号的标记、用折线连起来,画成一张图(腾讯静态图 v2)。

- 条目只有地名、没有坐标:先解析成坐标(见 TencentMapProvider.locate_points)。解析不到的不画、不占编号,
  编号只给画出来的点,从 1 开始(1-9,之后 A-Z,因为标记只支持 0-9、A-Z 或单个汉字)。
- 腾讯 Key 在请求参数里,所以图由后端取;前端和 PDF 只拿到图片本身,看不到 Key。
- 额度:静态图个人 Key 每天 6000 次、并发 5。同一组地点(同一座城市、同样的顺序)画好后缓存,
  失败不缓存;任何失败都降级成「没有图 + 一句原因」,不抛异常,不影响行程本身。
"""

import asyncio
import logging
from dataclasses import dataclass, field

from .itinerary import ItineraryDay
from .maps import MapError, NoCoverageError, TencentMapProvider

logger = logging.getLogger(__name__)

STATIC_MAP_PATH = "/ws/staticmap/v2/"
ATTRIBUTION = "地图数据:腾讯地图"
# 导出 PDF 时,等地图的总时间上限(秒):超过的那几天不放图,整份 PDF 照常生成
PDF_MAP_BUDGET = 20.0
# 标记的编号只能是 0-9、A-Z:1-9 之后用 A-Z,一共 35 个。接口本身限制标记总数不超过 50
MAX_MARKERS = 35
MIN_POINTS = 1  # 一天只有一个地点也要标出它在哪;折线至少要 2 个点,所以单点只画标记
CACHE_SIZE = 64

# 接口限制:size 宽 ≤ 1680、高 ≤ 1200;scale=2 时 size 建议 ≤ 900*900,实际图片是它的两倍
WIDTH, HEIGHT, SCALE = 800, 500, 2
# 中心点必须在国内范围:纬度 3.5~53,经度 73.5~135
LAT_RANGE = (3.5, 53.0)
LNG_RANGE = (73.5, 135.0)
# 四周留的边距(占范围的比例),以及范围的最小跨度(度):两个点很近、甚至重合时,不能缩放到最大级别
PADDING = 0.2
MIN_SPAN = 0.012


@dataclass
class RouteMap:
    image: bytes | None  # 没画出来(定位不到足够的点、额度用完等)时为 None
    mime: str | None = None  # 图片类型(image/jpeg、image/png),有图时才有
    labels: list[str | None] = field(default_factory=list)  # 和传入的地名一一对应:画出来的是编号,没画的是 None
    message: str | None = None  # 没有图时的原因,给用户看


@dataclass
class RoutePoints:
    """一天的地点坐标(给浏览器里可拖动的地图用)。和传入的地名一一对应。"""

    points: list[tuple[float, float] | None]  # (纬度, 经度);没定位到的是 None
    labels: list[str | None]  # 画出来的是编号,没画的是 None
    message: str | None = None  # 画不出来时的原因,给用户看


def label_for(n: int) -> str:
    """第 n 个点(从 1 开始)的编号:1-9,之后 A-Z。"""
    return str(n) if n <= 9 else chr(ord("A") + n - 10)


JPEG_MAGIC = bytes.fromhex("ffd8ff")
PNG_MAGIC = bytes.fromhex("89504e470d0a1a0a")


def sniff_mime(image: bytes) -> str | None:
    """按文件头判断图片类型,只认 JPEG 和 PNG:不信任响应头,也不把认不出的东西当图片交给前端。"""
    if image.startswith(JPEG_MAGIC):
        return "image/jpeg"
    if image.startswith(PNG_MAGIC):
        return "image/png"
    return None


def _in_china(latlng: str) -> bool:
    lat, lng = (float(v) for v in latlng.split(","))
    return LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LNG_RANGE[0] <= lng <= LNG_RANGE[1]


def build_static_params(points: list[tuple[str, str]]) -> dict[str, object]:
    """静态图的请求参数(不含 key)。points 是按顺序的 (编号, "纬度,经度")。

    markers 每个编号一个参数(样式里带 label);path 把点按顺序连成折线;
    bounds 是西南角;东北角,按点的范围加边距,系统据此算缩放级别。坐标一律是「纬度,经度」。"""
    coords = [tuple(float(v) for v in latlng.split(",")) for _, latlng in points]
    lats, lngs = [c[0] for c in coords], [c[1] for c in coords]

    def span(values: list[float]) -> tuple[float, float]:
        low, high = min(values), max(values)
        pad = max(high - low, MIN_SPAN) * PADDING
        middle = (low + high) / 2
        half = max(high - low, MIN_SPAN) / 2 + pad
        return middle - half, middle + half

    south, north = span(lats)
    west, east = span(lngs)
    params: dict[str, object] = {
        "size": f"{WIDTH}*{HEIGHT}",
        "scale": SCALE,
        "maptype": "roadmap",
        "format": "jpg",  # 同样的图 PNG 要 2 MB 以上,JPEG 不到 300 KB
        "bounds": f"{south:.6f},{west:.6f};{north:.6f},{east:.6f}",
        "markers": [f"size:large|color:red|label:{label}|{latlng}" for label, latlng in points],
    }
    if len(points) >= 2:  # 折线至少要 2 个点(接口文档);一个点只画标记
        # 颜色用 24 位(不带 alpha 就是不透明);32 位时最后两位 00 才是不透明,FF 是全透明
        params["path"] = "color:0x1E5AD2|weight:4|" + "|".join(latlng for _, latlng in points)
    return params


def _failure(e: MapError) -> str:
    """把腾讯的错误换成给用户看的一句话。MapError 的消息本来就不含 Key。"""
    if isinstance(e, NoCoverageError):
        return "这个地区没有实时地图数据,画不出路线图"
    return f"路线图暂时画不出来:{e}"


async def locate_route_points(provider: TencentMapProvider, city: str, places: list[str]) -> RoutePoints:
    """把一天的地名解析成坐标并编号:解析不到的、不在国内范围的不画、不占编号,编号从 1 开始。
    坐标都有缓存,所以只是调了顺序、改了别的条目时,不再花地点解析的额度。
    不抛异常:失败时 points 全是 None,message 是原因。"""
    try:
        located = await provider.locate_points(city, places)
    except MapError as e:
        return RoutePoints([None] * len(places), [None] * len(places), _failure(e))
    points: list[tuple[float, float] | None] = []
    labels: list[str | None] = []
    count = 0
    for latlng in located:
        if latlng is not None and _in_china(latlng) and count < MAX_MARKERS:
            count += 1
            lat, lng = (float(v) for v in latlng.split(","))
            points.append((lat, lng))
            labels.append(label_for(count))
        else:
            points.append(None)
            labels.append(None)
    if count < MIN_POINTS:
        return RoutePoints([None] * len(places), [None] * len(places), "没有能定位的地点,画不出路线图")
    return RoutePoints(points, labels)


async def draw_route_map(provider: TencentMapProvider, city: str, places: list[str]) -> RouteMap:
    """画一天的路线图(静态图,浏览器里没有可拖动地图时用)。不抛异常:任何失败都返回没有图的 RouteMap 和原因。"""
    cache = provider.route_maps
    key = (city, tuple(places))
    cached = cache.get(key)
    if isinstance(cached, RouteMap):
        return cached

    none = [None] * len(places)
    found = await locate_route_points(provider, city, places)
    if found.message is not None:
        return RouteMap(None, labels=none, message=found.message)
    labels = found.labels
    drawn = [
        (label, f"{point[0]},{point[1]}")
        for label, point in zip(labels, found.points)
        if label is not None and point is not None
    ]

    try:
        image = await provider.get_image(STATIC_MAP_PATH, build_static_params(drawn))
    except MapError as e:
        logger.warning("路线图请求失败:%s", e)
        return RouteMap(None, labels=none, message=_failure(e))
    mime = sniff_mime(image)
    if mime is None:
        logger.warning("路线图:地图服务返回了认不出的图片")
        return RouteMap(None, labels=none, message="路线图暂时画不出来:地图服务返回了无法识别的图片")
    result = RouteMap(image, mime, labels)
    cache[key] = result
    while len(cache) > CACHE_SIZE:
        cache.pop(next(iter(cache)))
    return result


def day_places(day: ItineraryDay) -> list[str]:
    """一天要画的地名,按面板上的顺序(ItineraryDay 已经严格按上午、下午、晚上排好):和前端发给
    /api/map/route 的 places 同一个写法,所以同一天的图能共用缓存,PDF 里的编号也和面板、地图上的一致。"""
    return [item.place.strip() for item in day.items]


async def draw_itinerary_maps(
    provider: TencentMapProvider, city: str, days: list[list[str]], budget: float | None = None
) -> dict[int, RouteMap]:
    """导出 PDF 用:给每天画路线图,返回 {第几天(从 0 起): 图},只含真的画出来了的。

    - 一天一天地取,不并行:静态图个人 Key 每秒并发只有 5,TencentMapProvider 本身还在每个请求之间留间隔。
    - 总共最多等 budget 秒(缺省 PDF_MAP_BUDGET):用完了,没取到的那几天就不放图。
    - 没有一个地名的天不查任何东西;同一天内容没变用缓存(draw_route_map),不重复花额度。
    - 不抛异常:任何一天出错都只是那天没有图。排版前先取好,排版过程中不发网络请求。"""
    deadline = asyncio.get_running_loop().time() + (PDF_MAP_BUDGET if budget is None else budget)
    maps: dict[int, RouteMap] = {}
    for index, places in enumerate(days):
        if not any(places):
            continue
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            logger.warning("导出 PDF:等地图超过时间上限,第 %d 天起不放路线图", index + 1)
            break
        try:
            drawn = await asyncio.wait_for(draw_route_map(provider, city, places), remaining)
        except TimeoutError:
            logger.warning("导出 PDF:等地图超过时间上限,第 %d 天起不放路线图", index + 1)
            break
        except Exception:  # noqa: BLE001 — 一天画不出来不能拖垮整份导出
            logger.exception("导出 PDF:第 %d 天的路线图出错,这一天不放图", index + 1)
            continue
        if drawn.image is not None:
            maps[index] = drawn
    return maps
