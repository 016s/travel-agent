/** 用户在面板里编辑行程的纯函数:都不修改入参,返回新行程;没有实际改动就原样返回入参。
 *
 * 约定(ADR-0005):
 * - 用户改过或新增的条目带 user_edited,内容按自由文本保存,不校验格式。
 * - 条目的路程等工具数据保留原值,不删;条目的"上一站"变了就标 stale(待更新)。
 *   只有带路程数据的条目才会被标,没有工具数据的条目标了也没有意义。
 *
 * 顺序约定:
 * - 普通条目(上午/下午/晚上)之间永远按时段自动排序。
 * - 自定义时段的条目(有 period_label)不参与排序,固定在用户放的位置,不会被别的条目"吸"过去。
 * - 所有操作里的 index、gap 都是 displayOrder 之后的位置,面板渲染用的也是它。
 */
import { PERIODS } from './itinerary'
import type { Itinerary, ItineraryItem, Period } from './itinerary'

/** day 是 days 数组的下标(不是"第几天"),index 是这一天按 displayOrder 排好后的下标 */
export type ItemRef = { day: number; index: number }

/** 拖到哪里:第 day 天的第 gap 个缝隙。缝隙 0 在第一个条目前面,缝隙 n 在最后一个条目后面 */
export type DropTarget = { day: number; gap: number }

/** 新增条目的时段:普通时段,或用户自己起名的时段 */
export type When = { period: Period } | { label: string }

export type ItemPatch = {
  place?: string
  description?: string
  /** 改成某个普通时段(自定义时段的条目传它,就是改回普通时段) */
  period?: Period
  /** 改成自定义时段,或修改自定义时段的名字 */
  label?: string
}

export const isCustom = (item: ItineraryItem): boolean => !!item.period_label

const rank = (p: Period) => PERIODS.indexOf(p)

/**
 * 面板上的显示顺序:普通条目按上午/下午/晚上排序(同一时段内保持原来的先后),
 * 自定义条目钉在自己的位置上不动,普通条目填进剩下的位置。
 */
export function displayOrder(items: ItineraryItem[]): ItineraryItem[] {
  const standard = items.filter((i) => !isCustom(i)).sort((a, b) => rank(a.period) - rank(b.period))
  let next = 0
  return items.map((i) => (isCustom(i) ? i : standard[next++]))
}

function hasToolData(item: ItineraryItem): boolean {
  return item.transport != null || item.travel_minutes != null
}

function markStale(items: ItineraryItem[], targets: (ItineraryItem | undefined)[]): ItineraryItem[] {
  return items.map((item) =>
    targets.includes(item) && hasToolData(item) ? { ...item, stale: true } : item,
  )
}

function withDay(it: Itinerary, dayIndex: number, items: ItineraryItem[]): Itinerary {
  return { ...it, days: it.days.map((d, i) => (i === dayIndex ? { ...d, items } : d)) }
}

function dayItems(it: Itinerary, dayIndex: number): ItineraryItem[] | undefined {
  const day = it.days[dayIndex]
  return day && displayOrder(day.items)
}

/** 普通时段的条目该插在哪:最后一个"不晚于 period"的普通条目之后,没有就在最前面。
 * 自定义条目不参与判断,所以不会被新条目"吸"到旁边。 */
function slotFor(items: ItineraryItem[], period: Period): number {
  let at = 0
  items.forEach((item, i) => {
    if (!isCustom(item) && rank(item.period) <= rank(period)) at = i + 1
  })
  return at
}

function insertAt(items: ItineraryItem[], at: number, item: ItineraryItem): ItineraryItem[] {
  return [...items.slice(0, at), item, ...items.slice(at)]
}

/** 改条目:地点、描述、时段。内容没变就原样返回。
 * 地点变了、且带路程数据时标待更新;换了时段等于挪了位置,按移动处理。 */
