/** 用户在面板里编辑行程的纯函数:都不修改入参,返回新行程;没有实际改动就原样返回入参。
 *
 * 约定(ADR-0005):
 * - 用户改过或新增的条目带 user_edited,内容按自由文本保存,不校验格式。
 * - 路程挂在起点条目上(travel:从这个条目到当天下一个条目),写明从哪到哪。编辑、删除、拖动、新增
 *   都不去改别的条目的路程:对不对得上现在的前后条目,由 legState / legIssue 实时判断(itineraryText.ts),
 *   不在编辑时打标记。用户亲手填的路程带 user_edited,助手不能擅自改。
 *
 * 顺序约定:
 * - 每天的条目严格按时段排序:上午在前、下午居中、晚上在后,同一时段内保持原来的先后。
 * - 拖动不改变条目的时段:同一天内只能在自己时段的范围里排先后,拖到别的时段的范围就不动;
 *   拖到另一天时,落在那天的哪里都行,条目归并到那天自己时段的范围里,范围内的位置按落点排。
 * - period_label(旧数据里用户起的时段名)只用来显示,不影响排序;编辑保存那样的条目后就变回普通时段。
 * - 所有操作里的 index、gap 都是 displayOrder 之后的位置,面板渲染用的也是它。
 */
import { PERIODS } from './itinerary'
import type { Itinerary, ItineraryItem, Period, TravelLeg } from './itinerary'

/** day 是 days 数组的下标(不是"第几天"),index 是这一天按 displayOrder 排好后的下标 */
export type ItemRef = { day: number; index: number }

/** 拖到哪里:第 day 天的第 gap 个缝隙。缝隙 0 在第一个条目前面,缝隙 n 在最后一个条目后面 */
export type DropTarget = { day: number; gap: number }

/** 新增条目的时段:只能是上午、下午、晚上 */
export type When = { period: Period }

/** 用户在表单里填的路程:出行方式(可空)和耗时分钟(可空)。两样都空就是清除这段路程 */
export type TravelPatch = { mode: string; minutes: number | null }

export type ItemPatch = {
  place?: string
  description?: string
  /** 改成某个普通时段(旧数据里带自定义时段名的条目传它,就是改回普通时段) */
  period?: Period
  /** 填/改/清除从这个条目到下一个条目的路程;没有下一个条目时忽略。不传就是不动 */
  travel?: TravelPatch
}

const rank = (p: Period) => PERIODS.indexOf(p)

/** 面板上的显示顺序:严格按上午/下午/晚上排序,同一时段内保持原来的先后(稳定排序) */
export function displayOrder(items: ItineraryItem[]): ItineraryItem[] {
  return [...items].sort((a, b) => rank(a.period) - rank(b.period))
}

function withDay(it: Itinerary, dayIndex: number, items: ItineraryItem[]): Itinerary {
  return { ...it, days: it.days.map((d, i) => (i === dayIndex ? { ...d, items } : d)) }
}

function dayItems(it: Itinerary, dayIndex: number): ItineraryItem[] | undefined {
  const day = it.days[dayIndex]
  return day && displayOrder(day.items)
}

/** 条目该插在该时段的末尾:最后一个"不晚于 period"的条目之后,没有就在最前面 */
function slotFor(items: ItineraryItem[], period: Period): number {
  let at = 0
  items.forEach((item, i) => {
    if (rank(item.period) <= rank(period)) at = i + 1
  })
  return at
}

function insertAt(items: ItineraryItem[], at: number, item: ItineraryItem): ItineraryItem[] {
  return [...items.slice(0, at), item, ...items.slice(at)]
}

/** 这段路程的内容(方式、耗时)是不是空的 */
const emptyTravel = (patch: TravelPatch): boolean => patch.mode.trim() === '' && patch.minutes == null

/**
 * 把用户填的路程写到 list[at] 上:从它到下一个条目,手填锁定。方式和耗时都空就清除。
 * 没有下一个条目时原样返回(当天最后一站没有"到哪")。
 */
function applyTravel(list: ItineraryItem[], at: number, patch: TravelPatch): ItineraryItem[] {
  const owner = list[at]
  const next = list[at + 1]
  if (!owner || !next) return list
  const { travel: _old, ...rest } = owner
  void _old
  const mode = patch.mode.trim()
  const leg: TravelLeg | undefined = emptyTravel(patch)
    ? undefined
    : {
        from_place: owner.place,
        to_place: next.place,
        ...(mode !== '' && { mode }),
        ...(patch.minutes != null && { minutes: patch.minutes }),
        user_edited: true,
      }
  const updated: ItineraryItem = leg ? { ...rest, travel: leg } : rest
  return list.map((x, i) => (i === at ? updated : x))
}

/** 改条目:地点、描述、时段、路程。内容没变就原样返回。
 * 换了时段等于挪了位置,按移动处理(挪到新时段的末尾)。改地点会去掉旧地点的现实信息。
 * 只改路程不算改了条目内容,不加 user_edited。 */
