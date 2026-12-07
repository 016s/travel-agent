"""TencentMapProvider 本身:签名、城市和地点的解析、错误码、周边搜索、耗时矩阵、跨城交通。

用假服务返回和真实接口同形状的 JSON(见 tencent_fakes.py);没有任何真实请求。"""

import hashlib

import pytest

from app.maps import (
    MapError,
    NoCoverageError,
    format_intercity,
    format_matrix,
    format_nearby,
    sign,
)
from tencent_fakes import (
    CHENGDU,
    limited_matrix,
    NO_CITY,
    NOT_FOUND,
    POIS,
    city,
    district_search,
    error,
    poi,
    route_body,
    tencent_map,
)


def md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


# --- 签名 ---------------------------------------------------------------------------


def test_the_signature_is_md5_of_the_path_the_sorted_raw_params_and_the_secret():
    params = {"key": "K", "address": "北京市海淀区"}

    assert sign("/ws/geocoder/v1/", params, "SK") == md5("/ws/geocoder/v1/?address=北京市海淀区&key=KSK")


def test_params_are_sorted_by_name_not_by_the_order_they_were_given():
    a = sign("/p", {"b": 1, "a": 2, "key": "K"}, "SK")
    b = sign("/p", {"key": "K", "a": 2, "b": 1}, "SK")

    assert a == b == md5("/p?a=2&b=1&key=KSK")


def test_an_existing_sig_is_left_out_of_the_signature():
    assert sign("/p", {"key": "K", "sig": "old"}, "SK") == sign("/p", {"key": "K"}, "SK")


def test_hash_percent_and_ampersand_are_encoded_before_signing():
    # 文档的方案二:值里有 # % & 时,先把它们编码再算 md5
    params = {"key": "K", "address": "海淀#7&1%"}

    assert sign("/p", params, "SK") == md5("/p?address=海淀%237%261%25&key=KSK")


async def test_requests_carry_a_signature_only_when_a_secret_key_is_configured():
    signed, seen = tencent_map(secret_key="SK")
    await signed.locate_city("成都")
    plain, seen_plain = tencent_map()
    await plain.locate_city("成都")

    request = seen[0]
    expected = sign("/ws/district/v1/search", {"keyword": "成都", "key": "test-key"}, "SK")
    assert request.url.params["sig"] == expected
    assert "sig" not in seen_plain[0].url.params


# --- 城市定位 -----------------------------------------------------------------------


async def test_a_city_name_with_or_without_the_suffix_finds_the_same_city():
    provider, _ = tencent_map()

    assert (await provider.locate_city("成都")).adcode == "510100"
    assert (await provider.locate_city("成都市")).adcode == "510100"


async def test_the_city_beats_a_district_with_the_same_name():
    found = district_search(city("220403", "西安", "西安区", 42.9, 125.1), city("610100", "西安", "西安市", 34.3, 108.9))
    provider, _ = tencent_map({"/ws/district/v1/search": found})

    assert (await provider.locate_city("西安")).adcode == "610100"


async def test_the_city_beats_the_province_with_the_same_name():
    found = district_search(city("220000", "吉林", "吉林省", 43.9, 125.3), city("220200", "吉林", "吉林市", 43.8, 126.5))
    provider, _ = tencent_map({"/ws/district/v1/search": found})

    assert (await provider.locate_city("吉林")).adcode == "220200"


async def test_names_that_only_contain_the_keyword_are_not_matches():
    found = district_search(city("510122", "双流", "成都市双流区", 30.5, 103.9))
    provider, _ = tencent_map({"/ws/district/v1/search": found})

    with pytest.raises(NoCoverageError):
        await provider.locate_city("成都")


async def test_a_municipality_is_a_covered_province_level_area():
    found = district_search(city("110000", "北京", "北京市", 39.9, 116.4))
    provider, _ = tencent_map({"/ws/district/v1/search": found})

    located = await provider.locate_city("北京")

    assert located.is_province and located.region_prefix == "11"
    assert located.contains(110105) and not located.contains(310101)


