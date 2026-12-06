/** 行程条目、天气怎么用文字表达:面板显示和 Markdown 导出共用,改一处两边一起变。 */
import { PERIOD_LABEL, SOURCE_LABEL } from './itinerary'
import type { DayWeather, ItineraryItem } from './itinerary'

/** 待更新的条目导出时显示为「未核对」(GLOSSARY) */
export const STALE_EXPORT_LABEL = '未核对'
export const USER_EDITED_LABEL = '用户改过'

/** 条目的时段名:自定义时段用用户起的名字 */
export const periodName = (item: ItineraryItem): string => item.period_label ?? PERIOD_LABEL[item.period]

/** 条目的来源标签:用户改过的内容出自用户,不再标地图/模型来源 */
export const sourceName = (item: ItineraryItem): string =>
  item.user_edited ? USER_EDITED_LABEL : SOURCE_LABEL[item.source]

/** 交通和路上耗时,如「地铁 · 25 分钟」;两样都没有返回 null */
export function travelText(item: ItineraryItem): string | null {
  const parts = [item.transport, item.travel_minutes != null ? `${item.travel_minutes} 分钟` : undefined]
  const text = parts.filter(Boolean).join(' · ')
  return text || null
}

/** 一天天气的几段文字:第一段永远是概况(天气服务给的原文),后面是气温、降水概率(缺的就不出现) */
export function weatherParts(w: DayWeather): [summary: string, ...rest: string[]] {
  const rest = [
    w.temp_min != null && w.temp_max != null ? `${w.temp_min}~${w.temp_max}℃` : undefined,
    w.precipitation_probability != null ? `降水概率 ${w.precipitation_probability}%` : undefined,
  ].filter((s): s is string => s !== undefined)
  return [w.summary, ...rest]
}
