"""腾讯地图接口的假服务:用 httpx.MockTransport 按路径返回和真实接口同形状的 JSON,不发任何网络请求。

返回体的字段取自「api-docs/腾讯地图Web服务API_Markdown」里的接口文档。个别细节(比如行政区划搜索的 level)
文档没写明,这里没有用到。"""

from collections.abc import Callable
from datetime import date, timedelta

import httpx

from app.maps import TencentMapProvider

Handler = Callable[[httpx.Request], httpx.Response]


def city(adcode: str, name: str, fullname: str, lat: float, lng: float) -> dict:
    return {
        "id": adcode,
        "name": name,
        "fullname": fullname,
        "pinyin": [],
        "level": 2,
        "location": {"lat": lat, "lng": lng},
        "address": fullname,
    }


CHENGDU = city("510100", "成都", "成都市", 30.572815, 104.066801)


def district_search(*items: dict) -> dict:
    """行政区划搜索:result 是一个数组,里面是一组匹配的行政区。"""
    return {"status": 0, "message": "query ok", "data_version": "20260911", "result": [list(items)]}


CITY_SEARCH = district_search(CHENGDU)
NO_CITY = {"status": 0, "message": "query ok", "result": [[]]}

# 地名 -> (POI ID, 纬度, 经度, adcode)
SPOTS = {
    "宽窄巷子": ("1001", 30.670, 104.055, 510105),
    "武侯祠": ("1002", 30.646, 104.047, 510107),
    "锦里": ("1003", 30.647, 104.049, 510107),
    "春熙路": ("1004", 30.657, 104.081, 510104),
}


def poi(title: str, lat: float, lng: float, **extra) -> dict:
    base = {
        "id": "9" + title,
        "title": title,
        "address": "四川省成都市某街 1 号",
        "tel": "",
        "category": "旅游景点:风景名胜",
        "type": 0,
        "location": {"lat": lat, "lng": lng},
        "ad_info": {"adcode": 510105, "province": "四川省", "city": "成都市", "district": "青羊区"},
    }
    return {**base, **extra}


POIS = {
    "status": 0,
    "message": "query ok",
    "count": 2,
    "data": [
        poi("宽窄巷子", 30.670, 104.055, address="四川省成都市青羊区长顺上街"),
        poi("武侯祠", 30.646, 104.047, address="四川省成都市武侯区武侯祠大街"),
    ],
}


def route_body(duration: float, distance: int, **extra) -> dict:
    return {
        "status": 0,
        "message": "query ok",
        "result": {"routes": [{"mode": "X", "distance": distance, "duration": duration, "polyline": [], **extra}]},
    }


WALKING = route_body(25, 1800)
TRANSIT = route_body(21, 5200, price=400)  # price_unit=1:单位是分
DRIVING = route_body(14, 6200, toll=0)


NOT_FOUND = "不存在的地方"  # 关键词提示搜不到的地名


def _suggestion(request: httpx.Request) -> dict:
    keyword = request.url.params["keyword"]
    if keyword == NOT_FOUND:
        return {"status": 0, "message": "query ok", "count": 0, "data": []}
    if keyword in SPOTS:
        poi_id, lat, lng, adcode = SPOTS[keyword]
    else:  # 没登记的地名:在成都市区里按名字稳定地生成一个点
        seed = sum(map(ord, keyword))
        poi_id, lat, lng, adcode = f"2{seed}", 30.60 + seed % 50 / 1000, 104.00 + seed % 70 / 1000, 510104
    return {
        "status": 0,
        "message": "query ok",
        "count": 1,
        "data": [
            {
                "id": poi_id,
                "title": keyword,
                "address": "四川省成都市某街",
                "category": "旅游景点:风景名胜",
                "type": 0,
                "location": {"lat": lat, "lng": lng},
                "adcode": adcode,
                "province": "四川省",
                "city": "成都市",
                "district": "某区",
            }
        ],
    }


def matrix_minutes(origin: str, destination: str) -> int:
    """两个坐标之间的耗时(分钟):只由这两个坐标决定,所以一次算完和分批算出来的结果一样;自己到自己是 0。"""
    if origin == destination:
        return 0
    return 1 + (sum(map(ord, origin)) * 7 + sum(map(ord, destination))) % 17


def matrix_rows(request: httpx.Request) -> dict:
    origins = request.url.params["from"].split(";")
    targets = request.url.params["to"].split(";")
    rows = [
        {
            "elements": [
                {"distance": matrix_minutes(o, t) * 1000, "duration": matrix_minutes(o, t) * 60} for t in targets
            ]
        }
        for o in origins
    ]
    return {"status": 0, "message": "query ok", "result": {"rows": rows}}


