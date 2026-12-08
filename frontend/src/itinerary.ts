export type Period = 'morning' | 'afternoon' | 'evening'
/** map = 地图数据,weather = 天气服务,model = 模型知识 */
export type Source = 'map' | 'weather' | 'model'

/** 开放时间、门票、闭馆:会变的现实信息 */
export type FactKind = 'opening_hours' | 'ticket_price' | 'closure'

/** 条目上的一条现实信息。要么有来源(链接、查询日期),要么是「未确认」(GLOSSARY) */
export type Fact = {
  kind: FactKind
  text: string
  url?: string
  site_name?: string
  /** 来源页面的发布日期 */
  page_date?: string
  /** 助手查询的日期 */
  checked_on?: string
  official?: boolean
  unconfirmed?: boolean
  /** 来源的摘要和读过的原文里找不到这句话里的数字:请用户点开来源核对 */
  needs_check?: boolean
}

/**
 * 一段路程:从这个条目到当天下一个条目(挂在起点条目上),明确写着从哪到哪。
 * from_place / to_place 对不上现在的条目和下一个条目时,这段路程就不适用了(见 legState)。
 * user_edited:用户手填的,助手不能擅自改。
 */
export type TravelLeg = {
  from_place: string
  to_place: string
  /** 交通方式,如「地铁」「步行」 */
  mode?: string
  /** 大约多少分钟 */
  minutes?: number
  user_edited?: true
}

/** 条目下面的「了解更多」链接:点开是介绍这个地方的网页(大众点评、美团、携程、景区官网等) */
export type ItemLink = {
  title: string
  /** 只会是 http(s) 地址(解析时丢掉别的) */
  url: string
  /** 来源站点名,如「大众点评」,由服务端按链接的域名填;没有就只显示标题 */
  site?: string
}

/** 一个条目最多显示这么多个链接 */
export const MAX_ITEM_LINKS = 3

export type ItineraryItem = {
  /** 上午/下午/晚上;每天的条目严格按它排序 */
  period: Period
  /** 旧数据里用户起的时段名(如"夜宵"),只用来显示,不影响排序;界面上已经不能再建 */
  period_label?: string
  place: string
  description: string
  /** 从这个条目到当天下一个条目的路程;没有就是还没填 */
  travel?: TravelLeg
  source: Source
  /** 没有实时地图数据的条目(如台湾、没配腾讯地图 Key),内容来自模型知识 */
  no_map_data?: boolean
  /** 用户在面板里改过或新增的条目,内容是自由文本,不做格式校验(ADR-0005) */
  user_edited?: boolean
  /** 开放时间、门票、闭馆等现实信息,各带来源或「未确认」;没有时没有这个字段 */
  facts?: Fact[]
  /** 了解更多的链接(最多 3 个);没有时没有这个字段 */
  links?: ItemLink[]
}

/** 当天的天气预报,只来自天气服务 */
export type DayWeather = {
  summary: string
  temp_min?: number
  temp_max?: number
  precipitation_probability?: number
}

export type ItineraryDay = { day: number; date?: string; weather?: DayWeather; items: ItineraryItem[] }

export type Itinerary = {
  destination: string
  start_date?: string
  travelers?: number
  budget_level?: string
  /** 模型按默认值补上的信息,等用户确认或更正 */
  assumptions: string[]
  days: ItineraryDay[]
}

/** 天气预报能查到今天起多少天(含今天),与后端天气通的范围一致 */
export const FORECAST_WINDOW_DAYS = 15

export const PERIODS: readonly Period[] = ['morning', 'afternoon', 'evening']
export const PERIOD_LABEL: Record<Period, string> = { morning: '上午', afternoon: '下午', evening: '晚上' }
export const SOURCE_LABEL: Record<Source, string> = {
  map: '地图数据',
  weather: '天气服务',
  model: '模型知识',
}
const SOURCES: readonly Source[] = ['map', 'weather', 'model']
const FACT_KINDS: readonly FactKind[] = ['opening_hours', 'ticket_price', 'closure']

type Obj = Record<string, unknown>

function obj(v: unknown, what: string): Obj {
  if (typeof v !== 'object' || v === null || Array.isArray(v)) throw new Error(`${what} 不是对象`)
  return v as Obj
}

function str(v: unknown, what: string): string {
  if (typeof v !== 'string') throw new Error(`${what} 不是字符串`)
  return v
}

function optStr(v: unknown, what: string): string | undefined {
  return v == null ? undefined : str(v, what)
}

function optNum(v: unknown, what: string): number | undefined {
  if (v == null) return undefined
  if (typeof v !== 'number') throw new Error(`${what} 不是数字`)
  return v
}

function oneOf<T extends string>(v: unknown, allowed: readonly T[], what: string): T {
  if (!allowed.includes(v as T)) throw new Error(`${what} 取值非法:${String(v)}`)
  return v as T
}

