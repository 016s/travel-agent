"""行程同步(ADR-0005):把用户在面板里的改动告诉 agent。

- describe_changes:对比库里已存的行程(助手上次知道的)和面板上现在的行程,写出改了什么。
  纯函数,只看条目,不检验内容真假,不查天气、不调地图服务。
- 同步只告知:这里的文字都是给模型看的提示,模型怎么理解、要不要追问由它决定。
"""

from collections import Counter
from dataclasses import dataclass

from .itinerary import Itinerary, ItineraryItem, TravelLeg, item_pairs, leg_state
from .llm.types import ToolSpec

_PERIOD_NAME = {"morning": "上午", "afternoon": "下午", "evening": "晚上"}

# 用户改过的条目:agent 不擅自动。写进系统提示(只在行程里确实有用户改过的条目时)
USER_EDIT_RULE = (
    "标了 user_edited 的条目是用户亲手写或改的:不要擅自改动它们。"
    "如果你怀疑其中的现实信息有误(开放时间、路程等),先在对话里问用户;"
    "用户同意修改之后才改,改的同时用工具核对现实信息。"
)

SYNC_INSTRUCTION = (
    "[系统通知,不是用户说的话] 用户刚刚在行程面板里修改了行程,并点了「同步」,让你知道这些改动。"
    "上面系统提示里的「当前行程」已经是改动之后的最新内容,以它为准。改动如下:\n{changes}\n"
    "请用一两句话说明你对这些改动的理解。不要自己修改行程,不要调用 update_itinerary。"
    "改动里如果有你觉得有疑点的地方(时间对不上、路程太远等),直接问用户,不要自己改。"
)

# 用户换了地点、挪了位置、中间插了新条目,路程(从这个条目到下一个条目)就可能不准了。
# 点同步时模型可以请求刷新:系统让它重新查询受影响的路段并提交行程(见 agent.prepare_refresh)
REFRESH_ROUTES_TOOL = ToolSpec(
    name="refresh_routes",
    description=(
        "用户的改动让某些路段的路程不再准确时调用(换了地点、挪了位置、新增了条目)。"
        "调用后系统会让你用 get_route 重新查询受影响的路段,并提交更新后的行程。"
        "改动没有影响路程时不要调用。"
    ),
    parameters={"type": "object", "properties": {}},
)

# 只在 refresh_routes 工具真的提供时才写进提示
ROUTE_REFRESH_HINT = (
    "如果这些改动让某些路段的路程不再准确(换了地点、挪了位置、新增了条目),"
    "调用 refresh_routes,系统会让你重新查询路程并更新行程;路程没受影响时不要调用。"
    "调用前可以先用一句话说明你的理解。"
)

REFRESH_INSTRUCTION = (
    "[系统通知,不是用户说的话] 你判断用户的改动让一些路段的路程不准了,现在重新查询。"
    "需要更新的路段(起点 → 终点,路程写在起点条目的 travel 上):\n{targets}\n"
    "做法:对每一段用 get_route 查询起点到终点的路程(city 填目的地,出行方式默认 transit;"
    "原来是步行或驾车的沿用原方式),全部查完后调用 update_itinerary 提交完整的行程:"
    "只更新这些起点条目的 travel(from_place、to_place 写清楚,mode、minutes 只能填 get_route 查到的值);"
    "其他条目原样保留,用户改过的条目的地点和描述一个字都不要动,用户手填的路程你改不了。"
    "某一段查询失败,就不写那一段的 travel,并在回复里说明。"
    "最后用一两句话告诉用户更新了哪些路段。"
)

# 带着改动发消息时,模型本来就有查询工具:提醒它提交行程时顺手更新不准的路段(只在有这样的条目、且配了地图时写)
AUTO_REFRESH_HINT = (
    "面板上这些路段的路程已经对不上了(用户改了地点、位置,或新增了条目;起点 → 终点):\n"
    "{targets}\n"
    "你这次要提交行程时,用 get_route 重新查询它们再提交,只更新这些起点条目的 travel,"
    "用户改过的条目的地点和描述不要动;这次不提交行程就不用查。"
)

# 带着未同步改动直接发消息(自动同步):改动随消息交给 agent,在它这次的回复里一并处理
CHANGES_SECTION = (
    "用户在发这条消息之前,刚在行程面板里改了行程。上面的「当前行程」已经是改动之后的最新内容,以它为准。"
    "改动如下:\n{changes}\n"
    "回复时顺带照顾到这些改动;不要因此单独多说一轮。"
)

