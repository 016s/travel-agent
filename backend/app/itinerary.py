"""结构化行程的数据模型,以及让模型生成/修改行程的 update_itinerary 工具。"""

import re
from datetime import date, timedelta
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator

from .llm import ToolSpec
from .placelinks import is_app_short_link, is_product_title, is_search_link, search_link
from .websearch import SearchResult, find_source, is_official, mentions_place, numbers_not_in

Period = Literal["morning", "afternoon", "evening"]
# map = 地图数据,weather = 天气服务,model = 模型知识
Source = Literal["map", "weather", "model"]


FactKind = Literal["opening_hours", "ticket_price", "closure"]

# 每天的条目严格按这个顺序排:上午 → 下午 → 晚上(同一时段内保持原先后)。「下一个条目」才有确切含义
PERIOD_ORDER: dict[str, int] = {"morning": 0, "afternoon": 1, "evening": 2}


class Fact(BaseModel):
    """条目上的一条现实信息(开放时间、门票、闭馆),要么有来源,要么是「未确认」(GLOSSARY)。

    来源由服务端把关,不信任模型写的:链接必须是本轮 web_search 搜到过的,站点名、页面日期、
    查询日期都由服务端按搜索结果和当天日期填写(见 with_verified_facts)。没有可靠来源就是未确认。"""

    kind: FactKind = Field(description="opening_hours=开放时间,ticket_price=门票,closure=闭馆或临时调整")
    text: str = Field(description="这条信息的内容,如「每日 8:00-22:00」。没有来源时写「未确认」,不要凭印象填")
    url: str | None = Field(default=None, description="来源链接,必须是你本轮 web_search 搜到过的")
    # 以下由服务端填写,模型写了也会被丢弃
    site_name: str | None = None
    page_date: str | None = None  # 来源页面的发布日期
    checked_on: str | None = None  # 我们查询的日期
    official: bool | None = None  # 来源是否官方(景区官网、政府网站等)
    needs_check: bool | None = None  # 来源的摘要和读过的原文里找不到这句话里的数字:请用户点开来源核对
    unconfirmed: bool | None = None  # 没有可靠来源

    @model_serializer(mode="wrap")
    def _omit_empty(self, handler):
        data = handler(self)
        return {k: v for k, v in data.items() if v is not None}


MAX_LINKS_PER_ITEM = 3


class ItemLink(BaseModel):
    """条目下面的「了解更多」链接:点开是介绍这个地方的网页(大众点评、美团、携程、景区官网……),不是图片。

    服务端只认本轮真的搜到过的链接(见 with_verified_links):模型写的标题、站点名都不算数,
    标题和站点由搜索结果、网址填写。site 由服务端填,不给模型看。"""

    title: str
    url: str
    site: str | None = None

    @model_serializer(mode="wrap")
    def _omit_empty(self, handler):
        data = handler(self)
        return {k: v for k, v in data.items() if v is not None}


def is_web_url(url: object) -> bool:
    """只认 http(s):内容来自网页搜索,javascript: 之类的地址不能变成可点的链接。"""
    return isinstance(url, str) and bool(re.match(r"https?://[^\s]+$", url.strip(), re.IGNORECASE)) and len(url) <= 500


class TravelLeg(BaseModel):
    """从某个条目到当天下一个条目的路程,挂在起点条目上,明确写出从哪到哪。

    只有 from_place 是这个条目自己的地点、to_place 是当天下一个条目的地点时,这段路程才有效(leg_state);
    条目被拖走、改了地点、或者中间插进了新条目,就对不上了,面板标「待更新」。
    user_edited 是用户亲手填的:服务端锁住,模型改不了(见 with_user_marks),不让模型填写。"""

    from_place: str = Field(description="起点:就是这个条目自己的地点名")
    to_place: str = Field(description="终点:当天下一个条目的地点名。和下一个条目的地点对不上,这段路程就作废")
    mode: str | None = Field(default=None, description="交通方式,如「地铁」「步行」「打车」")
    minutes: int | None = Field(default=None, ge=0, le=4320, description="大约多少分钟")
    user_edited: bool | None = None

    @field_validator("mode")
    @classmethod
    def _blank_mode_is_none(cls, v: str | None) -> str | None:
        v = v.strip() if v else None
        return v or None

    @model_serializer(mode="wrap")
    def _omit_empty(self, handler):
        data = handler(self)
        return {k: v for k, v in data.items() if v is not None}