function strList(v: unknown, what: string): string[] {
  if (v == null) return []
  if (!Array.isArray(v) || v.some((x) => typeof x !== 'string')) throw new Error(`${what} 不是字符串列表`)
  return v as string[]
}

function parseFact(raw: unknown): Fact {
  const o = obj(raw, '现实信息')
  return {
    kind: oneOf(o.kind, FACT_KINDS, 'facts.kind'),
    text: str(o.text, 'facts.text'),
    ...(typeof o.url === 'string' && { url: o.url }),
    ...(typeof o.site_name === 'string' && { site_name: o.site_name }),
    ...(typeof o.page_date === 'string' && { page_date: o.page_date }),
    ...(typeof o.checked_on === 'string' && { checked_on: o.checked_on }),
    ...(o.official === true && { official: true }),
    ...(o.unconfirmed === true && { unconfirmed: true }),
    ...(o.needs_check === true && { needs_check: true }),
  }
}

/** 了解更多的链接:标题不是字符串、地址不是 http(s) 的元素直接丢掉(不让一个坏链接毁掉整个行程),最多留 3 个;一个都没有就没有这个字段 */
function parseLinks(raw: unknown): ItemLink[] | undefined {
  if (!Array.isArray(raw)) return undefined
  const links: ItemLink[] = []
  for (const entry of raw) {
    if (typeof entry !== 'object' || entry === null || Array.isArray(entry)) continue
    const o = entry as Obj
    if (typeof o.title !== 'string' || typeof o.url !== 'string' || !/^https?:\/\//i.test(o.url)) continue
    links.push({ title: o.title, url: o.url, ...(typeof o.site === 'string' && o.site !== '' && { site: o.site }) })
    if (links.length === MAX_ITEM_LINKS) break
  }
  return links.length > 0 ? links : undefined
}

/** 路程:起点、终点必须有;方式和耗时都没有就当作没有路程 */
function parseTravel(raw: unknown): TravelLeg | undefined {
  if (raw == null) return undefined
  const o = obj(raw, '路程')
  const from_place = str(o.from_place, 'travel.from_place')
  const to_place = str(o.to_place, 'travel.to_place')
  const mode = optStr(o.mode, 'travel.mode')?.trim() || undefined
  const minutes = optNum(o.minutes, 'travel.minutes')
  if (minutes !== undefined && minutes < 0) throw new Error('travel.minutes 不能是负数')
  if (mode === undefined && minutes === undefined) return undefined
  return {
    from_place,
    to_place,
    ...(mode !== undefined && { mode }),
    ...(minutes !== undefined && { minutes }),
    ...(o.user_edited === true && { user_edited: true as const }),
  }
}

function parseItem(raw: unknown): ItineraryItem {
  const o = obj(raw, '条目')
  return {
    period: oneOf(o.period, PERIODS, 'period'),
    place: str(o.place, 'place'),
    description: optStr(o.description, 'description') ?? '',
    ...(() => {
      const travel = parseTravel(o.travel)
      return travel ? { travel } : {}
    })(),
    source: oneOf(o.source, SOURCES, 'source'),
    no_map_data: o.no_map_data === true,
    ...(typeof o.period_label === 'string' && o.period_label !== '' && { period_label: o.period_label }),
    ...(o.user_edited === true && { user_edited: true }),
    ...(Array.isArray(o.facts) && o.facts.length > 0 && { facts: o.facts.map(parseFact) }),
    ...(() => {
      const links = parseLinks(o.links)
      return links ? { links } : {}
    })(),
  }
}

function parseWeather(raw: unknown): DayWeather | undefined {
  if (raw == null) return undefined
  const o = obj(raw, '天气')
  return {
    summary: str(o.summary, 'weather.summary'),
    temp_min: optNum(o.temp_min, 'temp_min'),
    temp_max: optNum(o.temp_max, 'temp_max'),
    precipitation_probability: optNum(o.precipitation_probability, 'precipitation_probability'),
  }
}

/** 校验并转换后端推送的行程 JSON;数据畸形时抛错。 */
export function parseItinerary(raw: unknown): Itinerary {
  const o = obj(raw, '行程')
  if (!Array.isArray(o.days)) throw new Error('days 不是数组')
  return {
    destination: str(o.destination, 'destination'),
    start_date: optStr(o.start_date, 'start_date'),
    travelers: optNum(o.travelers, 'travelers'),
    budget_level: optStr(o.budget_level, 'budget_level'),
    assumptions: strList(o.assumptions, 'assumptions'),
    days: o.days.map((d) => {
      const day = obj(d, '天')
      if (!Array.isArray(day.items)) throw new Error('items 不是数组')
      const n = optNum(day.day, 'day')
      if (n === undefined) throw new Error('day 缺失')
      return {
        day: n,
        date: optStr(day.date, 'date'),
        weather: parseWeather(day.weather),
        items: day.items.map(parseItem),
      }
    }),
  }
}
