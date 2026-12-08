"""每天的路线图(#23 第一部分):POST /api/map/route。

后端把当天的地名解析成坐标,用腾讯静态图 v2 画出带编号的标记和折线,前端只拿到图片本身。
腾讯 Key 只出现在发往腾讯的请求里,不进入返回给前端的任何内容。
"""

import base64

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app, get_map_provider
from app.maps import TencentMapProvider
from app.routemap import build_static_params

from tencent_fakes import NOT_FOUND, PNG, error, tencent_map

STATIC_PATH = "/ws/staticmap/v2/"


def teardown_function():
    app.dependency_overrides.clear()


def post(provider, places: list[str], city: str = "成都"):
    app.dependency_overrides[get_map_provider] = lambda: provider
    return TestClient(app).post("/api/map/route", json={"city": city, "places": places})


def static_requests(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in seen if r.url.path == STATIC_PATH]


def test_draws_numbered_markers_in_order_and_returns_only_the_image():
    provider, seen = tencent_map()

    res = post(provider, ["武侯祠", "宽窄巷子", "春熙路"])

    body = res.json()
    assert res.status_code == 200
    assert body["labels"] == ["1", "2", "3"]
    assert body["image"].startswith("data:image/png;base64,")
    assert base64.b64decode(body["image"].split(",", 1)[1]) == PNG
    request = static_requests(seen)[0]
    markers = request.url.params.get_list("markers")
    assert len(markers) == 3
    # 腾讯的坐标是「纬度,经度」;编号按传入的顺序
    assert markers == [
        "size:large|color:red|label:1|30.646,104.047",
        "size:large|color:red|label:2|30.67,104.055",
        "size:large|color:red|label:3|30.657,104.081",
    ]
    # 折线按同样的顺序把三个点连起来
    assert request.url.params["path"].endswith("30.646,104.047|30.67,104.055|30.657,104.081")


def test_the_map_key_never_reaches_the_frontend():
    provider, seen = tencent_map()

    res = post(provider, ["武侯祠", "宽窄巷子"])

    assert "test-key" in str(static_requests(seen)[0].url)  # 发给腾讯的请求里有
    assert "test-key" not in res.text  # 返回给前端的内容里没有
    assert "key" not in res.json()


def test_places_that_cannot_be_located_are_skipped_and_do_not_take_a_number():
    provider, seen = tencent_map()

    res = post(provider, ["武侯祠", NOT_FOUND, "宽窄巷子"])

    assert res.json()["labels"] == ["1", None, "2"]
    assert len(static_requests(seen)[0].url.params.get_list("markers")) == 2


def test_when_no_place_can_be_located_nothing_is_drawn_and_no_static_map_quota_is_spent():
    provider, seen = tencent_map()

    res = post(provider, [NOT_FOUND, NOT_FOUND])

    body = res.json()
    assert res.status_code == 200
    assert body["image"] is None
    assert body["labels"] == [None, None]
    assert "没有能定位的地点" in body["message"]
    assert static_requests(seen) == []  # 不白花静态图的额度


def test_a_day_with_a_single_place_still_gets_a_map_with_just_that_marker_and_no_line():
    provider, seen = tencent_map()

    res = post(provider, ["武侯祠"])

    body = res.json()
    assert res.status_code == 200
    assert body["image"].startswith("data:image/")
    assert body["labels"] == ["1"]
    request = static_requests(seen)[0]
    assert request.url.params.get_list("markers") == ["size:large|color:red|label:1|30.646,104.047"]
    assert "path" not in request.url.params  # 折线至少要 2 个点,一个点只画标记


def test_when_only_one_of_several_places_can_be_located_it_is_still_drawn_alone():
    provider, seen = tencent_map()

    res = post(provider, [NOT_FOUND, "武侯祠"])

    assert res.json()["labels"] == [None, "1"]
    request = static_requests(seen)[0]
    assert len(request.url.params.get_list("markers")) == 1 and "path" not in request.url.params