def limited_matrix(pairs_per_request: int):
    """模拟并发额度只有这么多对:一次请求的起终点对数超过它就报 120(个人 Key 的真实表现是 5)。"""

    def handle(request: httpx.Request) -> dict:
        pairs = len(request.url.params["from"].split(";")) * len(request.url.params["to"].split(";"))
        return error(120, "每秒请求量已达上限") if pairs > pairs_per_request else matrix_rows(request)

    return handle


_matrix = matrix_rows


def day(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def forecast_info(date_: str, day_weather: str, night_weather: str, day_temp: int, night_temp: int) -> dict:
    def part(weather: str, temperature: int) -> dict:
        return {"weather": weather, "temperature": temperature, "wind_direction": "东风", "wind_power": "1-2级", "humidity": 70}

    return {"date": date_, "week": "星期一", "day": part(day_weather, day_temp), "night": part(night_weather, night_temp)}


def weather_body(count: int = 7, day_weather: str = "阴", night_weather: str = "小雨", high: int = 15, low: int = 9) -> dict:
    """type=future 的返回:今天起 count 天。"""
    area = {
        "province": "四川省",
        "city": "成都市",
        "district": "锦江区",
        "adcode": 510104,
        "update_time": "x",
        "infos": [forecast_info(day(i), day_weather, night_weather, high, low) for i in range(count)],
    }
    return {"status": 0, "message": "query ok", "result": {"forecast": [area]}}


def realtime_body(*titles: str) -> dict:
    """type=now&added_fields=alarm 的返回:此刻的预警(没有预警时没有 alarms)。"""
    area: dict = {"province": "四川省", "city": "成都市", "district": "锦江区", "infos": {"weather": "阴", "temperature": 12}}
    if titles:
        area["alarms"] = [
            {"type_name": "暴雨", "level_name": "黄色", "title": t, "pub_content": "请注意防范"} for t in titles
        ]
    return {"status": 0, "message": "query ok", "result": {"realtime": [area]}}


def _weather(request: httpx.Request) -> dict:
    return realtime_body() if request.url.params.get("type") == "now" else weather_body()


def _png_1x1() -> bytes:
    """一张 1x1 的 PNG(能被图片库真的解码,导出 PDF 时要读它):静态图接口成功时返回的是图片本身,不是 JSON。"""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)  # 1x1、8 位、RGB(没有透明通道,嵌进 PDF 时不会多出一层蒙版)
    pixel = b"\x00" + bytes([30, 90, 210])  # 滤波方式 0 + 一个像素
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixel)) + chunk(b"IEND", b"")


PNG = _png_1x1()


def static_map(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})


DEFAULTS: dict[str, object] = {
    "/ws/district/v1/search": CITY_SEARCH,
    "/ws/place/v1/suggestion": _suggestion,
    "/ws/place/v1/search": POIS,
    "/ws/geocoder/v1/": {"status": 347, "message": "无结果", "request_id": "r1"},
    "/ws/staticmap/v2/": static_map,
    "/ws/direction/v1/walking/": WALKING,
    "/ws/direction/v1/transit/": TRANSIT,
    "/ws/direction/v1/driving/": DRIVING,
    "/ws/direction/v1/bicycling/": WALKING,
    "/ws/distance/v1/matrix": _matrix,
    "/ws/weather/v1/": _weather,
}


def tencent_map(
    overrides: dict[str, object] | None = None, handler: Handler | None = None, **kwargs
) -> tuple[TencentMapProvider, list[httpx.Request]]:
    """一个接了假服务的 TencentMapProvider,以及它收到的所有请求。

    overrides:路径 -> 返回的 JSON(或者接收请求、返回 JSON 的函数),覆盖默认的返回;
    handler:完全自己处理请求(比如模拟网络错误、HTTP 500)。
    不做请求间隔和重试等待,测试不用真的等。"""
    seen: list[httpx.Request] = []
    table = {**DEFAULTS, **(overrides or {})}

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if handler is not None:
            return handler(request)
        body = table.get(request.url.path)
        if body is None:
            raise AssertionError(f"未预期的请求 {request.url}")
        result = body(request) if callable(body) else body
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json=result)

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    kwargs.setdefault("retry_delay", 0)
    kwargs.setdefault("min_interval", 0)
    return TencentMapProvider("test-key", client, **kwargs), seen


def error(status: int, message: str = "错误") -> dict:
    return {"status": status, "message": message, "request_id": "r1"}