async def test_a_district_covers_the_whole_parent_city_but_is_searched_on_its_own():
    found = district_search(city("510181", "都江堰", "都江堰市", 31.0, 103.6))
    provider, _ = tencent_map({"/ws/district/v1/search": found})

    located = await provider.locate_city("都江堰")

    assert located.is_district and located.region_prefix == "5101"


async def test_a_directly_administered_county_is_treated_like_a_city():
    found = district_search(city("429004", "仙桃", "仙桃市", 30.3, 113.4))
    provider, _ = tencent_map({"/ws/district/v1/search": found})

    assert not (await provider.locate_city("仙桃")).is_district


# --- 地点解析 -----------------------------------------------------------------------


async def locate(provider, name: str):
    return await provider._locate_place(await provider.locate_city("成都"), name)


async def test_a_place_is_resolved_by_keyword_suggestion_within_the_city():
    provider, seen = tencent_map()

    place = await locate(provider, "宽窄巷子")

    assert (place.location, place.poi_id) == ("30.67,104.055", "1001")
    suggestion = next(r for r in seen if r.url.path == "/ws/place/v1/suggestion")
    assert suggestion.url.params["region"] == "510100" and suggestion.url.params["region_fix"] == "1"


def geocoded(reliability: int, adcode: str = "510105") -> dict:
    return {
        "status": 0,
        "result": {
            "location": {"lat": 30.66, "lng": 104.07},
            "ad_info": {"adcode": adcode},
            "reliability": reliability,
            "level": 9,
        },
    }


async def test_when_suggestion_finds_nothing_a_reliable_address_geocode_is_used():
    provider, seen = tencent_map({"/ws/geocoder/v1/": geocoded(8)})

    place = await locate(provider, NOT_FOUND)

    assert place.location == "30.66,104.07" and place.poi_id == ""
    geocode = next(r for r in seen if r.url.path == "/ws/geocoder/v1/")
    assert geocode.url.params["address"] == f"成都市{NOT_FOUND}"  # 地址里要带城市,不然算参数错误


@pytest.mark.parametrize("status", [121, 113])
async def test_when_suggestions_quota_is_used_up_or_not_granted_address_geocoding_is_the_backup(status):
    # 两个接口的额度是分开计的,一个用完了另一个还能用
    provider, _ = tencent_map({"/ws/place/v1/suggestion": error(status), "/ws/geocoder/v1/": geocoded(9)})

    place = await locate(provider, "宽窄巷子")

    assert place.location == "30.66,104.07"


async def test_when_both_quotas_are_used_up_the_error_says_so():
    provider, _ = tencent_map({"/ws/place/v1/suggestion": error(121), "/ws/geocoder/v1/": error(121)})

    with pytest.raises(MapError, match="额度已用完"):
        await locate(provider, "宽窄巷子")


async def test_an_unreliable_geocode_is_not_trusted():
    provider, _ = tencent_map({"/ws/geocoder/v1/": geocoded(5)})

    with pytest.raises(MapError, match="找不到地点"):
        await locate(provider, NOT_FOUND)


async def test_a_geocode_in_another_region_is_not_trusted_even_when_reliable():
    provider, _ = tencent_map({"/ws/geocoder/v1/": geocoded(10, adcode="110105")})

    with pytest.raises(MapError, match="找不到地点"):
        await locate(provider, NOT_FOUND)


async def test_a_geocode_with_no_result_means_the_place_was_not_found():
    provider, _ = tencent_map({"/ws/geocoder/v1/": error(347, "查询无结果")})

    with pytest.raises(MapError, match="找不到地点"):
        await locate(provider, NOT_FOUND)


# --- 错误码 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, expected",
    [
        (121, "今天的调用额度已用完"),
        (190, "没有配置好"),
        (199, "没有配置好"),
        (113, "没有配置好"),
        (111, "没有配置好"),
        (600, "返回错误"),
    ],
)
async def test_error_statuses_become_messages_that_do_not_leak_the_key(status, expected):
    provider, _ = tencent_map({"/ws/district/v1/search": error(status, "含 test-key 的原始信息")})

    with pytest.raises(MapError) as caught:
        await provider.locate_city("成都")

    assert expected in str(caught.value) and "test-key" not in str(caught.value)
    assert caught.value.code == str(status)