# 只在 save_inference 工具真的提供时才写进提示,免得模型把一个没有的工具当文字输出
INFERENCE_HINT = (
    "如果这些改动明显透露了用户的偏好(比如反复删掉某一类景点),可以用 save_inference 记一条简短的推测;"
    "只是随手改字就不用记。记完照常用文字回复用户。"
)


def format_changes(changes: list[str]) -> str:
    """改动列表写进提示时的样子:一条一行。"""
    return "\n".join(f"- {c}" for c in changes)


def _slot(item: ItineraryItem) -> str:
    return item.period_label or _PERIOD_NAME[item.period]


def _name(item: ItineraryItem) -> str:
    return f"「{item.place}」" if item.place else "(未填标题的条目)"


def _short(text: str, limit: int = 40) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


@dataclass
class RouteTarget:
    """一段需要重新查询的路程:从起点条目到它在当天的下一个条目。"""

    day: int
    origin: ItineraryItem
    destination: ItineraryItem


def route_targets(itinerary: Itinerary) -> list[RouteTarget]:
    """哪些路段该重新查询:没锁的、和现在的前后条目对不上的路程,以及用户新加条目带来的、还没有路程的路段。
    用户手填的路程不在其中(它们归用户,对不上时见 travel_conflicts);当天最后一个条目没有下一站,没有路段可查。"""
    targets: list[RouteTarget] = []
    for day in itinerary.days:
        for item, nxt in item_pairs(day):
            if nxt is None or (item.travel and item.travel.user_edited):
                continue
            state = leg_state(item, nxt)
            if state == "broken" or (state == "none" and (item.user_edited or nxt.user_edited)):
                targets.append(RouteTarget(day.day, item, nxt))
    return targets


def format_targets(targets: list[RouteTarget]) -> str:
    return "\n".join(
        f"- 第 {t.day} 天{_slot(t.origin)}:{_name(t.origin)}→{_name(t.destination)}" for t in targets
    )


@dataclass
class TravelConflict:
    """用户手填的路程和现在的前后条目对不上了。"""

    day: int
    item: ItineraryItem
    leg: TravelLeg
    next_item: ItineraryItem | None  # 现在的下一个条目;没有就是已经成了当天最后一站


def travel_conflicts(itinerary: Itinerary) -> list[TravelConflict]:
    return [
        TravelConflict(day.day, item, item.travel, nxt)
        for day in itinerary.days
        for item, nxt in item_pairs(day)
        if item.travel is not None and item.travel.user_edited and leg_state(item, nxt) == "broken"
    ]


def _leg_text(leg: TravelLeg) -> str:
    parts = [leg.mode, f"{leg.minutes} 分钟" if leg.minutes is not None else None]
    return " · ".join(p for p in parts if p)


def format_conflicts(conflicts: list[TravelConflict]) -> str:
    lines = []
    for c in conflicts:
        now = f"现在{_name(c.item)}的下一站是{_name(c.next_item)}" if c.next_item else f"现在{_name(c.item)}已经是当天最后一站"
        lines.append(
            f"- 第 {c.day} 天:你手填的路程「{c.leg.from_place}」→「{c.leg.to_place}」({_leg_text(c.leg)}),但{now}"
        )
    return "\n".join(lines)


# 严重问题:用户亲手填的路程对不上了。每一轮系统提示都带着它,直到用户处理掉(见 agent._system_prompt)
TRAVEL_CONFLICT_NOTICE = (
    "【严重问题】面板上有用户亲手填的路程和现在的前后条目对不上了"
    "(用户把条目挪走了、改了地点,或在中间插进了新条目):\n{conflicts}\n"
    "这些路程是用户自己填的,可能比你查的更可靠,所以不要直接改。你这一轮的回复里必须先问用户:"
    "这几段要不要改、怎么改(请你重新查,还是他自己重新填,或者干脆清掉);"
    "用户明确同意之后,才用 get_route 重新查并提交新的路程。"
    "用户这一轮没有回答,下一轮你要接着问,每一轮都要提,直到解决为止。"
)

# 行程里有用户手填的路程时才写进提示
USER_TRAVEL_RULE = (
    "路程上标了 user_edited 的,是用户亲手填的(手填):服务端会锁住它,你改不了,也不要去改;"
    "你觉得它不准,先在对话里问用户。"
)