class ItineraryItem(BaseModel):
    period: Period
    # 旧数据遗留的自定义时段名(如"夜宵"),现在只用来显示,不影响排序,也不能再新建;
    # period 仍是三个之一。没有设置时整个字段不输出
    period_label: str | None = Field(
        default=None,
        description="旧数据遗留的时段显示名。已有条目原样保留,新增条目不要填。",
    )
    place: str
    description: str = Field(
        default="",
        description=(
            "这个地方值得去的理由、看点、玩法和时间安排。不要写开放时间、门票价格、预约购票方式、闭馆日:"
            "它们只写在 facts 里"
        ),
    )
    travel: TravelLeg | None = Field(
        default=None,
        description=(
            "从这个条目到当天下一个条目的路程:from_place 写这个条目自己的地点,to_place 写下一个条目的地点,"
            "mode 是交通方式,minutes 是大约多少分钟。当天最后一个条目没有下一个条目,不要写。"
            "source=map 的条目,minutes 只能填 get_route 查到的值,没查到就不写这个字段"
        ),
    )
    links: list[ItemLink] = Field(
        default_factory=list,
        description=(
            "「了解更多」链接(最多 3 个):点开是介绍这个地方的网页,只写你本轮用 search_meituan 或 web_search "
            "查到过的链接,title 写商家或页面名。不要编链接,没查到就不写;服务端会去掉没有来源的"
        ),
    )
    source: Source
    # 没有实时地图数据的条目(如台湾、没配地图 Key):内容来自模型知识,面板上会标注"无实时地图数据"
    no_map_data: bool = False
    # 用户在面板里编辑留下的标记,由服务端维护,不让模型填写(见 with_user_marks):条目是用户手动写或改过的
    user_edited: bool | None = None
    # 开放时间、门票、闭馆等会变的现实信息。没有就不输出这个字段
    facts: list[Fact] = Field(
        default_factory=list,
        description=(
            "这个地点会变化的现实信息的唯一位置:开放时间(opening_hours)、门票和预约(ticket_price)、闭馆(closure),"
            "界面显示在条目下面,每条附来源链接。博物馆、展馆、收费景点、需要预约或有闭馆日的地方必须写;"
            "这些信息不要写进 description。每条必须有 web_search 搜到的来源链接(原样复制);"
            "没有可靠来源就把这条 fact 的 text 写「未确认」,不要凭印象填。没查过的信息不要写在这里"
        ),
    )

    @field_validator("period_label")
    @classmethod
    def _blank_label_is_none(cls, v: str | None) -> str | None:
        v = v.strip() if v else None
        return v or None

    @field_validator("links", mode="before")
    @classmethod
    def _keep_usable_links(cls, v):
        """模型写的链接格式不对(缺地址、地址不是网页、不是对象)时悄悄去掉,不让整次提交失败;最多 3 个。"""
        if not isinstance(v, list):
            return []
        usable = []
        for entry in v:
            if isinstance(entry, ItemLink):
                entry = entry.model_dump()
            if isinstance(entry, dict) and isinstance(entry.get("title"), str) and is_web_url(entry.get("url")):
                usable.append(entry)
        return usable[:MAX_LINKS_PER_ITEM]

    @field_validator("travel")
    @classmethod
    def _empty_leg_is_no_leg(cls, v: "TravelLeg | None") -> "TravelLeg | None":
        """既没有交通方式也没有耗时的路程什么信息都没有,当作没有。"""
        return v if v is not None and (v.mode is not None or v.minutes is not None) else None

    @model_serializer(mode="wrap")
    def _omit_unset_marks(self, handler):
        """没设置的面板标记不输出,这样没有用户改动的行程和以前的序列化结果完全一样。"""
        data = handler(self)
        for key in ("period_label", "user_edited", "travel"):
            if data.get(key) is None:
                data.pop(key, None)
        for key in ("facts", "links"):
            if not data.get(key):
                data.pop(key, None)
        return data


class DayWeather(BaseModel):
    summary: str
    temp_min: float | None = None
    temp_max: float | None = None
    precipitation_probability: int | None = Field(default=None, ge=0, le=100)
    source: Literal["weather"] = "weather"  # 天气只来自天气服务