@pytest.mark.parametrize(
    "status, expected",
    [
        (326, "距离太近"),
        (374, "没有道路相连"),
        (373, "距离太远"),
        (335, "暂不支持公交查询"),
        (327, "没有公交站"),
        (379, "没有查到可用的公交路线"),
    ],
)
async def test_route_failures_are_explained_in_plain_words(status, expected):
    provider, _ = tencent_map({"/ws/direction/v1/transit/": error(status)})
    located = await provider.locate_city("成都")

    with pytest.raises(MapError, match=expected):
        await provider.route("成都", "宽窄巷子", "武侯祠", "transit")
    assert located.adcode == "510100"


async def test_a_route_response_without_routes_is_reported_as_no_route():
    provider, _ = tencent_map({"/ws/direction/v1/walking/": {"status": 0, "result": {"routes": []}}})

    with pytest.raises(MapError, match="没有查到可用的路线"):
        await provider.route("成都", "宽窄巷子", "武侯祠", "walking")


async def test_route_duration_is_minutes_and_is_rounded():
    provider, _ = tencent_map({"/ws/direction/v1/walking/": route_body(25.4, 1800.6)})

    route = await provider.route("成都", "宽窄巷子", "武侯祠", "walking")

    assert (route.minutes, route.distance_m) == (25, 1801)


async def test_transit_fare_is_converted_from_fen_and_toll_is_only_for_driving():
    provider, _ = tencent_map(
        {
            "/ws/direction/v1/transit/": route_body(30, 9000, price=250, toll=99),
            "/ws/direction/v1/driving/": route_body(20, 9000, price=250, toll=12.5),
        }
    )

    transit = await provider.route("成都", "宽窄巷子", "武侯祠", "transit")
    driving = await provider.route("成都", "宽窄巷子", "武侯祠", "driving")

    assert (transit.fare_yuan, transit.toll_yuan) == (2.5, None)
    assert (driving.toll_yuan, driving.fare_yuan) == (12.5, None)


async def test_a_driving_request_skips_the_turn_by_turn_steps():
    provider, seen = tencent_map()

    await provider.route("成都", "宽窄巷子", "武侯祠", "driving")

    assert next(r for r in seen if r.url.path == "/ws/direction/v1/driving/").url.params["no_step"] == "1"


# --- 周边搜索 -----------------------------------------------------------------------


async def test_nearby_search_stays_within_the_radius_and_never_auto_extends():
    body = {**POIS, "data": [poi("老码头火锅", 30.67, 104.05, _distance=312.6, tel="028-123", category="美食:中餐厅:火锅店")]}
    provider, seen = tencent_map({"/ws/place/v1/search": body})

    nearby = await provider.search_nearby("成都", "宽窄巷子", "火锅", 500)

    params = next(r for r in seen if r.url.path == "/ws/place/v1/search").url.params
    assert params["boundary"] == "nearby(30.67,104.055,500,0)"  # 末尾的 0:不自动扩大范围
    assert params["orderby"] == "_distance"
    assert nearby.center == "宽窄巷子"
    only = nearby.places[0]
    assert (only.name, only.distance_m, only.tel) == ("老码头火锅", 313, "028-123")


async def test_nearby_radius_is_capped_at_the_interfaces_limit():
    provider, seen = tencent_map()

    await provider.search_nearby("成都", "宽窄巷子", "火锅", 5000)

    assert "nearby(30.67,104.055,1000,0)" == next(
        r for r in seen if r.url.path == "/ws/place/v1/search"
    ).url.params["boundary"]


async def test_nearby_with_no_results_is_an_empty_list_not_an_error():
    provider, _ = tencent_map({"/ws/place/v1/search": error(347, "查询无结果")})

    nearby = await provider.search_nearby("成都", "宽窄巷子", "火锅", 1000)

    assert nearby.places == []
    assert "没有搜到" in format_nearby("成都", "火锅", 1000, nearby)


