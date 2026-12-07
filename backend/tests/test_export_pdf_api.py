"""导出 PDF:接口返回的是 PDF;内容(封面、按天分页、未核对、未确认、不含笔记)按排好的段落检查。"""

import re

from fastapi.testclient import TestClient
from reportlab.platypus import KeepTogether, PageBreak, Paragraph

from app.main import app
from app.pdf_export import build_story

ITINERARY = {
    "destination": "成都",
    "start_date": "2026-05-01",
    "travelers": 2,
    "budget_level": "中等",
    "assumptions": ["默认 3 天", "默认住市区"],
    "days": [
        {
            "day": 1,
            "date": "2026-05-01",
            "weather": {"summary": "晴", "temp_min": 18, "temp_max": 27, "precipitation_probability": 10},
            "items": [
                {"period": "afternoon", "place": "宽窄巷子", "description": "逛老街", "source": "model"},
                {
                    "period": "morning",
                    "place": "武侯祠",
                    "description": "看三国遗迹",
                    "transport": "地铁",
                    "travel_minutes": 25,
                    "source": "map",
                    "stale": True,
                    "facts": [
                        {
                            "kind": "opening_hours",
                            "text": "每日 8:00-18:00",
                            "url": "https://example.com/wh",
                            "site_name": "武侯祠官网",
                            "page_date": "2026-03-31",
                            "checked_on": "2026-12-07",
                            "official": True,
                        },
                        {"kind": "ticket_price", "text": "未确认", "unconfirmed": True},
                    ],
                },
            ],
        },
        {
            "day": 2,
            "items": [
                {"period": "morning", "place": "熊猫基地", "source": "model", "user_edited": True},
                {"period": "evening", "place": "夜宵摊", "period_label": "夜宵", "source": "model"},
            ],
        },
    ],
}


def paragraphs(flowables):
    """按顺序取出所有段落的纯文本(KeepTogether 里的也取)。"""
    for f in flowables:
        if isinstance(f, KeepTogether):
            yield from paragraphs(f._content)
        elif isinstance(f, Paragraph):
            yield f.getPlainText()


def test_export_returns_a_pdf_file():
    response = TestClient(app).post("/api/export/pdf", json=ITINERARY)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    # 封面 + 两天,每天从新的一页开始
    assert len(re.findall(rb"/Type\s*/Page\b", response.content)) == 3


def test_export_embeds_the_chinese_font():
    pdf = TestClient(app).post("/api/export/pdf", json=ITINERARY).content

    assert b"Voyage-Sans-SC-Regular" in pdf  # 字体嵌进文件里,不依赖阅读器所在电脑的字体
    assert b"FontFile2" in pdf


def test_export_rejects_a_broken_itinerary():
    response = TestClient(app).post("/api/export/pdf", json={"days": []})

    assert response.status_code == 422


def test_each_day_starts_on_a_new_page_after_the_cover():
    from app.itinerary import Itinerary

    story = build_story(Itinerary.model_validate(ITINERARY), "2026-12-07")

    assert sum(isinstance(f, PageBreak) for f in story) == 2


def test_cover_and_days_content():
    from app.itinerary import Itinerary

    text = list(paragraphs(build_story(Itinerary.model_validate(ITINERARY), "2026-12-07")))

    assert "成都行程" in text
    assert "2026-05-01 · 2 人 · 中等 · 共 2 天" in text
    assert "待确认的假设" in text and "默认 3 天" in text
    assert "第 1 天 · 2026-05-01" in text
    assert "天气:晴 18~27℃ 降水概率 10%(天气服务)" in text
    assert "第 2 天 · 2026-05-02" in text  # 第 2 天没写日期,按开始日期推出
    # 上午的武侯祠排在下午的宽窄巷子前面,和面板一致
    assert text.index("武侯祠") < text.index("宽窄巷子")
    # 自定义时段单独成一组,不并进内置时段
    assert "夜宵" in text


def test_stale_items_say_unchecked_and_missing_facts_say_unconfirmed():
    from app.itinerary import Itinerary

    text = list(paragraphs(build_story(Itinerary.model_validate(ITINERARY), "2026-12-07")))

    assert "地图数据 · 未核对" in text
    assert "交通:地铁 · 25 分钟" in text
    assert "开放时间:每日 8:00-18:00(官方 · 武侯祠官网 · 页面日期 2026-03-31 · 查询于 2026-12-07)" in text
    assert "门票:未确认" in text
    assert "用户改过" in text  # 用户改过的条目不再标模型来源


def test_notes_and_profile_are_not_exported():
    from app.itinerary import Itinerary

    text = " ".join(paragraphs(build_story(Itinerary.model_validate(ITINERARY), "2026-12-07")))

    assert "偏好" not in text and "画像" not in text


def test_characters_missing_from_the_font_become_a_question_mark_not_a_box():
    from app.itinerary import Itinerary
    from app.pdf_export import _text

    assert _text("宽窄巷子") == "宽窄巷子"
    assert _text("𠮷野家") == "?野家"  # 生僻字不在子集里
    assert _text("a\nb  <c>") == "a b &lt;c&gt;"
    # 整份行程照样能生成
    it = Itinerary.model_validate({**ITINERARY, "destination": "𠮷野家"})
    assert build_story(it, "2026-12-07")