class ItineraryDay(BaseModel):
    day: int = Field(ge=1)
    date: str | None = None
    # 由服务端按日期从 get_weather 的结果填入;模型提交的值会被丢弃,查不到时为空
    weather: DayWeather | None = None
    items: list[ItineraryItem] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_old_travel(cls, data):
        """旧数据里交通方式和耗时写在【到达】条目上(从前一个条目过来);现在挂在【起点】条目上,并写明从哪到哪。
        只在条目里还有旧字段(transport、travel_minutes)时迁移;已经有新的 travel 就不覆盖。"""
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list) or not any(
            isinstance(i, dict) and ("transport" in i or "travel_minutes" in i) for i in items
        ):
            return data
        moved = [dict(i) if isinstance(i, dict) else i for i in items]
        for n in range(1, len(moved)):
            here, before = moved[n], moved[n - 1]
            if not (isinstance(here, dict) and isinstance(before, dict)):
                continue
            mode, minutes = here.get("transport"), here.get("travel_minutes")
            if (mode or minutes is not None) and not before.get("travel"):
                before["travel"] = {
                    "from_place": before.get("place", ""),
                    "to_place": here.get("place", ""),
                    "mode": mode,
                    "minutes": minutes,
                }
        for i in moved:
            if isinstance(i, dict):
                i.pop("transport", None)
                i.pop("travel_minutes", None)
        return {**data, "items": moved}

    @model_validator(mode="after")
    def _sort_by_period(self):
        """严格按上午、下午、晚上排;同一时段保持原先后。旧的自定义时段名只是显示,不影响排序。"""
        self.items = sorted(self.items, key=lambda i: PERIOD_ORDER[i.period])
        return self


def _desktop_links(links: list[ItemLink], city: str) -> list[ItemLink]:
    """旧数据和模型写的 dpurl.cn 短链接(电脑上只会唤起美团 App)换成搜索链接,商品类的去掉,重复的合并。
    别的链接原样不动。转换只依赖标题和城市,所以转换一次就够,再读一遍不变。"""
    out: list[ItemLink] = []
    for link in links:
        if is_app_short_link(link.url):
            url = None if is_product_title(link.title) else search_link(link.title, city)
            if url is None:
                continue
            link = ItemLink(title=link.title, url=url, site=site_label(url))
        if all(link.url != other.url for other in out):
            out.append(link)
    return out


class Itinerary(BaseModel):
    destination: str
    start_date: str | None = None
    travelers: int | None = Field(default=None, ge=1)
    budget_level: str | None = None
    # 用户没说、由模型按默认值补上的信息(天数、人数、预算、日期等),每条一句话
    assumptions: list[str] = Field(default_factory=list)
    days: list[ItineraryDay] = Field(default_factory=list)

    @model_validator(mode="after")
    def _links_open_on_desktop(self):
        for day in self.days:
            for item in day.items:
                if any(is_app_short_link(link.url) for link in item.links):
                    item.links = _desktop_links(item.links, self.destination)
        return self


def day_date(itinerary: "Itinerary", day: ItineraryDay) -> str | None:
    """这一天的日期:优先用 day.date,否则由 start_date 和第几天推出。"""
    if day.date:
        return day.date
    if itinerary.start_date:
        try:
            return (date.fromisoformat(itinerary.start_date) + timedelta(days=day.day - 1)).isoformat()
        except ValueError:
            return None
    return None


def weather_by_date(itinerary: "Itinerary") -> dict[str, DayWeather]:
    result: dict[str, DayWeather] = {}
    for day in itinerary.days:
        key = day_date(itinerary, day)
        if key and day.weather:
            result[key] = day.weather
    return result


def with_weather(itinerary: "Itinerary", weather: dict[str, DayWeather]) -> "Itinerary":
    """用 weather(日期 -> 预报)重写每一天的天气:有预报就填入,没有就清空,不信任模型写的值。"""
    days = []
    for day in itinerary.days:
        key = day_date(itinerary, day)
        days.append(day.model_copy(update={"weather": weather.get(key) if key else None}))
    return itinerary.model_copy(update={"days": days})


def without_map_claims(itinerary: "Itinerary") -> "Itinerary":
    """没有地图工具时:所有条目都只能来自模型知识,并标注无实时地图数据。"""
    days = [
        day.model_copy(
            update={
                "items": [
                    item.model_copy(update={"source": "model", "no_map_data": True}) for item in day.items
                ]
            }
        )
        for day in itinerary.days
    ]
    return itinerary.model_copy(update={"days": days})