async def test_a_place_that_cannot_be_found_cannot_be_the_center_of_a_nearby_search():
    provider, _ = tencent_map({"/ws/geocoder/v1/": error(347)})

    with pytest.raises(MapError, match="找不到地点"):
        await provider.search_nearby("成都", NOT_FOUND, "火锅", 500)


def test_a_phone_that_is_the_literal_string_null_is_dropped():
    from app.maps import _place

    assert _place(poi("某店", 30.6, 104.0, tel="null")).tel == ""


# --- 耗时矩阵 -----------------------------------------------------------------------


def matrix_requests(seen) -> list[int]:
    """每个距离矩阵请求要算的起终点对数。"""
    return [
        len(r.url.params["from"].split(";")) * len(r.url.params["to"].split(";"))
        for r in seen
        if r.url.path == "/ws/distance/v1/matrix"
    ]


PLACES4 = ["宽窄巷子", "武侯祠", "锦里", "春熙路"]


def expected_minutes(names: list[str]) -> list[list[int]]:
    from tencent_fakes import SPOTS, matrix_minutes

    where = {n: f"{SPOTS[n][1]},{SPOTS[n][2]}" for n in names}
    return [[matrix_minutes(where[a], where[b]) for b in names] for a in names]


async def test_matrix_durations_are_converted_from_seconds_to_minutes():
    provider, seen = tencent_map()

    matrix = await provider.travel_matrix("成都", PLACES4[:3], "driving")

    assert matrix.names == PLACES4[:3]
    assert matrix.minutes == expected_minutes(PLACES4[:3])  # 假服务返回的是秒
    assert matrix.meters[0][1] == matrix.minutes[0][1] * 1000
    request = next(r for r in seen if r.url.path == "/ws/distance/v1/matrix")
    assert request.url.params["mode"] == "driving"
    assert request.url.params["from"] == request.url.params["to"]
    assert request.url.params["from"].count(";") == 2


async def test_a_big_enough_concurrency_quota_computes_the_whole_matrix_in_one_request():
    provider, seen = tencent_map({"/ws/distance/v1/matrix": limited_matrix(625)})

    await provider.travel_matrix("成都", PLACES4, "driving")

    assert matrix_requests(seen) == [16]


async def test_a_small_concurrency_quota_falls_back_to_one_request_per_origin():
    # 真实的个人 Key:并发 5 对,一次请求超过 5 对就报 120
    provider, seen = tencent_map({"/ws/distance/v1/matrix": limited_matrix(5)}, chunk_pause=0)

    matrix = await provider.travel_matrix("成都", PLACES4, "driving")

    assert matrix_requests(seen) == [16, 3, 3, 3, 3]  # 先试一次(被限流,不重试),再每个起点一个请求
    assert matrix.minutes == expected_minutes(PLACES4)  # 结果和一次算完的一样
    assert all(matrix.minutes[i][i] == 0 and matrix.meters[i][i] == 0 for i in range(4))


async def test_once_rate_limited_later_matrices_go_straight_to_batches():
    provider, seen = tencent_map({"/ws/distance/v1/matrix": limited_matrix(5)}, chunk_pause=0)
    await provider.travel_matrix("成都", PLACES4, "driving")
    seen.clear()

    await provider.travel_matrix("成都", PLACES4[:3], "walking")

    assert matrix_requests(seen) == [2, 2, 2]  # 不再先试一次算完


async def test_six_places_need_one_request_of_five_pairs_per_origin():
    names = PLACES4 + ["杜甫草堂", "人民公园"]
    provider, seen = tencent_map({"/ws/distance/v1/matrix": limited_matrix(5)}, chunk_pause=0)

    matrix = await provider.travel_matrix("成都", names, "walking")

    assert matrix_requests(seen) == [36, 5, 5, 5, 5, 5, 5]
    assert len(matrix.minutes) == 6 and all(m is not None for row in matrix.minutes for m in row)


