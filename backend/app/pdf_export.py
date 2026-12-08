"""把行程草稿排成 PDF:封面、每天一页(从新的一页开始)、每天里按时段分组。

纯函数:不调模型、不联网,只读传进来的行程(每天的路线图由调用方先取好再传进来,排版过程中不发请求)。只导出行程本身,偏好笔记不在 Itinerary 里,
所以不会出现。文字的取舍和前端的 Markdown 导出(frontend/src/exportMarkdown.ts)保持一致:
标「待更新」的条目写「未核对」,没有来源的现实信息写「未确认」,来源和日期带上。

中文字体:随仓库带了 Noto Sans SC 的子集(app/fonts,来源和许可见那里的 README.md),
嵌进 PDF,不依赖用户电脑上有什么字体。子集之外的生僻字换成「?」,不会出现方块字。
"""

import logging
from collections.abc import Mapping
from datetime import date
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Flowable,
    Frame,
    Image,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
)

from .itinerary import DayWeather, Fact, Itinerary, ItineraryDay, ItineraryItem, ItemLink, day_date, item_pairs, leg_state
from .routemap import ATTRIBUTION, RouteMap

logger = logging.getLogger(__name__)

FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONT = "VoyageSans"
FONT_BOLD = "VoyageSans-Bold"

PERIOD_LABEL = {"morning": "上午", "afternoon": "下午", "evening": "晚上"}
SOURCE_LABEL = {"map": "地图数据", "weather": "天气服务", "model": "模型知识"}
FACT_KIND_LABEL = {"opening_hours": "开放时间", "ticket_price": "门票", "closure": "闭馆"}
STALE_LABEL = "未核对"  # GLOSSARY:待更新的路程(和现在的前后条目对不上)导出时显示为「未核对」
USER_EDITED_LABEL = "用户改过"

INK = colors.HexColor("#1f2933")
MUTED = colors.HexColor("#6b7280")
ACCENT = colors.HexColor("#0f6b66")
WARN = colors.HexColor("#b45309")
RULE = colors.HexColor("#d5d9de")

MARGIN = 20 * mm
PAGE_WIDTH = A4[0] - 2 * MARGIN  # 正文宽度,路线图按它缩放