def leg_state(item: ItineraryItem, next_item: ItineraryItem | None) -> Literal["none", "ok", "broken"]:
    """这个条目的路程现在是什么状态。none = 没有路程;ok = 起点是自己、终点是当天下一个条目;
    broken = 有路程但对不上了(条目被拖走、改了地点、中间插进了新条目,或者已经是当天最后一站)。"""
    leg = item.travel
    if leg is None:
        return "none"
    if next_item is None:
        return "broken"
    fits = leg.from_place.strip() == item.place.strip() and leg.to_place.strip() == next_item.place.strip()
    return "ok" if fits else "broken"


def item_pairs(day: ItineraryDay) -> list[tuple[ItineraryItem, ItineraryItem | None]]:
    """一天里每个条目和它的下一个条目(最后一个条目的下一个是 None)。"""
    return list(zip(day.items, [*day.items[1:], None]))


def _map_days(itinerary: "Itinerary", change) -> "Itinerary":
    """对每个(条目, 下一个条目)调用 change,得到新的条目;返回新行程。"""
    days = [
        day.model_copy(update={"items": [change(item, nxt) for item, nxt in item_pairs(day)]})
        for day in itinerary.days
    ]
    return itinerary.model_copy(update={"days": days})


def with_verified_travel(
    itinerary: "Itinerary", route_minutes: set[int], current: "Itinerary | None"
) -> "Itinerary":
    """source=map 的条目,路程的耗时必须来自地图查询,否则整段路程去掉。

    可信的耗时有两种:本轮 get_route 返回的(route_minutes),以及面板上已有行程里同一段(起点、终点、
    耗时都一样)的(编辑时不必重新查询)。source=model 的条目本来就标明了是模型知识,估算值保留。
    只核对模型自己写的路程(提交流程里,用户手填的路程在这之后才由服务端按面板写回,见 with_user_marks)。
    """
    carried = {
        (i.travel.from_place, i.travel.to_place, i.travel.minutes)
        for day in (current.days if current else [])
        for i in day.items
        if i.travel is not None and i.travel.minutes is not None
    }

    def verify(item: ItineraryItem, _next: ItineraryItem | None) -> ItineraryItem:
        leg = item.travel
        unverified = (
            leg is not None
            and item.source == "map"
            and leg.minutes is not None
            and leg.minutes not in route_minutes
            and (leg.from_place, leg.to_place, leg.minutes) not in carried
        )
        return item.model_copy(update={"travel": None}) if unverified else item

    return _map_days(itinerary, verify)


def without_claimed_locks(itinerary: "Itinerary") -> "Itinerary":
    """模型写的路程里,user_edited 一律丢弃:只有用户自己能把路程标成手填的(锁),模型不能自封。"""

    def strip(item: ItineraryItem, _next: ItineraryItem | None) -> ItineraryItem:
        leg = item.travel
        return item.model_copy(update={"travel": leg.model_copy(update={"user_edited": None})}) if leg else item

    return _map_days(itinerary, strip)


def with_checked_legs(itinerary: "Itinerary") -> "Itinerary":
    """模型写的路程必须和它提交的前后条目对得上,对不上就去掉(它说的已经不是这两个地方之间的路了)。
    只处理模型自己写的路程;用户手填的路程对不上时不去掉,那是用户的数据(见 with_user_marks、sync.travel_conflicts)。"""

    def check(item: ItineraryItem, nxt: ItineraryItem | None) -> ItineraryItem:
        if item.travel is not None and leg_state(item, nxt) != "ok":
            return item.model_copy(update={"travel": None})
        return item

    return _map_days(itinerary, check)


def _pair_with_current(itinerary: "Itinerary", current: "Itinerary | None") -> list[list[ItineraryItem | None]]:
    """每个条目对应面板上的哪个旧条目:按"同一个地点"认,同一地点出现多次时按先后顺序一一对应。"""
    pool: dict[str, list[ItineraryItem]] = {}
    for day in current.days if current else []:
        for item in day.items:
            pool.setdefault(item.place, []).append(item)
    paired = []
    for day in itinerary.days:
        row = []
        for item in day.items:
            matches = pool.get(item.place)
            row.append(matches.pop(0) if matches else None)
        paired.append(row)
    return paired