def test_a_place_resolving_outside_china_is_not_drawn():
    provider, seen = tencent_map(
        {"/ws/place/v1/suggestion": lambda r: _suggest_at(r.url.params["keyword"], 60.0, 104.0)}
    )

    res = post(provider, ["武侯祠", "宽窄巷子"])

    assert res.json()["image"] is None
    assert static_requests(seen) == []


def _suggest_at(keyword: str, lat: float, lng: float) -> dict:
    return {
        "status": 0,
        "count": 1,
        "data": [{"id": "1", "title": keyword, "type": 0, "location": {"lat": lat, "lng": lng}, "adcode": 510104}],
    }


def test_taiwan_and_abroad_have_no_map():
    provider, seen = tencent_map({"/ws/district/v1/search": {"status": 347, "message": "无结果"}})

    res = post(provider, ["东京塔", "浅草寺"], city="东京")

    body = res.json()
    assert res.status_code == 200
    assert body["image"] is None
    assert "没有实时地图数据" in body["message"]
    assert static_requests(seen) == []


def test_no_map_key_means_the_feature_is_off():
    app.dependency_overrides[get_map_provider] = lambda: None

    res = TestClient(app).post("/api/map/route", json={"city": "成都", "places": ["武侯祠", "宽窄巷子"]})

    assert res.status_code == 503


@pytest.mark.parametrize(
    "failure, expect",
    [
        (error(121, "每日调用量已达上限"), "额度"),
        (error(120, "每秒请求量已达上限"), "频繁"),
        (error(113, "未开通此服务"), "没有配置好"),
    ],
)
def test_static_map_failures_degrade_to_a_placeholder_with_a_reason(failure, expect):
    provider, _ = tencent_map({STATIC_PATH: failure})

    res = post(provider, ["武侯祠", "宽窄巷子"])

    body = res.json()
    assert res.status_code == 200
    assert body["image"] is None
    assert expect in body["message"]
    assert "test-key" not in res.text


def test_a_network_error_degrades_without_leaking_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == STATIC_PATH:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json=_suggest_at(request.url.params["keyword"], 30.65, 104.05))

    provider, _ = tencent_map(handler=handler)

    res = post(provider, ["武侯祠", "宽窄巷子"])

    assert res.status_code == 200
    assert res.json()["image"] is None
    assert "test-key" not in res.text


def test_an_unexpected_non_image_response_degrades():
    provider, _ = tencent_map({STATIC_PATH: lambda r: httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})})

    res = post(provider, ["武侯祠", "宽窄巷子"])

    assert res.status_code == 200
    assert res.json()["image"] is None


def test_the_same_day_is_only_drawn_once_and_failures_are_not_cached():
    provider, seen = tencent_map()

    post(provider, ["武侯祠", "宽窄巷子"])
    again = post(provider, ["武侯祠", "宽窄巷子"])

    assert again.json()["image"] is not None
    assert len(static_requests(seen)) == 1
    post(provider, ["宽窄巷子", "武侯祠"])  # 顺序变了就是另一张图
    assert len(static_requests(seen)) == 2

    failing, failing_seen = tencent_map({STATIC_PATH: error(121)})
    post(failing, ["春熙路", "宽窄巷子"])
    post(failing, ["春熙路", "宽窄巷子"])
    assert len(static_requests(failing_seen)) == 2  # 失败不缓存,下次还会再试


def test_request_limits():
    provider, _ = tencent_map()
    app.dependency_overrides[get_map_provider] = lambda: provider
    client = TestClient(app)

    assert client.post("/api/map/route", json={"city": "成都", "places": []}).status_code == 422
    assert client.post("/api/map/route", json={"city": "成都", "places": ["a"] * 31}).status_code == 422
    assert client.post("/api/map/route", json={"city": "", "places": ["武侯祠", "宽窄巷子"]}).status_code == 422


def test_more_points_than_markers_allowed_are_cut_off_not_failed(monkeypatch):
    monkeypatch.setattr("app.routemap.MAX_MARKERS", 3)
    provider, seen = tencent_map()

    res = post(provider, [f"地点{i}" for i in range(5)])

    assert res.json()["labels"] == ["1", "2", "3", None, None]
    assert len(static_requests(seen)[0].url.params.get_list("markers")) == 3


# --- 请求参数的拼装(纯函数) ---


