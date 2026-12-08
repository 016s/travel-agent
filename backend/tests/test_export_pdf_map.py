"""PDF 里每天的路线图(#25):POST /api/export/pdf 先向腾讯取好每天的静态图,再排版。

后端只把图片本身嵌进 PDF,腾讯 Key 不会出现在文件里;取图失败、没配 Key、台湾和境外都不影响导出。
"""

import asyncio
import re
import time
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from reportlab.lib.units import mm
from reportlab.platypus import Image, KeepTogether

from app.itinerary import Itinerary
from app.main import app, get_map_provider
from app.routemap import ATTRIBUTION, draw_itinerary_maps
from app.pdf_export import build_story, fit_image

import tencent_fakes
from tencent_fakes import NOT_FOUND, NO_CITY, error
from test_export_pdf_api import ITINERARY, paragraphs

STATIC_PATH = "/ws/staticmap/v2/"
CREDIT = "地图数据:腾讯地图"


def _jpeg(width: int, height: int) -> bytes:
    from PIL import Image as PILImage

    image = PILImage.effect_noise((width, height), 40).convert("RGB")
    out = BytesIO()
    image.save(out, "JPEG", quality=90)
    return out.getvalue()


# 真实的静态图是 1600x1000 的 JPEG(800*500、scale=2);默认的假图只有 1 个像素,按页宽缩放会变成 170 毫米高的正方形,
# 排版就和真的不一样了。这个文件里的假腾讯一律返回真实尺寸的图
MAP_JPEG = _jpeg(1600, 1000)


def realistic_static_map(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=MAP_JPEG, headers={"content-type": "image/jpeg"})


def tencent_map(overrides: dict | None = None, **kwargs):
    return tencent_fakes.tencent_map({STATIC_PATH: realistic_static_map, **(overrides or {})}, **kwargs)


def teardown_function():
    app.dependency_overrides.clear()


def export(provider, itinerary=ITINERARY):
    app.dependency_overrides[get_map_provider] = lambda: provider
    return TestClient(app).post("/api/export/pdf", json=itinerary)


def static_requests(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in seen if r.url.path == STATIC_PATH]


def flat(flowables):
    for f in flowables:
        if isinstance(f, KeepTogether):
            yield from flat(f._content)
        else:
            yield f


def images(story) -> list[Image]:
    return [f for f in flat(story) if isinstance(f, Image)]


def pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page\b", pdf))


def image_count(pdf: bytes) -> int:
    return len(re.findall(rb"/Subtype\s*/Image", pdf))


def with_places(*days: list[str]) -> dict:
    return {
        "destination": "成都",
        "days": [
            {"day": n, "items": [{"period": "morning", "place": p, "source": "model"} for p in places]}
            for n, places in enumerate(days, start=1)
        ],
    }


def story_with_maps(itinerary: dict):
    """向假腾讯取图,再排版:和接口做的事一样,但能直接检查排好的段落和图片。"""
    provider, seen = tencent_map()
    it = Itinerary.model_validate(itinerary)
    maps = asyncio.run(draw_itinerary_maps(provider, it.destination, [[i.place for i in d.items] for d in it.days]))
    return build_story(it, "2026-12-08", maps), maps, seen


# --- 有图 ---------------------------------------------------------------------------------


def test_each_day_gets_its_map_and_only_the_image_is_embedded_in_the_pdf():
    provider, seen = tencent_map()

    res = export(provider)

    assert res.status_code == 200 and res.content.startswith(b"%PDF")
    assert len(static_requests(seen)) == 2  # 两天各取一张
    assert image_count(res.content) == 1  # 假服务给两天的是同一张图,reportlab 把相同的图合并成一份
    assert len(images(story_with_maps(ITINERARY)[0])) == 2  # 排版时每天各放了一张
    assert pages(res.content) == 3  # 封面 + 两天,每天仍从新的一页开始
    # Key 只出现在发给腾讯的请求里,PDF 里没有它,也没有静态图的地址
    assert "test-key" in str(static_requests(seen)[0].url)
    assert b"test-key" not in res.content
    assert b"staticmap" not in res.content


def test_the_map_comes_after_the_title_and_weather_and_is_followed_by_the_credit_line():
    story, _, _ = story_with_maps(ITINERARY)

    first_day = list(flat(story))
    kinds = [type(f).__name__ for f in first_day]
    image_at = kinds.index("Image")
    text = list(paragraphs(story))
    assert text.index("第 1 天 · 2026-05-01") < text.index("天气:晴 18~27℃ 降水概率 10%(天气服务)")
    # 标题、横线、天气 -> 图 -> 来源 -> 第一个时段
    assert [type(f).__name__ for f in first_day[image_at - 3 : image_at]] == ["Paragraph", "Rule", "Paragraph"]
    after = first_day[image_at + 1]
    assert after.getPlainText() == CREDIT == ATTRIBUTION
    assert text.index(CREDIT) < text.index("上午")