def with_travel_kept(itinerary: "Itinerary", current: "Itinerary | None") -> "Itinerary":
    """模型漏写了路程,而面板上同一个条目有一段没锁、现在仍然对得上的,就沿用(像 _keep_basic_facts 一样,
    长对话里模型容易忘了抄)。对不上的不沿用。用户手填的由 with_user_marks 处理。"""
    olds = _pair_with_current(itinerary, current)
    days = []
    for day, row in zip(itinerary.days, olds):
        items = []
        for (item, nxt), old in zip(item_pairs(day), row):
            leg = old.travel if old else None
            if (
                item.travel is None
                and leg is not None
                and not leg.user_edited
                and nxt is not None
                and leg.from_place.strip() == item.place.strip()
                and leg.to_place.strip() == nxt.place.strip()
            ):
                item = item.model_copy(update={"travel": leg})
            items.append(item)
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


def same_item_layout(a: "Itinerary", b: "Itinerary") -> bool:
    """两份行程的目的地、每天有哪些条目、什么顺序是否完全一样(不看路程等其他内容)。"""

    def layout(it: "Itinerary"):
        return it.destination, [(d.day, [i.place for i in d.items]) for d in it.days]

    return layout(a) == layout(b)


def with_user_text_kept(itinerary: "Itinerary", current: "Itinerary") -> "Itinerary":
    """刷新路程时只许更新路程:用户改过的条目,地点和描述用面板上的原文写回;所有条目的现实信息
    (开放时间、门票、闭馆及其来源)也用面板上的写回,模型漏抄或改动都不算数。
    两份行程的条目布局必须一样,见 same_item_layout。"""
    days = []
    for day, old_day in zip(itinerary.days, current.days):
        items = []
        for item, old in zip(day.items, old_day.items):
            update: dict = {"facts": old.facts, "links": old.links}
            if old.user_edited:
                update.update(place=old.place, description=old.description)
            items.append(item.model_copy(update=update))
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


UNCONFIRMED_TEXT = "未确认"


def with_verified_facts(
    itinerary: "Itinerary",
    sources: dict[str, SearchResult],
    today: str,
    current: "Itinerary | None",
    pages: dict[str, str] | None = None,
) -> "Itinerary":
    """条目上的现实信息只认来源。同一个条目、同一种信息(开放时间、门票、闭馆)按这个顺序取:
    1. 本轮 web_search 搜到过的链接:站点名、页面日期、是否官方由搜索结果填,查询日期用 today;
    2. 面板行程里同一个地点原来就核实过的:原样保留(原来的写法、来源、查询日期都不动)。
       模型整份重提行程时常常漏抄、或者把它换个说法,这都不算数,以原来核实过的为准;
    3. 都没有:改成「未确认」,清掉链接和日期,内容也换成「未确认」,不保留模型编的数字
       (否则下一轮它又会把这些数字当事实看到)。
    用户换了地点的条目在面板行程里没有这个地点,原来的来源不会被带过去。
    同一个地点出现多次时,按先后顺序一一对应。"""
    by_place: dict[str, list[list[Fact]]] = {}
    for day in current.days if current else []:
        for item in day.items:
            sourced = [f for f in item.facts if f.url and not f.unconfirmed]
            if sourced:
                by_place.setdefault(item.place, []).append(sourced)
    days = []
    for day in itinerary.days:
        items = []
        for item in day.items:
            kept = by_place[item.place].pop(0) if by_place.get(item.place) else []
            fresh: list[Fact] = []
            for fact in item.facts:
                # 链接写得和搜索结果差一个 #1、末尾斜杠、http/https 都算同一个页面(find_source);
                # 仍然只认本轮真的搜到过的页面
                hit = find_source(sources, fact.url) if fact.url else None
                found = hit[1] if hit else None
                if found is not None:
                    evidence = (found.title, found.summary, found.snippet, (pages or {}).get(found.url, ""))
                    # 读过原文、而且原文和摘要里都没有这个地点:页面讲的是别的地方,不能当来源,留给「未确认」。
                    # 没读过原文(读不到、超出上限)就无法判断,不拦:摘要很短,常常没写地名
                    if found.url in (pages or {}) and not mentions_place(item.place, *evidence):
                        continue
                    fresh.append(
                        Fact(
                            kind=fact.kind,
                            text=fact.text,
                            url=found.url,
                            site_name=found.site_name or urlparse(found.url).netloc,
                            page_date=found.date,
                            checked_on=today,
                            official=True if is_official(found.url) else None,
                            needs_check=True if numbers_not_in(fact.text, *evidence) else None,
                        )
                    )
            covered = {f.kind for f in fresh} | {f.kind for f in kept}
            unconfirmed: list[Fact] = []
            for fact in item.facts:
                if fact.kind not in covered and fact.kind not in {u.kind for u in unconfirmed}:
                    unconfirmed.append(Fact(kind=fact.kind, text=UNCONFIRMED_TEXT, unconfirmed=True))
            fresh_kinds = {f.kind for f in fresh}
            facts = [f for f in kept if f.kind not in fresh_kinds] + fresh + unconfirmed
            items.append(item.model_copy(update={"facts": facts}))
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