export function updateItem(it: Itinerary, ref: ItemRef, patch: ItemPatch): Itinerary {
  const items = dayItems(it, ref.day)
  const old = items?.[ref.index]
  if (!items || !old) return it

  const place = patch.place ?? old.place
  const description = patch.description ?? old.description
  const toPeriod = patch.period !== undefined && (old.period_label !== undefined || patch.period !== old.period)
  const contentChanged = place !== old.place || description !== old.description || toPeriod

  let edited: ItineraryItem = old
  if (contentChanged) {
    edited = { ...old, place, description, user_edited: true }
    // 开放时间、门票、闭馆说的是原来那个地点:换了地点就不再适用,留着只会带着旧来源误导用户
    // 了解更多的链接同理:它们介绍的是原来那个地点
    if (place !== old.place) {
      delete edited.facts
      delete edited.links
    }
    if (toPeriod) {
      delete edited.period_label
      edited.period = patch.period!
    }
  }

  let list = items
  let at = ref.index
  if (toPeriod) {
    const rest = items.filter((i) => i !== old)
    at = slotFor(rest, edited.period)
    list = insertAt(rest, at, edited)
  } else if (contentChanged) {
    list = items.map((i) => (i === old ? edited : i))
  }
  if (patch.travel) list = applyTravel(list, at, patch.travel)

  const changed = contentChanged || list[at] !== old
  if (!changed) return it
  // 路程和原来一模一样(比如再保存一次同样的内容)就不算改动
  if (!contentChanged && JSON.stringify(list[at]) === JSON.stringify(old)) return it
  return withDay(it, ref.day, list)
}

/** 去掉某个条目的路程(从它到下一个条目)。本来就没有就原样返回。 */
export function clearTravel(it: Itinerary, ref: ItemRef): Itinerary {
  const items = dayItems(it, ref.day)
  const old = items?.[ref.index]
  if (!items || !old?.travel) return it
  const { travel: _gone, ...rest } = old
  void _gone
  return withDay(it, ref.day, items.map((i) => (i === old ? rest : i)))
}

/** 删条目。 */
export function removeItem(it: Itinerary, ref: ItemRef): Itinerary {
  const items = dayItems(it, ref.day)
  const old = items?.[ref.index]
  if (!items || !old) return it
  return withDay(it, ref.day, items.filter((i) => i !== old))
}

/**
 * 在第 dayIndex 天新增一个条目,插进该时段的末尾,保持当天严格按上午、下午、晚上排序。
 * 只有时段是必需的:地点、描述、路程都可以先空着,之后再补。travel 是从新条目到它的下一个条目
 * (新条目成为当天最后一个时忽略)。
 * 来源沿用 model(后端只认 map/weather/model),界面上靠 user_edited 标出这是用户自己写的。
 */
export function addItem(
  it: Itinerary,
  dayIndex: number,
  when: When,
  place: string,
  description = '',
  travel?: TravelPatch,
): Itinerary {
  const items = dayItems(it, dayIndex)
  if (!items) return it
  const added: ItineraryItem = { period: when.period, place, description, source: 'model', user_edited: true }
  const at = slotFor(items, when.period)
  let list = insertAt(items, at, added)
  if (travel) list = applyTravel(list, at, travel)
  return withDay(it, dayIndex, list)
}

/**
 * 把条目拖进某个缝隙(可以跨天)。拖动从不改变条目的时段:
 * - 同一天内:缝隙必须在条目自己时段的范围里(含这个时段和相邻时段之间的交界),否则原样返回;
 * - 跨天:缝隙落在那天的哪里都行,会被夹到那天同一时段的范围里(那天没有这个时段的条目时,
 *   就是它按时段该在的位置)。
 * 纯移动不改条目内容,不加 user_edited;路程也不动(对不对得上由 legIssue 实时判断)。
 */
export function moveItem(it: Itinerary, from: ItemRef, to: DropTarget): Itinerary {
  const source = dayItems(it, from.day)
  const moving = source?.[from.index]
  const target = it.days[to.day]
  if (!source || !moving || !target) return it

  const sameDay = from.day === to.day
  const base = sameDay ? source : displayOrder(target.items)
  if (to.gap < 0 || to.gap > base.length) return it
  // 放回自己上面或下面的缝隙,位置不变
  if (sameDay && (to.gap === from.index || to.gap === from.index + 1)) return it

  const rest = base.filter((i) => i !== moving)
  let gap = sameDay && from.index < to.gap ? to.gap - 1 : to.gap // 取出自己之后,缝隙的位置

  // 自己时段的范围:前面最后一个更早时段的条目之后,到后面第一个更晚时段的条目之前
  const r = rank(moving.period)
  let lo = 0
  let hi = rest.length
  rest.forEach((item, i) => {
    if (rank(item.period) < r) lo = i + 1
    else if (rank(item.period) > r && i < hi) hi = i
  })
  if (sameDay && (gap < lo || gap > hi)) return it // 拖到别的时段的范围:光标照常显示,松手不动
  gap = Math.min(Math.max(gap, lo), hi)

  const inserted = insertAt(rest, gap, moving)
  return {
    ...it,
    days: it.days.map((d, i) => {
      if (i === to.day) return { ...d, items: inserted }
      if (i === from.day) return { ...d, items: source.filter((x) => x !== moving) }
      return d
    }),
  }
}