def test_params_use_lat_lng_order_and_a_padded_bounds_box_southwest_first():
    params = build_static_params([("1", "30.646,104.047"), ("2", "30.670,104.055")])

    south, north = (part.split(",") for part in params["bounds"].split(";"))
    assert float(south[0]) < 30.646 and float(south[1]) < 104.047  # 西南角在前,且留了边距
    assert float(north[0]) > 30.670 and float(north[1]) > 104.055
    assert params["markers"][0] == "size:large|color:red|label:1|30.646,104.047"
    assert params["path"].endswith("30.646,104.047|30.670,104.055")


def test_params_ask_for_a_small_jpeg_and_an_opaque_line():
    params = build_static_params([("1", "30.646,104.047"), ("2", "30.670,104.055")])

    assert params["format"] == "jpg"  # 同样的图,PNG 要 2 MB+,JPEG 不到 300 KB
    # 颜色 24 位:不带 alpha 就是不透明(32 位的最后两位 00=不透明、FF=全透明,写错线会变淡)
    assert "color:0x1E5AD2|" in params["path"]


def test_a_jpeg_from_the_service_is_labelled_as_jpeg():
    jpeg = bytes.fromhex("ffd8ffe0") + b"0" * 20
    provider, _ = tencent_map(
        {STATIC_PATH: lambda r: httpx.Response(200, content=jpeg, headers={"content-type": "image/jpeg"})}
    )

    res = post(provider, ["武侯祠", "宽窄巷子"])

    assert res.json()["image"].startswith("data:image/jpeg;base64,")


def test_an_image_we_do_not_recognise_degrades():
    provider, _ = tencent_map(
        {STATIC_PATH: lambda r: httpx.Response(200, content=b"GIF89a....", headers={"content-type": "image/gif"})}
    )

    res = post(provider, ["武侯祠", "宽窄巷子"])

    assert res.status_code == 200
    assert res.json()["image"] is None
    assert res.json()["message"]


def test_params_stay_within_the_interface_limits():
    params = build_static_params([("1", "30.646,104.047"), ("2", "30.670,104.055")])

    width, height = (int(n) for n in params["size"].split("*"))
    assert width <= 900 and height <= 900  # scale=2 时 size 建议不超过 900*900
    assert params["scale"] == 2
    assert len(params["markers"]) <= 50


def test_a_single_point_gets_a_marker_a_sane_bounds_box_and_no_path():
    params = build_static_params([("1", "30.646,104.047")])

    assert params["markers"] == ["size:large|color:red|label:1|30.646,104.047"]
    assert "path" not in params
    south, north = (part.split(",") for part in params["bounds"].split(";"))
    assert float(north[0]) - float(south[0]) > 0.005  # 单点也不会缩放到最大级别


def test_two_points_at_the_same_spot_still_get_a_sane_bounds_box():
    params = build_static_params([("1", "30.646,104.047"), ("2", "30.646,104.047")])

    south, north = (part.split(",") for part in params["bounds"].split(";"))
    assert float(north[0]) - float(south[0]) > 0.005  # 不会缩放到最大级别


def test_signed_requests_include_repeated_markers_in_the_signature():
    provider, seen = tencent_map(secret_key="sk")
    assert isinstance(provider, TencentMapProvider)

    post(provider, ["武侯祠", "宽窄巷子"])

    request = static_requests(seen)[0]
    assert "sig" in request.url.params


# --- 可拖动地图:只要坐标(不画静态图,不花静态图额度) ---


def post_points(provider, places: list[str], city: str = "成都"):
    app.dependency_overrides[get_map_provider] = lambda: provider
    return TestClient(app).post("/api/map/points", json={"city": city, "places": places})


def test_points_returns_coordinates_in_order_with_numbers_and_draws_no_image():
    provider, seen = tencent_map()

    res = post_points(provider, ["武侯祠", "宽窄巷子", "春熙路"])

    body = res.json()
    assert res.status_code == 200
    assert body["labels"] == ["1", "2", "3"]
    assert body["points"] == [
        {"lat": 30.646, "lng": 104.047},
        {"lat": 30.67, "lng": 104.055},
        {"lat": 30.657, "lng": 104.081},
    ]
    assert body["message"] is None
    assert static_requests(seen) == []  # 交互地图由浏览器自己画,不花静态图额度


