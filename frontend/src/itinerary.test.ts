import { expect, test } from 'vitest'

import { parseItinerary } from './itinerary'

const valid = {
  destination: '成都',
  start_date: '2026-05-01',
  travelers: 2,
  budget_level: '中等',
  days: [
    {
      day: 1,
      date: '2026-05-01',
      items: [
        {
          period: 'morning',
          place: '宽窄巷子',
          description: '逛老街',
          travel: { from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 20, user_edited: true },
          source: 'model',
        },
      ],
    },
  ],
}

test('解析合法行程 JSON', () => {
  const it = parseItinerary(valid)
  expect(it.destination).toBe('成都')
  expect(it.days[0].items[0]).toMatchObject({ place: '宽窄巷子', source: 'model' })
})

test('解析路程:起点、终点、方式、耗时、用户手填', () => {
  const item = parseItinerary(valid).days[0].items[0]
  expect(item.travel).toEqual({ from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 20, user_edited: true })
})

test('路程只有起点和终点、既没有方式也没有耗时,当作没有路程', () => {
  const it = parseItinerary({
    destination: 'x',
    days: [{ day: 1, items: [{ period: 'morning', place: 'A', source: 'model', travel: { from_place: 'A', to_place: 'B' } }] }],
  })
  expect(it.days[0].items[0].travel).toBeUndefined()
})

test('路程的 user_edited 只认 true;只有耗时或只有方式也算有路程', () => {
  const it = parseItinerary({
    destination: 'x',
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: 'A', source: 'model', travel: { from_place: 'A', to_place: 'B', minutes: 9, user_edited: 'yes' } },
          { period: 'morning', place: 'B', source: 'model', travel: { from_place: 'B', to_place: 'C', mode: '步行' } },
        ],
      },
    ],
  })
  expect(it.days[0].items[0].travel).toEqual({ from_place: 'A', to_place: 'B', minutes: 9 })
  expect(it.days[0].items[1].travel).toEqual({ from_place: 'B', to_place: 'C', mode: '步行' })
})

test('旧字段(transport、travel_minutes、stale)不再解析', () => {
  const item = parseItinerary({
    destination: 'x',
    days: [{ day: 1, items: [{ period: 'morning', place: 'A', source: 'model', transport: '地铁', travel_minutes: 5, stale: true }] }],
  }).days[0].items[0]
  expect(item).not.toHaveProperty('transport')
  expect(item).not.toHaveProperty('travel_minutes')
  expect(item).not.toHaveProperty('stale')
})

test('可选字段缺失时也能解析', () => {
  const it = parseItinerary({
    destination: '大阪',
    days: [{ day: 1, items: [{ period: 'evening', place: '道顿堀', source: 'model' }] }],
  })
  expect(it.days[0].items[0].travel).toBeUndefined()
  expect(it.days[0].items[0].description).toBe('')
})

test.each([
  ['非对象', 'oops'],
  ['缺少目的地', { days: [] }],
  ['非法时间段', { destination: 'x', days: [{ day: 1, items: [{ period: 'noon', place: 'p', source: 'model' }] }] }],
  ['路程缺少终点', { destination: 'x', days: [{ day: 1, items: [{ period: 'morning', place: 'p', source: 'model', travel: { from_place: 'p', mode: '步行' } }] }] }],
  ['路程耗时是负数', { destination: 'x', days: [{ day: 1, items: [{ period: 'morning', place: 'p', source: 'model', travel: { from_place: 'p', to_place: 'q', minutes: -3 } }] }] }],
  ['路程耗时不是数字', { destination: 'x', days: [{ day: 1, items: [{ period: 'morning', place: 'p', source: 'model', travel: { from_place: 'p', to_place: 'q', minutes: '5' } }] }] }],
  ['非法数据来源', { destination: 'x', days: [{ day: 1, items: [{ period: 'morning', place: 'p', source: 'guess' }] }] }],
])('拒绝畸形数据:%s', (_name, input) => {
  expect(() => parseItinerary(input)).toThrow()
})

test('解析假设列表,缺省时为空数组', () => {
  expect(parseItinerary({ ...valid, assumptions: ['默认 3 天', '预算中等'] }).assumptions).toEqual([
    '默认 3 天',
    '预算中等',
  ])
  expect(parseItinerary(valid).assumptions).toEqual([])
})

test('拒绝非字符串列表的假设', () => {
  expect(() => parseItinerary({ ...valid, assumptions: [1, 2] })).toThrow()
  expect(() => parseItinerary({ ...valid, assumptions: '默认 3 天' })).toThrow()
})

test('解析每天的天气预报,来源为天气服务', () => {
  const it = parseItinerary({
    destination: '成都',
    days: [
      {
        day: 1,
        weather: { summary: '小雨', temp_min: 17, temp_max: 22, precipitation_probability: 80 },
        items: [],
      },
      { day: 2, items: [] },
    ],
  })
  expect(it.days[0].weather).toEqual({
    summary: '小雨',
    temp_min: 17,
    temp_max: 22,
    precipitation_probability: 80,
  })
  expect(it.days[1].weather).toBeUndefined()
})

