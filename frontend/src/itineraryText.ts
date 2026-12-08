/** 行程条目、天气怎么用文字表达:面板显示和 Markdown 导出共用,改一处两边一起变。 */
import { PERIOD_LABEL, SOURCE_LABEL } from './itinerary'
import type { DayWeather, Fact, ItemLink, ItineraryItem, TravelLeg } from './itinerary'

/** 对不上现在前后条目的路程,导出时显示为「未核对」(GLOSSARY:待更新) */
export const STALE_EXPORT_LABEL = '未核对'
export const USER_EDITED_LABEL = '用户改过'

/** 条目的时段名:旧数据里用户起过时段名的,显示那个名字(只用来显示,不影响排序) */
export const periodName = (item: ItineraryItem): string => item.period_label ?? PERIOD_LABEL[item.period]

/** 条目的来源标签:用户改过的内容出自用户,不再标地图/模型来源 */
export const sourceName = (item: ItineraryItem): string =>
  item.user_edited ? USER_EDITED_LABEL : SOURCE_LABEL[item.source]

/** 一段路程的方式和耗时,如「地铁 · 25 分钟」;两样都没有返回 null */
export function travelText(leg: TravelLeg): string | null {
  const parts = [leg.mode, leg.minutes != null ? `${leg.minutes} 分钟` : undefined]
  const text = parts.filter(Boolean).join(' · ')
  return text || null
}

/**
 * 路程和现在的前后条目对不对得上:
 * none = 没有路程;ok = 起点是这个条目、终点是当天下一个条目;broken = 对不上(下一站换了、自己改了名、
 * 现在是当天最后一站)。next 是这个条目按显示顺序的下一个条目。
 */
export type LegState = 'none' | 'ok' | 'broken'

export function legState(item: ItineraryItem, next: ItineraryItem | undefined): LegState {
  const leg = item.travel
  if (!leg) return 'none'
  const matches =
    next !== undefined && leg.from_place.trim() === item.place.trim() && leg.to_place.trim() === next.place.trim()
  return matches ? 'ok' : 'broken'
}

/**
 * 路程要不要提醒用户:对不上的路程,没手填过的只是「待更新」(助手会重新查),
 * 手填过的是「严重问题」(助手不能擅自改,要用户决定)。
 */
export type LegIssue = 'none' | 'ok' | 'outdated' | 'serious'

export function legIssue(item: ItineraryItem, next: ItineraryItem | undefined): LegIssue {
  const state = legState(item, next)
  if (state !== 'broken') return state
  return item.travel?.user_edited ? 'serious' : 'outdated'
}

/** 一天天气的几段文字:第一段永远是概况(天气服务给的原文),后面是气温、降水概率(缺的就不出现) */
export function weatherParts(w: DayWeather): [summary: string, ...rest: string[]] {
  const rest = [
    w.temp_min != null && w.temp_max != null ? `${w.temp_min}~${w.temp_max}℃` : undefined,
    w.precipitation_probability != null ? `降水概率 ${w.precipitation_probability}%` : undefined,
  ].filter((s): s is string => s !== undefined)
  return [w.summary, ...rest]
}

export const FACT_KIND_LABEL: Record<Fact['kind'], string> = {
  opening_hours: '开放时间',
  ticket_price: '门票',
  closure: '闭馆',
}

/** 来源链接只认 http(s):内容来自网页搜索,不能让 javascript: 之类的地址变成可点的链接 */
export const isWebUrl = (url: string): boolean => /^https?:\/\//i.test(url)

/** 一个了解更多链接显示的文字:「站点 · 标题」;没有站点就只写标题;标题是空的就用站点名,再没有就用域名 */
export function linkLabel(link: ItemLink): string {
  const title = link.title.trim()
  const site = link.site?.trim()
  if (title) return site ? `${site} · ${title}` : title
  if (site) return site
  try {
    return new URL(link.url).hostname
  } catch {
    return link.url
  }
}

/** 一条现实信息的来源说明:网站、页面日期、查询日期,如「四川省文旅厅 · 页面日期 2026-03-31 · 查询于 2026-12-07」。
 * 不含链接本身(面板和导出各自决定怎么放链接)。 */
export function factProvenance(fact: Fact): string {
  const parts = [
    fact.page_date ? `页面日期 ${fact.page_date}` : '页面日期未知',
    ...(fact.checked_on ? [`查询于 ${fact.checked_on}`] : []),
  ]
  return parts.join(' · ')
}
