"""行程同步(ADR-0005):把用户在面板里的改动告诉 agent。

- describe_changes:对比库里已存的行程(助手上次知道的)和面板上现在的行程,写出改了什么。
  纯函数,只看条目,不检验内容真假,不查天气、不调高德。
- 同步只告知:这里的文字都是给模型看的提示,模型怎么理解、要不要追问由它决定。
"""

from collections import Counter

from .itinerary import Itinerary, ItineraryItem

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
    "请用一两句话说明你对这些改动的理解。不要修改行程,不要调用 update_itinerary,也不要查询任何东西。"
    "改动里如果有你觉得有疑点的地方(时间对不上、路程太远等),直接问用户,不要自己改。"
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

    # 只是同一天里先后顺序变了
    if not lines:
        for day, new_day in new_days.items():
            old_day = old_days.get(day)
            if old_day and [i.place for i in old_day.items] != [i.place for i in new_day.items]:
                lines.append(f"调整了第 {day} 天条目的先后顺序")
    return lines