def test_points_skips_places_that_cannot_be_located():
    provider, _ = tencent_map()

    body = post_points(provider, ["武侯祠", NOT_FOUND, "宽窄巷子"]).json()

    assert body["labels"] == ["1", None, "2"]
    assert body["points"][1] is None
    assert body["points"][2] == {"lat": 30.67, "lng": 104.055}


def test_points_with_no_locatable_place_gives_a_reason_and_no_points():
    provider, _ = tencent_map()

    body = post_points(provider, [NOT_FOUND, NOT_FOUND]).json()

    assert body["points"] == [None, None]
    assert body["labels"] == [None, None]
    assert "没有能定位的地点" in body["message"]


def test_points_for_a_single_place_returns_that_one_point():
    provider, _ = tencent_map()

    body = post_points(provider, ["武侯祠"]).json()

    assert body["points"] == [{"lat": 30.646, "lng": 104.047}]
    assert body["labels"] == ["1"]
    assert body["message"] is None


def test_points_for_taiwan_or_abroad_say_there_is_no_map_data():
    provider, _ = tencent_map({"/ws/district/v1/search": {"status": 347, "message": "无结果"}})

    body = post_points(provider, ["东京塔", "浅草寺"], city="东京").json()

    assert body["points"] == [None, None]
    assert "没有实时地图数据" in body["message"]


def test_points_without_a_map_key_is_503_and_never_leaks_the_key():
    app.dependency_overrides[get_map_provider] = lambda: None
    assert TestClient(app).post("/api/map/points", json={"city": "成都", "places": ["a", "b"]}).status_code == 503

    provider, _ = tencent_map()
    assert "test-key" not in post_points(provider, ["武侯祠", "宽窄巷子"]).text


def test_the_same_places_are_not_resolved_twice():
    provider, seen = tencent_map()

    post_points(provider, ["武侯祠", "宽窄巷子"])
    first = len(seen)
    post_points(provider, ["宽窄巷子", "武侯祠"])  # 只是调了顺序:坐标都有缓存

    assert len(seen) == first


# --- 浏览器端的地图 Key(腾讯 JavaScript API):另一把 Key,不是后端调 WebService 用的那把 ---


def test_map_config_gives_the_js_key_only_when_configured(monkeypatch):
    client = TestClient(app)
    monkeypatch.delenv("TENCENT_MAP_JS_KEY", raising=False)
    monkeypatch.delenv("TENCENT_MAP_JS_PROXY", raising=False)
    assert client.get("/api/map/config").json() == {"js_key": None, "js_proxy": None}

    monkeypatch.setenv("TENCENT_MAP_JS_KEY", "  js-key-123  ")
    assert client.get("/api/map/config").json() == {"js_key": "js-key-123", "js_proxy": None}


def test_map_config_can_give_a_proxy_address_instead_so_no_key_reaches_the_browser(monkeypatch):
    # 腾讯手册的「代理服务转发方式接入key」:Key 留在自己的服务器上,浏览器只知道代理地址
    monkeypatch.setenv("TENCENT_MAP_JS_KEY", "js-key-123")
    monkeypatch.setenv("TENCENT_MAP_JS_PROXY", " http://127.0.0.1:8080/_TMapService ")

    body = TestClient(app).get("/api/map/config").json()

    assert body == {"js_key": None, "js_proxy": "http://127.0.0.1:8080/_TMapService"}  # 有代理就不再给 Key


def test_map_config_never_reveals_the_webservice_key(monkeypatch):
    monkeypatch.setenv("TENCENT_MAP_KEY", "secret-webservice-key")
    monkeypatch.setenv("TENCENT_MAP_SK", "secret-sk")
    monkeypatch.delenv("TENCENT_MAP_JS_KEY", raising=False)
    monkeypatch.delenv("TENCENT_MAP_JS_PROXY", raising=False)

    res = TestClient(app).get("/api/map/config")

    assert "secret-webservice-key" not in res.text and "secret-sk" not in res.text