def lost_sources(
    before: "Itinerary", after: "Itinerary", sources: dict[str, SearchResult], pages: dict[str, str] | None = None
) -> list[tuple[str, FactKind, str]]:
    """模型写了具体内容、但 with_verified_facts 因为没有有效来源改成「未确认」的现实信息:
    [(地点, 种类, 原因)]。用来告诉模型哪些没有被采纳、为什么,也记进日志方便排查。
    原因有三种:没写 url;url 不是本轮 web_search 搜到过的页面;页面是搜到过的,但没有提到这个地点。"""
    lost: list[tuple[str, FactKind, str]] = []
    for day_before, day_after in zip(before.days, after.days):
        for item_before, item_after in zip(day_before.items, day_after.items):
            unconfirmed = {f.kind for f in item_after.facts if f.unconfirmed}
            seen: set[FactKind] = set()
            for fact in item_before.facts:
                if fact.kind in unconfirmed and fact.kind not in seen and fact.text.strip() != UNCONFIRMED_TEXT:
                    seen.add(fact.kind)
                    hit = find_source(sources, fact.url) if fact.url else None
                    if not fact.url:
                        why = "没有写 url"
                    elif hit is None:
                        why = "url 不是本轮 web_search 返回过的页面"
                    else:
                        why = "这个页面讲的不是这个地点(原文里没有它的名字),请换一个直接介绍它的页面,没有就写「未确认」"
                    lost.append((item_before.place, fact.kind, why))
    return lost


_SITE_BY_HOST = (
    (("dpurl.cn", "dianping.com"), "大众点评"),
    (("meituan.com", "meituan.net"), "美团"),
    (("ctrip.com", "trip.com"), "携程"),
    (("fliggy.com", "alitrip.com"), "飞猪"),
    (("mafengwo.cn",), "马蜂窝"),
)


def site_label(url: str, hint: str | None = None) -> str:
    """链接来自哪个站点:常见平台按网址认(模型和页面标题都可能写错),其他用搜索结果给的站点名,再不行用域名。"""
    if is_search_link(url):
        return "大众点评搜索"  # 这是一个搜索,不是大众点评网页本身,别让人以为点开就是商家页
    host = (urlparse(url).hostname or "").lower()
    for domains, name in _SITE_BY_HOST:
        if any(host == d or host.endswith("." + d) for d in domains):
            return name
    hint = (hint or "").strip()
    # 搜索结果给的站点名有时只是个缩写(如「Sc」),不知所云:至少 4 个字符或者含中文才用,否则用域名
    if hint and (len(hint) >= 4 or re.search(r"[一-鿿]", hint)):
        return hint
    return host


def with_verified_links(
    itinerary: "Itinerary",
    known: dict[str, tuple[str, str | None]],
    current: "Itinerary | None",
) -> tuple["Itinerary", int]:
    """条目上的「了解更多」链接只认来源。同一个条目按这个顺序取,最多 3 个:
    1. 模型写的、本轮真的搜到过的(known:网址 -> (标题, 站点名),来自 search_meituan 和 web_search 的结果):
       标题用搜索结果里的,站点名按网址填,模型写的标题和站点名不算数;
    2. 面板行程里同一个地点原来就有的:原样保留(模型整份重提行程时常常漏抄,不能因此丢掉)。
    模型写的、本轮没搜到过的链接一律丢掉,返回丢了几个,让提交结果能告诉模型。
    用户换了地点的条目在面板行程里没有这个地点,原来的链接不会被带过去;同一个地点出现多次时按先后顺序一一对应。"""
    by_place: dict[str, list[list[ItemLink]]] = {}
    for day in current.days if current else []:
        for item in day.items:
            if item.links:
                by_place.setdefault(item.place, []).append(item.links)
    dropped = 0
    days = []
    for day in itinerary.days:
        items = []
        for item in day.items:
            kept = by_place[item.place].pop(0) if by_place.get(item.place) else []
            fresh: list[ItemLink] = []
            for link in item.links:
                hit = find_source(known, link.url)
                if hit is None:
                    dropped += 1
                    continue
                real_url, (title, hint) = hit  # 用搜索结果里的链接,不用模型转抄的(可能少了符号)
                fresh.append(ItemLink(title=title.strip()[:60] or link.title, url=real_url, site=site_label(real_url, hint)))
            merged: list[ItemLink] = []
            for link in [*fresh, *kept]:
                if all(link.url != other.url for other in merged):
                    merged.append(link)
            items.append(item.model_copy(update={"links": merged[:MAX_LINKS_PER_ITEM]}))
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days}), dropped


