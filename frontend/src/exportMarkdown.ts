/** 把面板里的行程草稿导出成 Markdown。纯函数:不调后端、不调模型,只读传进来的行程。
 *
 * 只导出行程本身。偏好笔记和画像不在 Itinerary 里,所以不会出现在这里。 */
import { PERIOD_LABEL, SOURCE_LABEL } from './itinerary'
import type { DayWeather, Itinerary, ItineraryItem } from './itinerary'
import { displayOrder } from './itineraryEdit'

const periodName = (item: ItineraryItem) => item.period_label ?? PERIOD_LABEL[item.period]

function itemLines(item: ItineraryItem): string[] {
  const text = item.description ? `**${item.place}**:${item.description}` : `**${item.place}**`
  // 用户改过的内容出自用户,不再标地图/模型来源(和面板一致)
  const tags = [item.user_edited ? '用户改过' : SOURCE_LABEL[item.source], item.stale ? '未核对' : undefined]
  const lines = [`- ${text}(${tags.filter(Boolean).join(',')})`]
  if (item.transport || item.travel_minutes != null) {
    const parts = [item.transport, item.travel_minutes != null ? `${item.travel_minutes} 分钟` : undefined]
    lines.push(`  - 交通:${parts.filter(Boolean).join(' · ')}`)
  }
  return lines
}

function weatherLine(w: DayWeather): string {
  const parts = [
    w.summary,
    w.temp_min != null && w.temp_max != null ? `${w.temp_min}~${w.temp_max}℃` : undefined,
    w.precipitation_probability != null ? `降水概率 ${w.precipitation_probability}%` : undefined,
  ]
  return `天气:${parts.filter(Boolean).join(' ')}(${SOURCE_LABEL.weather})`
}

export function toMarkdown(it: Itinerary): string {
  const out: string[] = [`# ${it.destination}行程`, '']
  const summary = [it.start_date, it.travelers ? `${it.travelers} 人` : undefined, it.budget_level].filter(Boolean)
  if (summary.length > 0) out.push(summary.join(' · '), '')
  if (it.assumptions.length > 0) out.push('待确认的假设:', '', ...it.assumptions.map((a) => `- ${a}`), '')

  for (const day of it.days) {
    out.push(day.date ? `## 第 ${day.day} 天 · ${day.date}` : `## 第 ${day.day} 天`, '')
    if (day.weather) out.push(weatherLine(day.weather), '')
    let current: string | undefined
    for (const item of displayOrder(day.items)) {
      const period = periodName(item)
      if (period !== current) {
        if (current !== undefined) out.push('')
        out.push(`### ${period}`, '')
        current = period
      }
      out.push(...itemLines(item))
    }
    if (current !== undefined) out.push('')
  }
  return out.join('\n')
}