test('天气字段畸形时抛错', () => {
  expect(() =>
    parseItinerary({ destination: '成都', days: [{ day: 1, weather: { temp_max: 22 }, items: [] }] }),
  ).toThrow()
})

test('解析条目的无实时地图数据标记,缺省为 false', () => {
  const it = parseItinerary({
    destination: '东京',
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '浅草寺', source: 'model', no_map_data: true },
          { period: 'evening', place: '涩谷', source: 'model' },
        ],
      },
    ],
  })
  expect(it.days[0].items[0].no_map_data).toBe(true)
  expect(it.days[0].items[1].no_map_data).toBe(false)
})

test('解析条目上的现实信息:有来源的和未确认的', () => {
  const it = parseItinerary({
    destination: '成都',
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '成都博物馆',
            source: 'model',
            facts: [
              {
                kind: 'opening_hours',
                text: '周二至周日 9:00-17:00',
                url: 'https://wlt.sc.gov.cn/notice',
                site_name: '四川省文旅厅',
                page_date: '2026-03-31',
                checked_on: '2026-12-07',
                official: true,
              },
              { kind: 'ticket_price', text: '未确认', unconfirmed: true },
            ],
          },
        ],
      },
    ],
  })
  expect(it.days[0].items[0].facts).toEqual([
    {
      kind: 'opening_hours',
      text: '周二至周日 9:00-17:00',
      url: 'https://wlt.sc.gov.cn/notice',
      site_name: '四川省文旅厅',
      page_date: '2026-03-31',
      checked_on: '2026-12-07',
      official: true,
    },
    { kind: 'ticket_price', text: '未确认', unconfirmed: true },
  ])
})

test('没有现实信息的条目没有 facts 字段;畸形的 facts 被拒绝', () => {
  const base = { destination: '成都', days: [{ day: 1, items: [{ period: 'morning', place: 'p', source: 'model' }] }] }
  expect(parseItinerary(base).days[0].items[0].facts).toBeUndefined()
  const bad = { ...base, days: [{ day: 1, items: [{ period: 'morning', place: 'p', source: 'model', facts: [{ kind: 'weather', text: 'x' }] }] }] }
  expect(() => parseItinerary(bad)).toThrow()
})

test('解析现实信息的「数字待核对」标记,没有时不带这个字段', () => {
  const it = parseItinerary({
    destination: '成都',
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: 'p',
            source: 'model',
            facts: [
              { kind: 'ticket_price', text: '80 元', url: 'https://a.com', needs_check: true },
              { kind: 'closure', text: '周一闭馆', url: 'https://a.com' },
            ],
          },
        ],
      },
    ],
  })
  const [flagged, plain] = it.days[0].items[0].facts!
  expect(flagged.needs_check).toBe(true)
  expect('needs_check' in plain).toBe(false)
})

// ---------- 了解更多的链接(links) ----------

const withLinks = (links: unknown) => ({
  ...valid,
  days: [{ ...valid.days[0], items: [{ ...valid.days[0].items[0], links }] }],
})
const linksOf = (raw: unknown) => parseItinerary(raw).days[0].items[0].links

test('解析条目上的链接:标题、地址、来源站点', () => {
  const links = linksOf(
    withLinks([
      { title: '蜀大侠火锅(宽窄巷子店)', url: 'http://dpurl.cn/ilrFzKCz', site: '大众点评' },
      { title: '官网', url: 'https://www.kzxz.com.cn/' },
    ]),
  )
  expect(links).toEqual([
    { title: '蜀大侠火锅(宽窄巷子店)', url: 'http://dpurl.cn/ilrFzKCz', site: '大众点评' },
    { title: '官网', url: 'https://www.kzxz.com.cn/' },
  ])
})

test('链接里不是 http(s) 的地址、没有标题的元素直接丢掉,不让整个行程报错', () => {
  const links = linksOf(
    withLinks([
      { title: '坏的', url: 'javascript:alert(1)' },
      { title: '也坏', url: 'data:text/html,x' },
      { title: '相对路径', url: '/a/b' },
      { url: 'https://example.com/no-title' },
      { title: 123, url: 'https://example.com/x' },
      'not-an-object',
      null,
      { title: '好的', url: 'https://example.com/ok' },
    ]),
  )
  expect(links).toEqual([{ title: '好的', url: 'https://example.com/ok' }])
})

test('链接的 site 不是字符串就忽略;最多保留 3 个;没有有效链接就没有这个字段', () => {
  expect(linksOf(withLinks([{ title: 'a', url: 'https://a.example.com', site: 5 }]))).toEqual([
    { title: 'a', url: 'https://a.example.com' },
  ])
  const five = Array.from({ length: 5 }, (_, i) => ({ title: `t${i}`, url: `https://e.example.com/${i}` }))
  expect(linksOf(withLinks(five))?.map((l) => l.title)).toEqual(['t0', 't1', 't2'])
  expect(linksOf(withLinks([]))).toBeUndefined()
  expect(linksOf(withLinks([{ title: 'x', url: 'javascript:1' }]))).toBeUndefined()
  expect('links' in parseItinerary(withLinks('不是数组')).days[0].items[0]).toBe(false)
  expect('links' in parseItinerary(valid).days[0].items[0]).toBe(false)
})