def with_user_marks(itinerary: "Itinerary", current: "Itinerary | None") -> "Itinerary":
    """面板编辑留下的标记以服务端为准:模型提交的行程里,条目的 user_edited、路程的 user_edited 一律丢弃,
    再按"同一个地点"从当前行程里带回来;period_label 模型没写就沿用当前的,写了就用模型的。

    用户手填的路程(锁住的):
    - 在面板上仍然对得上:模型改不了,原样写回;
    - 在面板上已经对不上(用户把条目拖走了等):模型可以换成新的,但这是严重问题,提示词要求它先问用户;
      模型没写、或者它写的没有通过核对(估算没有查询依据、和它自己提交的前后条目对不上),
      就保留用户那一段(标出来)。绝不能因为模型的一次提交,让用户的数据凭空消失。
    判断"在面板上对不上"只看提交之前的面板,不看模型这次提交的布局,免得模型先挪条目、再借口对不上去改。
    调用前,模型自己写的路程必须已经核对过(without_claimed_locks、with_verified_travel、with_checked_legs)。

    current 为 None(新行程,或目的地变了)时没有可带的,标记全部清空。
    """
    olds = _pair_with_current(itinerary, current)
    old_state: dict[int, str] = {}
    for day in current.days if current else []:
        for item, nxt in item_pairs(day):
            old_state[id(item)] = leg_state(item, nxt)

    days = []
    for day, row in zip(itinerary.days, olds):
        items = []
        for item, old in zip(day.items, row):
            update: dict = {"user_edited": old.user_edited if old else None}
            if old and item.period_label is None:
                update["period_label"] = old.period_label
            leg = item.travel.model_copy(update={"user_edited": None}) if item.travel else None
            if old and old.travel and old.travel.user_edited and (old_state[id(old)] == "ok" or leg is None):
                leg = old.travel
            update["travel"] = leg
            items.append(item.model_copy(update=update))
        days.append(day.model_copy(update={"items": items}))
    return itinerary.model_copy(update={"days": days})


def _tool_parameters() -> dict:
    """update_itinerary 的参数 schema。weather、user_edited(条目的和路程的)由服务端维护,不让模型看到这些字段。"""
    schema = Itinerary.model_json_schema()
    schema["$defs"]["ItineraryDay"]["properties"].pop("weather", None)
    schema["$defs"].pop("DayWeather", None)
    schema["$defs"]["ItineraryItem"]["properties"].pop("user_edited", None)
    schema["$defs"]["TravelLeg"]["properties"].pop("user_edited", None)
    schema["$defs"]["ItemLink"]["properties"].pop("site", None)
    # 现实信息的来源由服务端按搜索结果填(见 with_verified_facts),模型只写类型、内容和链接
    for field in ("site_name", "page_date", "checked_on", "official", "unconfirmed", "needs_check"):
        schema["$defs"]["Fact"]["properties"].pop(field, None)
    return schema


UPDATE_ITINERARY_TOOL = ToolSpec(
    name="update_itinerary",
    description=(
        "创建或修改用户的行程。每次调用都传入完整的最新行程(会整体替换面板上的旧行程)。"
        "每个条目必须标明数据来源 source:map=地图数据,weather=天气服务,model=你自己的知识。"
        "period 取 morning/afternoon/evening;每天的条目按上午、下午、晚上的顺序写。"
        "条目的 links 写「了解更多」链接,只能用你本轮查到过的。"
        "每个条目的 travel 写「从这个条目到当天下一个条目」的路程(from_place、to_place 都要写清楚),"
        "当天最后一个条目不写。每天的天气由系统自动填入,不需要你写。"
    ),
    parameters=_tool_parameters(),
)