export function updateItem(it: Itinerary, ref: ItemRef, patch: ItemPatch): Itinerary {
  const items = dayItems(it, ref.day)
  const old = items?.[ref.index]
  if (!items || !old) return it

  const place = patch.place ?? old.place
  const description = patch.description ?? old.description
  const label = patch.label?.trim() || undefined
  const toStandard = patch.period !== undefined && (isCustom(old) || patch.period !== old.period)
  const toCustom = !toStandard && label !== undefined && label !== old.period_label
  if (place === old.place && description === old.description && !toStandard && !toCustom) return it

  const edited: ItineraryItem = { ...old, place, description, user_edited: true }
  // 开放时间、门票、闭馆说的是原来那个地点:换了地点就不再适用,留着只会带着旧来源误导用户
  if (place !== old.place) delete edited.facts
  if (toStandard) {
    delete edited.period_label
    edited.period = patch.period!
    const rest = items.filter((i) => i !== old)
    const at = slotFor(rest, edited.period)
    const moved = insertAt(rest, at, edited)
    return withDay(it, ref.day, markStale(moved, [edited, items[ref.index + 1], moved[at + 1]]))
  }
  if (toCustom) edited.period_label = label
  if (place !== old.place && hasToolData(old)) edited.stale = true
  return withDay(it, ref.day, items.map((i) => (i === old ? edited : i)))
}

/** 删条目。排在它后面的那个条目,上一站变了,标待更新。 */
export function removeItem(it: Itinerary, ref: ItemRef): Itinerary {
  const items = dayItems(it, ref.day)
  const old = items?.[ref.index]
  if (!items || !old) return it
  return withDay(it, ref.day, markStale(items.filter((i) => i !== old), [items[ref.index + 1]]))
}

/** 在第 dayIndex 天新增一个条目。普通时段插进该时段的末尾;自定义时段放到当天最后,之后由用户拖。
 * 来源沿用 model(后端只认 map/weather/model),界面上靠 user_edited 标出这是用户自己写的。 */
export function addItem(
  it: Itinerary,
  dayIndex: number,
  when: When,
  place: string,
  description = '',
): Itinerary {
  const items = dayItems(it, dayIndex)
  if (!items) return it
  const base = { place, description, source: 'model', user_edited: true } as const

  if ('label' in when) {
    // 后端要求有一个普通时段:取前面最近的普通条目的时段,仅为兼容,显示和排序都不看它
    const lastStandard = items.findLast((i) => !isCustom(i))
    const added: ItineraryItem = {
      ...base,
      period: lastStandard?.period ?? 'morning',
      period_label: when.label.trim(),
    }
    return withDay(it, dayIndex, [...items, added])
  }
  const added: ItineraryItem = { ...base, period: when.period }
  const at = slotFor(items, when.period)
  const inserted = insertAt(items, at, added)
  return withDay(it, dayIndex, markStale(inserted, [inserted[at + 1]]))
}

/**
 * 把条目拖进某个缝隙(可以跨天)。
 * - 普通条目:时段会限制在缝隙两侧最近的普通条目之间,保持自动排序;自己的时段在范围内就不变。
 * - 自定义条目:原样放进缝隙,不受时段限制。
 * 移动的条目、原位置后面的条目、新位置后面的条目都标待更新;纯移动不算改过内容,不加 user_edited。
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
  const gap = sameDay && from.index < to.gap ? to.gap - 1 : to.gap // 取出自己之后,缝隙的位置

  let moved = moving
  if (!isCustom(moving)) {
    const before = rest.slice(0, gap).findLast((i) => !isCustom(i))
    const after = rest.slice(gap).find((i) => !isCustom(i))
    const lo = before ? rank(before.period) : 0
    const hi = after ? rank(after.period) : PERIODS.length - 1
    const r = Math.min(Math.max(rank(moving.period), lo), hi)
    if (r !== rank(moving.period)) moved = { ...moving, period: PERIODS[r] }
  }

  const inserted = insertAt(rest, gap, moved)
  const oldNext = source[from.index + 1]
  // 同一天内,原位置后面的条目也在 inserted 里,一次标完
  const staleTargets = [moved, inserted[gap + 1], ...(sameDay ? [oldNext] : [])]
  return {
    ...it,
    days: it.days.map((d, i) => {
      if (i === to.day) return { ...d, items: markStale(inserted, staleTargets) }
      if (i === from.day) return { ...d, items: markStale(source.filter((x) => x !== moving), [oldNext]) }
      return d
    }),
  }
}