async def test_batches_are_spaced_out_to_stay_under_the_per_second_quota():
    import time

    provider, _ = tencent_map({"/ws/distance/v1/matrix": limited_matrix(5)}, chunk_pause=0.05)
    started = time.monotonic()

    await provider.travel_matrix("成都", PLACES4, "driving")

    assert time.monotonic() - started >= 0.15  # 4 个批次,中间 3 次停顿


async def test_still_rate_limited_in_batches_gives_up_with_a_clear_error():
    provider, _ = tencent_map({"/ws/distance/v1/matrix": error(120)}, chunk_pause=0)

    with pytest.raises(MapError, match="太频繁"):
        await provider.travel_matrix("成都", PLACES4[:2], "driving")


async def test_a_pair_without_a_road_has_only_a_straight_line_distance():
    def rows(request):
        return {
            "status": 0,
            "result": {
                "rows": [
                    {"elements": [{"distance": 0, "duration": 0}, {"distance": 900, "status": 4}]},
                    {"elements": [{"distance": 900, "status": 4}, {"distance": 0, "duration": 0}]},
                ]
            },
        }

    provider, _ = tencent_map({"/ws/distance/v1/matrix": rows})

    matrix = await provider.travel_matrix("成都", ["宽窄巷子", "武侯祠"], "walking")

    assert matrix.minutes[0][1] is None and matrix.meters[0][1] == 900
    assert "附近没有路,直线约 900 米" in format_matrix("成都", matrix)


async def test_duplicate_and_blank_places_are_dropped_before_asking():
    provider, seen = tencent_map()

    matrix = await provider.travel_matrix("成都", ["宽窄巷子", " ", "武侯祠", "宽窄巷子"], "driving")

    assert matrix.names == ["宽窄巷子", "武侯祠"]
    assert next(r for r in seen if r.url.path == "/ws/distance/v1/matrix").url.params["from"].count(";") == 1


@pytest.mark.parametrize(
    "places, mode, expected",
    [
        (["宽窄巷子"], "driving", "至少要给出两个"),
        (["宽窄巷子", "宽窄巷子"], "driving", "至少要给出两个"),
        ([f"地点{i}" for i in range(7)], "driving", "最多一次查 6 个"),
        (["宽窄巷子", "武侯祠"], "transit", "不支持出行方式"),
    ],
)
async def test_matrix_rejects_bad_requests_before_calling_the_service(places, mode, expected):
    provider, seen = tencent_map()

    with pytest.raises(ValueError, match=expected):
        await provider.travel_matrix("成都", places, mode)
    assert seen == []


async def test_matrix_failure_for_places_without_roads_is_explained():
    provider, _ = tencent_map({"/ws/distance/v1/matrix": error(333, "存在无法吸附的坐标点")})

    with pytest.raises(MapError, match="附近没有道路"):
        await provider.travel_matrix("成都", ["宽窄巷子", "武侯祠"], "driving")


# --- 跨城交通 -----------------------------------------------------------------------

CHONGQING = city("500000", "重庆", "重庆市", 29.56, 106.55)

INTERCITY = {
    "status": 0,
    "message": "query ok",
    "result": {
        "routes": [
            {
                "distance": 300000,
                "duration": 95,
                "price": 15500,
                "steps": [
                    {"mode": "WALKING", "distance": 800, "duration": 12},
                    {"mode": "WALKING", "distance": 40, "duration": 1},
                    {
                        "mode": "TRANSIT",
                        "lines": [
                            {
                                "vehicle": "RAIL",
                                "title": "G8501",
                                "geton": {"title": "成都东"},
                                "getoff": {"title": "重庆北"},
                                "departure_time": "08:12",
                                "arrive_time": "09:50",
                                "days_count": 0,
                            }
                        ],
                    },
                    {"mode": "TRANSIT", "lines": [{"vehicle": "SUBWAY", "title": "3号线", "geton": {"title": "龙头寺"}, "getoff": {"title": "红旗河沟"}}]},
                ],
            },
            {"distance": 1, "duration": 3000, "steps": "坏数据"},
        ]
    },
}