def _leg_changes(day: int, before: ItineraryItem, after: ItineraryItem) -> list[str]:
    """用户手填、改、清除路程的说明。只说用户手填的(模型自己写的路程,用户没动过,不算改动)。"""
    old = before.travel if before.travel and before.travel.user_edited else None
    new = after.travel if after.travel and after.travel.user_edited else None
    if new is None and old is None:
        return []
    key = lambda leg: (leg.from_place, leg.to_place, leg.mode, leg.minutes)  # noqa: E731
    if new is None:
        return [f"清除了第 {day} 天{_name(after)}到「{old.to_place}」的手填路程"]
    where = f"第 {day} 天{_name(after)}到「{new.to_place}」的路程"
    if old is None:
        return [f"手填了{where}:{_leg_text(new)}(用户手填,不要改)"]
    if key(old) != key(new):
        return [f"把{where}从「{_leg_text(old) or '空'}」改成了「{_leg_text(new)}」(用户手填,不要改)"]
    return []


def describe_changes(old: Itinerary, new: Itinerary) -> list[str]:
    """从 old 变成 new,用户改了什么;没有改动返回空列表。

    条目没有编号,按"同一个地点"认:两边都有的地点比较位置和描述,只在一边有的算删除/新增。
    同一天同一时段里一删一增,当作"换成"(最常见的是用户直接改了地点名)。
    """
    lines: list[str] = []
    old_days = {d.day: d for d in old.days}
    new_days = {d.day: d for d in new.days}

    places_old = Counter((d.day, i.place) for d in old.days for i in d.items)
    places_new = Counter((d.day, i.place) for d in new.days for i in d.items)

    # 某个地点整体搬了家(换天或换时段):只在 old 或 new 一边按天出现的算移动,不算删除加新增
    total_old = Counter(i.place for d in old.days for i in d.items)
    total_new = Counter(i.place for d in new.days for i in d.items)

    removed = [(d.day, i) for d in old.days for i in d.items if places_old[(d.day, i.place)] > places_new[(d.day, i.place)]]
    added = [(d.day, i) for d in new.days for i in d.items if places_new[(d.day, i.place)] > places_old[(d.day, i.place)]]

    # 先把"换天"的配成移动
    for day, item in list(removed):
        if total_new[item.place] >= total_old[item.place]:
            match = next(((d, a) for d, a in added if a.place == item.place), None)
            if match:
                removed.remove((day, item))
                added.remove(match)
                lines.append(f"把{_name(item)}从第 {day} 天{_slot(item)}挪到了第 {match[0]} 天{_slot(match[1])}")

    # 同一天同一时段一删一增:换成了别的
    for day, item in list(removed):
        match = next(((d, a) for d, a in added if d == day and _slot(a) == _slot(item)), None)
        if match:
            removed.remove((day, item))
            added.remove(match)
            line = f"把第 {day} 天{_slot(item)}的{_name(item)}换成了{_name(match[1])}"
            if match[1].description:
                line += f"(描述:{_short(match[1].description)})"
            lines.append(line)

    lines += [f"删除了第 {d} 天{_slot(i)}的{_name(i)}" for d, i in removed]
    for d, i in added:
        extra = f"(描述:{_short(i.description)})" if i.description else ""
        lines.append(f"在第 {d} 天{_slot(i)}新增了{_name(i)}{extra}")

    # 两边都有的条目:时段或描述变了
    for day, new_day in new_days.items():
        old_day = old_days.get(day)
        if old_day is None:
            continue
        old_by_place: dict[str, list[ItineraryItem]] = {}
        for i in old_day.items:
            old_by_place.setdefault(i.place, []).append(i)
        for item in new_day.items:
            candidates = old_by_place.get(item.place)
            if not candidates:
                continue
            before = candidates.pop(0)
            if _slot(before) != _slot(item):
                lines.append(f"把{_name(item)}从{_slot(before)}改到了{_slot(item)}(第 {day} 天)")
            if before.description != item.description:
                lines.append(
                    f"改了第 {day} 天{_name(item)}的描述:"
                    f"「{_short(before.description) or '空'}」→「{_short(item.description) or '空'}」"
                )
            lines += _leg_changes(day, before, item)

    # 只是同一天里先后顺序变了
    if not lines:
        for day, new_day in new_days.items():
            old_day = old_days.get(day)
            if old_day and [i.place for i in old_day.items] != [i.place for i in new_day.items]:
                lines.append(f"调整了第 {day} 天条目的先后顺序")
    return lines