def test_the_image_is_scaled_to_the_page_width_keeping_its_proportions():
    story, _, _ = story_with_maps(ITINERARY)

    for image in images(story):
        assert image.drawWidth == pytest.approx(170 * mm)  # A4 宽 210 毫米减去两边各 20 毫米
        assert image.drawHeight == pytest.approx(170 * mm * image.imageHeight / image.imageWidth)


def test_head_of_each_day_is_kept_together_so_a_title_is_never_left_alone_without_its_map():
    story, _, _ = story_with_maps(ITINERARY)

    heads = [f for f in story if isinstance(f, KeepTogether) and any(isinstance(x, Image) for x in f._content)]
    assert len(heads) == 2
    for head in heads:
        names = [type(x).__name__ for x in head._content]
        assert names[0] == "Paragraph" and names[-1] == "Paragraph"  # 标题 ... 来源


# --- 编号 ---------------------------------------------------------------------------------


def test_items_are_numbered_like_the_map_and_places_that_cannot_be_located_get_no_number():
    itinerary = with_places(["武侯祠", NOT_FOUND, "宽窄巷子"])
    story, maps, seen = story_with_maps(itinerary)

    text = list(paragraphs(story))
    assert maps[0].labels == ["1", None, "2"]
    assert "1. 武侯祠" in text and "2. 宽窄巷子" in text  # 和图上的标记同一个编号
    assert NOT_FOUND in text  # 定位不到的照常写出来,只是不编号
    assert len(static_requests(seen)[0].url.params.get_list("markers")) == 2


def test_numbers_follow_the_order_on_the_panel_even_when_the_model_listed_afternoon_first():
    story, maps, _ = story_with_maps(ITINERARY)  # 条目是下午的宽窄巷子在前,上午的武侯祠在后:面板上武侯祠在前

    text = list(paragraphs(story))
    assert maps[0].labels == ["1", "2"]
    assert text.index("1. 武侯祠") < text.index("2. 宽窄巷子")


# --- 没有图 -------------------------------------------------------------------------------


def test_without_maps_the_layout_is_unchanged_no_numbers_no_credit_line_no_image():
    it = Itinerary.model_validate(ITINERARY)

    story = build_story(it, "2026-12-08")

    text = list(paragraphs(story))
    assert images(story) == []
    assert CREDIT not in text
    assert "武侯祠" in text and "1. 武侯祠" not in text


def test_a_day_with_no_place_that_can_be_located_gets_no_image_no_placeholder_and_costs_no_static_map_quota():
    provider, seen = tencent_map()
    itinerary = with_places([NOT_FOUND, NOT_FOUND], ["武侯祠"])

    res = export(provider, itinerary)

    assert res.status_code == 200
    assert len(static_requests(seen)) == 1  # 只有第二天花了额度
    assert image_count(res.content) == 1
    assert pages(res.content) == 3


def test_days_without_any_place_name_do_not_even_look_anything_up():
    provider, seen = tencent_map()
    itinerary = {"destination": "成都", "days": [{"day": 1, "items": []}, {"day": 2, "items": [{"period": "morning", "place": "  ", "source": "model"}]}]}

    res = export(provider, itinerary)

    assert res.status_code == 200
    assert seen == []


# --- 失败不影响导出 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "static",
    [
        error(121, "每日调用量已达上限"),  # 额度用完
        error(120, "每秒请求量已达上限"),  # 被限流(重试后仍然失败)
        error(311, "key 格式错误"),  # Key 有问题
        lambda r: httpx.Response(500),  # 服务出错
        lambda r: httpx.Response(200, content=b"not an image", headers={"content-type": "image/jpeg"}),  # 返回的不是图片
    ],
    ids=["quota", "rate-limit", "bad-key", "http-500", "garbage-image"],
)
def test_when_the_map_cannot_be_fetched_the_pdf_is_still_produced_without_maps_or_numbers(static):
    provider, _ = tencent_map({STATIC_PATH: static})

    res = export(provider)

    assert res.status_code == 200 and res.content.startswith(b"%PDF")
    assert pages(res.content) == 3
    assert image_count(res.content) == 0
    assert b"test-key" not in res.content


def test_when_the_map_fails_the_text_has_no_numbers():
    provider, _ = tencent_map({STATIC_PATH: error(121)})
    it = Itinerary.model_validate(ITINERARY)
    maps = asyncio.run(draw_itinerary_maps(provider, "成都", [[i.place for i in d.items] for d in it.days]))

    story = build_story(it, "2026-12-08", maps)

    text = list(paragraphs(story))
    assert maps == {}
    assert "武侯祠" in text and "1. 武侯祠" not in text and CREDIT not in text


def test_without_a_tencent_key_the_pdf_is_produced_and_nothing_is_requested():
    res = export(None)

    assert res.status_code == 200 and res.content.startswith(b"%PDF")
    assert image_count(res.content) == 0
    assert pages(res.content) == 3


