/** 把面板里的行程草稿导出成 Markdown。纯函数:不调后端、不调模型,只读传进来的行程。
 *
 * 只导出行程本身。偏好笔记不在 Itinerary 里,所以不会出现在这里。 */
import { PERIOD_LABEL, SOURCE_LABEL } from './itinerary'
import type { Fact, Itinerary, ItineraryItem } from './itinerary'
import { displayOrder } from './itineraryEdit'
import {
  FACT_KIND_LABEL,
  STALE_EXPORT_LABEL,
  factProvenance,
  isWebUrl,
  legState,
  linkLabel,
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
  const where = isWebUrl(fact.url) ? `[${site}](${encodeUrl(fact.url)})` : site
  const parts = [...(fact.official ? ['官方'] : []), where, factProvenance(fact), ...(fact.needs_check ? ['数字待核对'] : [])]
  return `${label}:${esc(fact.text)}(${parts.join(' · ')})`
}

/** 链接地址里的括号和空白会截断 Markdown 链接,转成百分号编码(encodeURIComponent 不编码括号,要自己来) */
const encodeUrl = (url: string): string =>
  url.replace(/[()\s]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase().padStart(2, '0'))

/** 了解更多这一行:每个链接「[站点 · 标题](地址)」;不是 http(s) 的链接不导出(也不写它的地址);一个都没有就不写 */
function linksLine(item: ItineraryItem): string | null {
  const links = (item.links ?? []).filter((l) => isWebUrl(l.url))
  if (links.length === 0) return null
  return `了解更多:${links.map((l) => `[${esc(linkLabel(l))}](${encodeUrl(l.url)})`).join(' · ')}`
}

/** 这个条目的路程那一行:对得上现在的下一站就写方式和耗时(手填的标出来);对不上就写「未核对」;
 * 没有下一个条目(当天最后一站)也没有留着的路程,就不写这一行。 */
function travelLine(item: ItineraryItem, next: ItineraryItem | undefined): string | null {
  const leg = item.travel
  if (!leg) return null
  if (legState(item, next) === 'broken') return `路程:${STALE_EXPORT_LABEL}(与现在的下一站不一致)`
  const text = travelText(leg)
  if (!text) return null
  return `到「${esc(next!.place)}」:${esc(text)}${leg.user_edited ? '(手填)' : ''}`
}

function itemLines(item: ItineraryItem, next: ItineraryItem | undefined): string[] {
  const place = `**${esc(item.place)}**`
  const text = item.description ? `${place}:${esc(item.description)}` : place
  const tags = [sourceName(item), item.period_label ? `时段:${esc(item.period_label)}` : undefined].filter(Boolean)
  const lines = [`- ${text}(${tags.join(',')})`]
  const travel = travelLine(item, next)
  if (travel) lines.push(`  - ${travel}`)
  const links = linksLine(item)
  if (links) lines.push(`  - ${links}`)
  for (const fact of item.facts ?? []) lines.push(`  - ${factLine(fact)}`)
  return lines
}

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
    const ordered = displayOrder(day.items)
    let current: string | undefined
    ordered.forEach((item, index) => {
      if (item.period !== current) {
        if (current !== undefined) out.push('')
        out.push(`### ${esc(PERIOD_LABEL[item.period])}`, '')
        current = item.period
      }
      out.push(...itemLines(item, ordered[index + 1]))
    })
    if (current !== undefined) out.push('')
  }
  return out.join('\n')
}
