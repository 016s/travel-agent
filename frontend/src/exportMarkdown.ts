/** 把面板里的行程草稿导出成 Markdown。纯函数:不调后端、不调模型,只读传进来的行程。
 *
 * 只导出行程本身。偏好笔记和画像不在 Itinerary 里,所以不会出现在这里。 */
import { SOURCE_LABEL } from './itinerary'
import type { Fact, Itinerary, ItineraryItem } from './itinerary'
import { displayOrder } from './itineraryEdit'
import {
  FACT_KIND_LABEL,
  STALE_EXPORT_LABEL,
  factProvenance,
  isWebUrl,
  periodName,
  sourceName,
  travelText,
  weatherParts,
} from './itineraryText'

/** 用户和模型写的都是自由文本:换行压成空格,Markdown 符号加反斜杠,免得破坏版式 */
const esc = (s: string): string => s.replace(/\s*\n\s*/g, ' ').replace(/[\\`*_[\]<>~|]/g, '\\$&')

/** 一条现实信息:有来源就带上官方标记、网站(有安全的链接就做成链接)、页面日期和查询日期;未确认只写「未确认」 */
function factLine(fact: Fact): string {
  const label = FACT_KIND_LABEL[fact.kind]
  if (fact.unconfirmed || !fact.url) return `${label}:未确认`
  const site = esc(fact.site_name || fact.url)
  // 链接里的括号和空白会截断 Markdown 链接,转成百分号编码(encodeURIComponent 不编码括号,要自己来)
  const encode = (c: string) => '%' + c.charCodeAt(0).toString(16).toUpperCase().padStart(2, '0')
  const where = isWebUrl(fact.url) ? `[${site}](${fact.url.replace(/[()\s]/g, encode)})` : site
  const parts = [...(fact.official ? ['官方'] : []), where, factProvenance(fact), ...(fact.needs_check ? ['数字待核对'] : [])]
  return `${label}:${esc(fact.text)}(${parts.join(' · ')})`
}

function itemLines(item: ItineraryItem): string[] {
  const place = `**${esc(item.place)}**`
  const text = item.description ? `${place}:${esc(item.description)}` : place
  const tags = [sourceName(item), item.stale ? STALE_EXPORT_LABEL : undefined].filter(Boolean)
  const lines = [`- ${text}(${tags.join(',')})`]
  const travel = travelText(item)
  if (travel) lines.push(`  - 交通:${esc(travel)}`)
  for (const fact of item.facts ?? []) lines.push(`  - ${factLine(fact)}`)
  return lines
}

/** 同一个标题下的条目放一起:自定义时段按名字分,不和同名的内置时段混在一起 */
const periodKey = (item: ItineraryItem): string =>
  item.period_label ? `custom:${item.period_label}` : item.period

export function itineraryToMarkdown(it: Itinerary): string {
  const out: string[] = [`# ${esc(it.destination)}行程`, '']
  const summary = [it.start_date, it.travelers ? `${it.travelers} 人` : undefined, it.budget_level]
    .filter((s): s is string => Boolean(s))
    .map(esc)
  if (summary.length > 0) out.push(summary.join(' · '), '')
  if (it.assumptions.length > 0) out.push('待确认的假设:', '', ...it.assumptions.map((a) => `- ${esc(a)}`), '')

  for (const day of it.days) {
    out.push(day.date ? `## 第 ${day.day} 天 · ${esc(day.date)}` : `## 第 ${day.day} 天`, '')
    if (day.weather) {
      // 概况是天气服务的原文,要转义;气温、降水概率是我们自己拼的,不用
      const [summary, ...rest] = weatherParts(day.weather)
      out.push(`天气:${[esc(summary), ...rest].join(' ')}(${SOURCE_LABEL.weather})`, '')
    }
    let current: string | undefined
    for (const item of displayOrder(day.items)) {
      const key = periodKey(item)
      if (key !== current) {
        if (current !== undefined) out.push('')
        out.push(`### ${esc(periodName(item))}`, '')
        current = key
      }
      out.push(...itemLines(item))
    }
    if (current !== undefined) out.push('')
  }
  return out.join('\n')
}