def test_a_destination_without_map_data_such_as_taiwan_or_abroad_gets_no_maps():
    provider, seen = tencent_map({"/ws/district/v1/search": NO_CITY})

    res = export(provider, {**ITINERARY, "destination": "台北"})

    assert res.status_code == 200
    assert image_count(res.content) == 0
    assert static_requests(seen) == []


def test_an_unexpected_error_while_drawing_one_day_does_not_stop_the_export_or_the_other_days(monkeypatch):
    provider, _ = tencent_map()
    real = __import__("app.routemap", fromlist=["draw_route_map"]).draw_route_map
    calls = []

    async def flaky(prov, city, places):
        calls.append(places)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return await real(prov, city, places)

    monkeypatch.setattr("app.routemap.draw_route_map", flaky)

    res = export(provider)

    assert res.status_code == 200
    assert len(calls) == 2
    assert image_count(res.content) == 1


# --- 额度和时间 ---------------------------------------------------------------------------


def test_exporting_the_same_days_again_uses_the_cache_and_spends_no_more_static_map_quota():
    provider, seen = tencent_map()

    export(provider)
    first = len(static_requests(seen))
    export(provider)

    assert first == 2
    assert len(static_requests(seen)) == 2


def test_a_change_to_one_day_only_draws_that_day_again():
    provider, seen = tencent_map()
    export(provider)
    changed = {**ITINERARY, "days": [ITINERARY["days"][0], {**ITINERARY["days"][1], "items": ITINERARY["days"][1]["items"][:1]}]}

    export(provider, changed)

    assert len(static_requests(seen)) == 3  # 第二天内容变了才重新取


def test_days_are_fetched_one_after_another_in_order_never_in_parallel():
    provider, seen = tencent_map()
    active = 0
    peak = 0
    real = provider.get_image

    async def watched(path, params, attempts=None):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0)
            return await real(path, params, attempts)
        finally:
            active -= 1

    provider.get_image = watched

    export(provider, with_places(["武侯祠"], ["锦里"], ["春熙路"]))

    assert peak == 1  # 静态图个人 Key 每秒并发 5:一张一张取,请求之间还有 TencentMapProvider 的间隔
    firsts = [r.url.params.get_list("markers")[0] for r in static_requests(seen)]
    assert [m.split("|")[-1] for m in firsts] == ["30.646,104.047", "30.647,104.049", "30.657,104.081"]


def test_the_export_waits_for_maps_only_up_to_a_limit_and_days_after_it_get_no_map():
    provider, _ = tencent_map()
    real = provider.get_image

    async def slow(path, params, attempts=None):
        await asyncio.sleep(0.2)
        return await real(path, params, attempts)

    provider.get_image = slow
    days = [["武侯祠"], ["锦里"], ["春熙路"], ["宽窄巷子"]]

    started = time.monotonic()
    maps = asyncio.run(draw_itinerary_maps(provider, "成都", days, budget=0.5))

    assert time.monotonic() - started < 0.9  # 没有等满四张(0.8 秒)
    assert set(maps) == {0, 1}  # 前两张赶上了,后面的不放图
    assert all(m.image for m in maps.values())


def test_the_default_wait_limit_is_twenty_seconds_and_the_endpoint_still_answers_when_it_runs_out(monkeypatch):
    from app import routemap

    assert routemap.PDF_MAP_BUDGET == 20.0
    monkeypatch.setattr(routemap, "PDF_MAP_BUDGET", 0.05)
    provider, _ = tencent_map()
    real = provider.get_image

    async def slow(path, params, attempts=None):
        await asyncio.sleep(0.3)
        return await real(path, params, attempts)

    provider.get_image = slow

    res = export(provider)

    assert res.status_code == 200 and res.content.startswith(b"%PDF")
    assert image_count(res.content) == 0
    assert pages(res.content) == 3


# --- 图片大小 -----------------------------------------------------------------------------


def test_an_oversized_image_is_shrunk_to_what_the_page_needs_before_embedding():
    from PIL import Image as PILImage

    original = _jpeg(1600, 1000)  # 静态图 scale=2 的实际尺寸

    fitted = fit_image(original)

    assert fitted is not None
    data, width, height = fitted
    assert width <= 1200 and width / height == pytest.approx(1.6, abs=0.01)
    assert len(data) < len(original)
    assert PILImage.open(BytesIO(data)).size == (width, height)


def test_a_small_image_is_embedded_as_it_is():
    original = _jpeg(400, 250)

    fitted = fit_image(original)

    assert fitted is not None and fitted[0] == original and fitted[1:] == (400, 250)


def test_an_unreadable_image_is_dropped_instead_of_breaking_the_export():
    assert fit_image(b"\xff\xd8\xffnot really a jpeg") is None