@lru_cache(maxsize=1)
def _register_fonts() -> None:
    pdfmetrics.registerFont(TTFont(FONT, str(FONT_DIR / "VoyageSansSC-Regular.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_BOLD, str(FONT_DIR / "VoyageSansSC-Bold.ttf")))
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=FONT_BOLD, italic=FONT, boldItalic=FONT_BOLD)


@lru_cache(maxsize=1)
def _glyphs() -> frozenset[int]:
    _register_fonts()
    return frozenset(pdfmetrics.getFont(FONT).face.charToGlyph)


def _text(s: str) -> str:
    """用户和模型写的都是自由文本:换行压成空格,子集字体里没有的字换成「?」,再转义成段落标记能用的文字。"""
    glyphs = _glyphs()
    s = " ".join(s.split())
    return escape("".join(c if ord(c) in glyphs else "?" for c in s))


def _styles() -> dict[str, ParagraphStyle]:
    def style(name: str, **kw) -> ParagraphStyle:
        base = dict(fontName=FONT, fontSize=10, leading=16, textColor=INK, wordWrap="CJK")
        base.update(kw)
        return ParagraphStyle(name, **base)

    return {
        "cover_title": style("cover_title", fontName=FONT_BOLD, fontSize=34, leading=46, alignment=TA_CENTER),
        "cover_sub": style("cover_sub", fontSize=13, leading=22, textColor=MUTED, alignment=TA_CENTER),
        "cover_h": style("cover_h", fontName=FONT_BOLD, fontSize=12, leading=20, spaceBefore=6, spaceAfter=4),
        "assumption": style("assumption", fontSize=10.5, leftIndent=12, bulletIndent=0),
        "day": style("day", fontName=FONT_BOLD, fontSize=20, leading=28, textColor=ACCENT, spaceAfter=2),
        "weather": style("weather", fontSize=10, textColor=MUTED, spaceAfter=6),
        "period": style(
            "period", fontName=FONT_BOLD, fontSize=12, leading=18, textColor=ACCENT, spaceBefore=12, spaceAfter=3
        ),
        "place": style("place", fontName=FONT_BOLD, fontSize=11.5, leading=18),
        "desc": style("desc", leftIndent=10),
        "line": style("line", fontSize=9.5, leading=15, leftIndent=10, textColor=MUTED),
        "tags": style("tags", fontSize=8.5, leading=13, leftIndent=10, textColor=MUTED),
        "map_credit": style("map_credit", fontSize=8.5, leading=13, textColor=MUTED, spaceBefore=2, spaceAfter=8),
    }


class Rule(Flowable):
    """一条细横线。"""

    def __init__(self, color=RULE, thickness=0.6, space_after=4):
        super().__init__()
        self.color, self.thickness, self.space_after = color, thickness, space_after

    def wrap(self, availWidth, availHeight):
        self.width = availWidth
        return availWidth, self.thickness + self.space_after

    def draw(self):
        self.canv.setStrokeColor(self.color)
        self.canv.setLineWidth(self.thickness)
        self.canv.line(0, self.space_after, self.width, self.space_after)


def _weather_text(w: DayWeather) -> str:
    parts = [w.summary]
    if w.temp_min is not None and w.temp_max is not None:
        parts.append(f"{w.temp_min:g}~{w.temp_max:g}℃")
    if w.precipitation_probability is not None:
        parts.append(f"降水概率 {w.precipitation_probability}%")
    return " ".join(_text(p) for p in parts) + f"({SOURCE_LABEL['weather']})"


def _fact_text(fact: Fact) -> str:
    label = FACT_KIND_LABEL[fact.kind]
    if fact.unconfirmed or not fact.url:
        return f"{label}:未确认"
    site = _text(fact.site_name or fact.url)
    page = f"页面日期 {fact.page_date}" if fact.page_date else "页面日期未知"
    parts = [
        *(["官方"] if fact.official else []),
        site,
        page,
        *([f"查询于 {fact.checked_on}"] if fact.checked_on else []),
        *(["数字待核对"] if fact.needs_check else []),
    ]
    return f"{label}:{_text(fact.text)}({' · '.join(parts)})"


def _links_markup(links: list[ItemLink]) -> str:
    """「了解更多」:每个链接可以点,地址也印出来(打印出来就没法点了)。标题和地址都是外部内容,先转义。"""
    parts = []
    for link in links:
        name = _text(f"{link.site} · {link.title}" if link.site else link.title)
        address = escape(link.url)
        parts.append(f'<a href={quoteattr(link.url)} color="#0f6b66">{name}</a>({address})')
    return "了解更多:" + " · ".join(parts)


def _travel_line(item: ItineraryItem, next_item: ItineraryItem | None) -> str | None:
    """条目的路程一行:从这个条目到当天下一个条目。对不上现在的前后条目时写「未核对」(GLOSSARY:待更新)。"""
    state = leg_state(item, next_item)
    if state == "none":
        return None
    leg = item.travel
    assert leg is not None
    if state == "broken":
        return f"路程:{STALE_LABEL}(与现在的下一站不一致)"
    parts = [leg.mode, f"{leg.minutes} 分钟" if leg.minutes is not None else None]
    detail = " · ".join(p for p in parts if p)
    return f"路程:到「{leg.to_place}」" + (f" · {detail}" if detail else "") + ("(手填)" if leg.user_edited else "")


# --- 每天的路线图(#25) ---------------------------------------------------------------
# 图由调用方先取好(routemap.draw_itinerary_maps),这里只排版。图按页面宽度缩放;宽度超过 MAX_IMAGE_PX
# 的先缩小再嵌入:静态图实际是 1600 像素宽,铺满 170 毫米只要 1200 像素左右(约 180 dpi,打印也清楚),
# 原图每张近 300 KB,缩小后一份 7 天的 PDF 不会因为路线图变得很大。
MAX_IMAGE_PX = 1200
JPEG_QUALITY = 85


def fit_image(image: bytes) -> tuple[bytes, int, int] | None:
    """返回 (可以嵌进 PDF 的图片, 宽, 高)。不超过 MAX_IMAGE_PX 的原样返回;太宽的缩小后重新编码成 JPEG。
    图片读不出来返回 None:那一天就当没有图,整份 PDF 照常生成。"""
    try:
        with PILImage.open(BytesIO(image)) as opened:
            opened.load()
            width, height = opened.size
            if width <= MAX_IMAGE_PX:
                return image, width, height
            size = (MAX_IMAGE_PX, max(1, round(height * MAX_IMAGE_PX / width)))
            shrunk = opened.convert("RGB").resize(size, PILImage.Resampling.LANCZOS)
    except Exception:  # noqa: BLE001 — Pillow 对坏图片会抛各种异常
        logger.warning("导出 PDF:路线图读不出来,这一天不放图")
        return None
    out = BytesIO()
    shrunk.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue(), shrunk.width, shrunk.height


def _day_map_slot(
    route_map: RouteMap | None, items: int, st: dict[str, ParagraphStyle]
) -> tuple[list[Flowable], list[str | None]]:
    """每天标题和天气之后的路线图:图加一行来源。返回 (要排的内容, 每个条目的编号)。
    没有图、图读不出来、图和条目对不上时,返回空内容和全是 None 的编号:不占位,条目也不编号
    (编号只有图上真有标记时才有意义)。"""
    nothing: tuple[list[Flowable], list[str | None]] = ([], [None] * items)
    if route_map is None or route_map.image is None or len(route_map.labels) != items:
        return nothing
    fitted = fit_image(route_map.image)
    if fitted is None:
        return nothing
    data, px_w, px_h = fitted
    picture = Image(BytesIO(data), width=PAGE_WIDTH, height=PAGE_WIDTH * px_h / px_w)
    return [picture, Paragraph(_text(ATTRIBUTION), st["map_credit"])], list(route_map.labels)


# -------------------------------------------------------------------------------------


def _hex(color) -> str:
    return color.hexval().replace("0x", "#")


def _item_flowables(
    item: ItineraryItem, next_item: ItineraryItem | None, st: dict[str, ParagraphStyle], number: str | None = None
) -> list[Flowable]:
    title = _text(item.place) if item.place else "未填写标题"
    if number:  # 和路线图上的标记同一个编号;定位不到的条目没有编号
        title = f'<font color="{_hex(ACCENT)}">{escape(number)}.</font> {title}'
    out: list[Flowable] = [Paragraph(title, st["place"])]
    if item.description:
        out.append(Paragraph(_text(item.description), st["desc"]))
    travel = _travel_line(item, next_item)
    if travel:
        text = _text(travel)
        if travel.startswith(f"路程:{STALE_LABEL}"):
            text = f'<font color="{_hex(WARN)}">{text}</font>'
        out.append(Paragraph(text, st["line"]))
    for fact in item.facts:
        out.append(Paragraph(_fact_text(fact), st["line"]))
    if item.links:
        out.append(Paragraph(_links_markup(item.links), st["line"]))
    tags = [USER_EDITED_LABEL if item.user_edited else SOURCE_LABEL[item.source]]
    if item.no_map_data and not item.user_edited:
        tags.append("无实时地图数据")
    out.append(Paragraph(" · ".join(tags), st["tags"]))
    out.append(Spacer(1, 7))
    return out


def _cover(it: Itinerary, st: dict[str, ParagraphStyle], exported_on: str) -> list[Flowable]:
    summary = [
        s
        for s in (it.start_date, f"{it.travelers} 人" if it.travelers else None, it.budget_level, f"共 {len(it.days)} 天" if it.days else None)
        if s
    ]
    out: list[Flowable] = [
        Spacer(1, 62 * mm),
        Paragraph(f"{_text(it.destination)}行程", st["cover_title"]),
        Spacer(1, 6 * mm),
    ]
    if summary:
        out.append(Paragraph(" · ".join(_text(s) for s in summary), st["cover_sub"]))
    out.append(Spacer(1, 10 * mm))
    if it.assumptions:
        out.append(Rule())
        out.append(Paragraph("待确认的假设", st["cover_h"]))
        out.extend(Paragraph(_text(a), st["assumption"], bulletText="•") for a in it.assumptions)
    out.append(Spacer(1, 12 * mm))
    out.append(Paragraph(f"导出于 {exported_on}", st["cover_sub"]))
    return out


def _day_flowables(
    it: Itinerary, day: ItineraryDay, st: dict[str, ParagraphStyle], route_map: RouteMap | None = None
) -> list[Flowable]:
    when = day_date(it, day)
    head: list[Flowable] = [
        Paragraph(f"第 {day.day} 天" + (f" · {_text(when)}" if when else ""), st["day"]),
        Rule(ACCENT, 1.2, 6),
    ]
    if day.weather:
        head.append(Paragraph(f"天气:{_weather_text(day.weather)}", st["weather"]))
    picture, numbers = _day_map_slot(route_map, len(day.items), st)
    # 有图时标题、天气、图和来源放在一起:不让标题孤零零留在页底、图跑到下一页。没有图时版式和以前一样
    out: list[Flowable] = [KeepTogether([*head, *picture])] if picture else head
    current: str | None = None
    # 条目已经严格按上午、下午、晚上排好(见 ItineraryDay),按时段分组
    for (item, next_item), number in zip(item_pairs(day), numbers):
        flows = _item_flowables(item, next_item, st, number)
        if item.period != current:
            current = item.period
            # 时段标题和它下面的第一个条目放在一起,不让标题孤零零留在页底
            out.append(KeepTogether([Paragraph(_text(PERIOD_LABEL[item.period]), st["period"]), *flows]))
        else:
            out.append(KeepTogether(flows))
    if not day.items:
        out.append(Paragraph("这一天还没有安排。", st["weather"]))
    return out


def build_story(it: Itinerary, exported_on: str, route_maps: Mapping[int, RouteMap] | None = None) -> list[Flowable]:
    """整份 PDF 的内容(封面 + 每天一页)。单独拿出来,测试可以直接检查每段文字。
    route_maps:{第几天(从 0 起): 那天的路线图};没有的那天没有图,条目也不编号。"""
    _register_fonts()
    st = _styles()
    story: list[Flowable] = _cover(it, st, exported_on)
    for index, day in enumerate(it.days):
        story.extend([NextPageTemplate("day"), PageBreak(), *_day_flowables(it, day, st, (route_maps or {}).get(index))])
    return story


def itinerary_to_pdf(
    it: Itinerary, today: date | None = None, route_maps: Mapping[int, RouteMap] | None = None
) -> bytes:
    _register_fonts()
    buf = BytesIO()
    margin = MARGIN
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        title=f"{it.destination}行程",
        author="Voyage 行程助理",
    )
    frame = Frame(margin, margin, PAGE_WIDTH, A4[1] - 2 * margin, id="body", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont(FONT, 8.5)
        canvas.setFillColor(MUTED)
        canvas.drawCentredString(A4[0] / 2, 10 * mm, f"{_doc.page - 1}")  # 封面算第 0 页,正文从 1 开始
        canvas.restoreState()

    doc.addPageTemplates(
        [PageTemplate(id="cover", frames=[frame]), PageTemplate(id="day", frames=[frame], onPage=footer)]
    )

    doc.build(build_story(it, (today or date.today()).isoformat(), route_maps))
    return buf.getvalue()