def two_cities(request):
    keyword = request.url.params["keyword"]
    return district_search(CHENGDU if keyword == "成都" else CHONGQING)


async def test_intercity_options_list_trains_with_times_and_the_fare_in_yuan():
    provider, seen = tencent_map({"/ws/district/v1/search": two_cities, "/ws/direction/v1/transit/": INTERCITY})

    options = await provider.intercity("成都", "重庆")

    assert len(options) == 1  # 解析不了的那条被丢掉,不影响别的
    option = options[0]
    assert (option.minutes, option.distance_m, option.price_yuan) == (95, 300000, 155.0)
    assert option.legs == [
        "步行约 800 米",  # 40 米的站内换乘不值得一提
        "火车 G8501 成都东→重庆北 08:12→09:50",
        "地铁 3号线 龙头寺→红旗河沟",
    ]
    params = next(r for r in seen if r.url.path == "/ws/direction/v1/transit/").url.params
    assert params["from"] == "30.572815,104.066801" and params["to"] == "29.56,106.55"
    assert params["price_unit"] == "1" and params["policy"] == "RECOMMEND"


async def test_the_arrival_time_is_read_from_either_field_name_the_real_service_uses_arrive_time():
    # 文档写 arrival_time,真实返回是 arrive_time;同日到达时 days_count 真实返回 0
    def one(**times):
        line = {"vehicle": "RAIL", "title": "G8617", "geton": {"title": "成都东"}, "getoff": {"title": "沙坪坝"}, "days_count": 0, **times}
        return {"status": 0, "result": {"routes": [{"distance": 1, "duration": 63, "steps": [{"mode": "TRANSIT", "lines": [line]}]}]}}

    for field in ("arrive_time", "arrival_time"):
        provider, _ = tencent_map({"/ws/district/v1/search": two_cities, "/ws/direction/v1/transit/": one(departure_time="12:20", **{field: "13:23"})})

        options = await provider.intercity("成都", "重庆")

        assert options[0].legs == ["火车 G8617 成都东→沙坪坝 12:20→13:23"]


async def test_an_overnight_train_is_marked_as_arriving_the_next_day():
    body = {
        "status": 0,
        "result": {
            "routes": [
                {
                    "distance": 1,
                    "duration": 900,
                    "steps": [
                        {
                            "mode": "TRANSIT",
                            "lines": [
                                {
                                    "vehicle": "RAIL",
                                    "title": "K1",
                                    "geton": {"title": "成都"},
                                    "getoff": {"title": "北京西"},
                                    "departure_time": "22:00",
                                    "arrive_time": "13:00",
                                    "days_count": 0,
                                }
                            ],
                        }
                    ],
                }
            ]
        },
    }
    provider, _ = tencent_map({"/ws/district/v1/search": two_cities, "/ws/direction/v1/transit/": body})

    options = await provider.intercity("成都", "重庆")

    assert options[0].legs == ["火车 K1 成都→北京西 22:00→13:00(次日)"]
    assert "15 小时 0 分钟" in format_intercity("成都", "北京", options)


async def test_no_public_transport_between_the_cities_is_an_empty_result_with_a_hint():
    provider, _ = tencent_map({"/ws/district/v1/search": two_cities, "/ws/direction/v1/transit/": error(335)})

    options = await provider.intercity("成都", "重庆")

    assert options == []
    assert "web_search" in format_intercity("成都", "重庆", options)


async def test_intercity_to_an_uncovered_city_is_not_covered():
    provider, _ = tencent_map({"/ws/district/v1/search": lambda r: NO_CITY if r.url.params["keyword"] == "东京" else district_search(CHENGDU)})

    with pytest.raises(NoCoverageError):
        await provider.intercity("成都", "东京")


async def test_at_most_three_options_are_kept():
    many = {"status": 0, "result": {"routes": [{"distance": 1, "duration": 10 * i, "steps": []} for i in range(1, 6)]}}
    provider, _ = tencent_map({"/ws/district/v1/search": two_cities, "/ws/direction/v1/transit/": many})

    assert len(await provider.intercity("成都", "重庆")) == 3
