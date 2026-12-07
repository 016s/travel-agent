import { expect, test } from 'vitest'

import type { Itinerary, ItineraryItem } from './itinerary'
import { addItem, displayOrder, moveItem, removeItem, updateItem } from './itineraryEdit'

const item = (over: Partial<ItineraryItem> & { place: string }): ItineraryItem => ({
  period: 'morning',
  description: '',
  source: 'map',
  ...over,
})

/** 第 1 天:上午 A(无路程)、B(25 分钟)、下午 C(10 分钟);第 2 天:上午 D(15 分钟);第 3 天空 */
function sample(): Itinerary {
  return {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          item({ place: 'A' }),
          item({ place: 'B', transport: '地铁', travel_minutes: 25 }),
          item({ place: 'C', period: 'afternoon', transport: '步行', travel_minutes: 10 }),
        ],
      },
      { day: 2, items: [item({ place: 'D', transport: '打车', travel_minutes: 15 })] },
      { day: 3, items: [] },
    ],
  }
}

const places = (it: Itinerary, day: number) => it.days[day].items.map((i) => i.place)
const byPlace = (it: Itinerary, place: string) =>
  it.days.flatMap((d) => d.items).find((i) => i.place === place)!

// ---------- 显示顺序 ----------

test('普通条目按上午/下午/晚上排序,同一时段内保持原顺序', () => {
  const items = [
    item({ place: '晚', period: 'evening' }),
    item({ place: '早1' }),
    item({ place: '午', period: 'afternoon' }),
    item({ place: '早2' }),
  ]
  expect(displayOrder(items).map((i) => i.place)).toEqual(['早1', '早2', '午', '晚'])
})

test('自定义时段的条目钉在自己的位置上,普通条目填进剩下的位置', () => {
  const items = [
    item({ place: '早1' }),
    item({ place: '夜宵', period_label: '夜宵' }),
    item({ place: '午', period: 'afternoon' }),
    item({ place: '早2' }),
  ]
  // 普通条目排成 早1 早2 午,填进位置 0、2、3;夜宵不动,不会被"吸"到某个时段旁边
  expect(displayOrder(items).map((i) => i.place)).toEqual(['早1', '夜宵', '早2', '午'])
})

// ---------- 改条目 ----------

test('改地点:带用户改过标记,路程数据保留并标待更新', () => {
  const next = updateItem(sample(), { day: 0, index: 1 }, { place: 'B2' })
  const b = byPlace(next, 'B2')
  expect(b.user_edited).toBe(true)
  expect(b.stale).toBe(true)
  expect(b.travel_minutes).toBe(25)
  expect(b.transport).toBe('地铁')
})

test('只改描述:带用户改过标记,但不标待更新', () => {
  const b = byPlace(updateItem(sample(), { day: 0, index: 1 }, { description: '早点去' }), 'B')
  expect(b.user_edited).toBe(true)
  expect(b.stale).toBeUndefined()
})

test('没有路程数据的条目改地点,不标待更新', () => {
  const a = byPlace(updateItem(sample(), { day: 0, index: 0 }, { place: 'A2' }), 'A2')
  expect(a.user_edited).toBe(true)
  expect(a.stale).toBeUndefined()
})

test('内容没变就原样返回,不产生用户改过标记', () => {
  const it = sample()
  expect(updateItem(it, { day: 0, index: 1 }, { place: 'B', description: '', period: 'morning' })).toBe(it)
})

test('用户可以把地点改成空,不做格式校验', () => {
  expect(updateItem(sample(), { day: 0, index: 0 }, { place: '' }).days[0].items[0].place).toBe('')
})

test('改时段:挪到新时段的末尾,上一站变了的条目标待更新', () => {
  const next = updateItem(sample(), { day: 0, index: 1 }, { period: 'afternoon' }) // B 上午→下午
  expect(places(next, 0)).toEqual(['A', 'C', 'B'])
  expect(byPlace(next, 'B')).toMatchObject({ period: 'afternoon', user_edited: true, stale: true })
  expect(byPlace(next, 'C').stale).toBe(true) // 原来排在 B 后面
})

test('改成自定义时段:位置不动,不再参与自动排序', () => {
  const next = updateItem(sample(), { day: 0, index: 1 }, { label: ' 夜宵 ' })
  expect(places(next, 0)).toEqual(['A', 'B', 'C'])
  expect(byPlace(next, 'B')).toMatchObject({ period_label: '夜宵', user_edited: true })
  expect(byPlace(next, 'B').stale).toBeUndefined() // 地点没变,位置没变
})

test('自定义时段改回普通时段:去掉自定义名,按新时段重新排位', () => {
  const custom = updateItem(sample(), { day: 0, index: 1 }, { label: '夜宵' })
  const back = updateItem(custom, { day: 0, index: 1 }, { period: 'morning' })
  expect(byPlace(back, 'B').period_label).toBeUndefined()
  expect(places(back, 0)).toEqual(['A', 'B', 'C'])
  expect(byPlace(back, 'B').user_edited).toBe(true)
})

test('只改自定义时段的名字', () => {
  const custom = updateItem(sample(), { day: 0, index: 1 }, { label: '夜宵' })
  expect(byPlace(updateItem(custom, { day: 0, index: 1 }, { label: '宵夜' }), 'B').period_label).toBe('宵夜')
  expect(updateItem(custom, { day: 0, index: 1 }, { label: '夜宵' })).toBe(custom) // 名字没变
})

test('自定义时段名是空白时忽略这次修改', () => {
  const it = sample()
  expect(updateItem(it, { day: 0, index: 1 }, { label: '   ' })).toBe(it)
})

// ---------- 删除 ----------

test('删条目:后面一站的上一站变了,标待更新;没有路程数据的不标', () => {
  const next = removeItem(sample(), { day: 0, index: 1 }) // 删 B,下一个是 C
  expect(places(next, 0)).toEqual(['A', 'C'])
  expect(byPlace(next, 'C').stale).toBe(true)
  expect(byPlace(next, 'A').stale).toBeUndefined()
  const last = removeItem(sample(), { day: 0, index: 2 }) // 删最后一个,没有后继
  expect(places(last, 0)).toEqual(['A', 'B'])
  expect(byPlace(last, 'B').stale).toBeUndefined()
})

test('删不存在的条目原样返回', () => {
  const it = sample()
  expect(removeItem(it, { day: 0, index: 9 })).toBe(it)
  expect(removeItem(it, { day: 9, index: 0 })).toBe(it)
})

// ---------- 新增 ----------

test('新增普通条目:带用户改过标记,来源沿用 model,描述为空', () => {
  expect(addItem(sample(), 2, { period: 'evening' }, '宵夜').days[2].items).toEqual([
    { period: 'evening', place: '宵夜', description: '', source: 'model', user_edited: true },
  ])
})

test('新增普通条目插在该时段末尾,排在它后面的条目标待更新', () => {
  const next = addItem(sample(), 0, { period: 'morning' }, '早茶') // A B 早茶 C
  expect(places(next, 0)).toEqual(['A', 'B', '早茶', 'C'])
  expect(byPlace(next, 'C').stale).toBe(true)
  expect(byPlace(next, 'B').stale).toBeUndefined()
})

test('新增自定义时段的条目:放到当天最后,带自定义名,兼容用的时段取前面最近的普通条目', () => {
  const next = addItem(sample(), 0, { label: ' 夜宵 ' }, '烧烤')
  const added = next.days[0].items.at(-1)!
  expect(added).toMatchObject({ place: '烧烤', period_label: '夜宵', period: 'afternoon', user_edited: true })
  expect(addItem(sample(), 2, { label: '早起' }, 'x').days[2].items[0].period).toBe('morning') // 空天:默认上午
})

test('新增普通条目不会把自定义条目拉到身边:自定义条目和它两侧的相对位置不变', () => {
  const it = sample()
  it.days[0].items = [
    item({ place: 'A' }),
    item({ place: 'X', period_label: '自定义' }),
    item({ place: 'C', period: 'afternoon' }),
  ]
  const next = addItem(it, 0, { period: 'morning' }, '早茶')
  expect(places(next, 0)).toEqual(['A', '早茶', 'X', 'C'])
  expect(displayOrder(next.days[0].items).map((i) => i.place)).toEqual(['A', '早茶', 'X', 'C'])
})

// ---------- 拖动到缝隙 ----------

test('同一天内拖到缝隙:改变顺序,被拖的和受影响的条目标待更新', () => {
  const next = moveItem(sample(), { day: 0, index: 1 }, { day: 0, gap: 0 }) // B 拖到最前
  expect(places(next, 0)).toEqual(['B', 'A', 'C'])
  expect(byPlace(next, 'B').stale).toBe(true) // 被拖的
  expect(byPlace(next, 'C').stale).toBe(true) // 原位置后面的
  expect(byPlace(next, 'A').stale).toBeUndefined() // 没有路程数据
  expect(byPlace(next, 'B').user_edited).toBeUndefined() // 纯移动不算改内容
})

test('拖到任意两个条目之间的缝隙(含中间的缝隙)', () => {
  const it = sample()
  it.days[0].items = ['A', 'B', 'C', 'E'].map((p) => item({ place: p }))
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 0, gap: 3 }), 0)).toEqual(['B', 'C', 'A', 'E'])
  expect(places(moveItem(it, { day: 0, index: 3 }, { day: 0, gap: 1 }), 0)).toEqual(['A', 'E', 'B', 'C'])
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 0, gap: 4 }), 0)).toEqual(['B', 'C', 'E', 'A'])
})

test('普通条目的时段被限制在缝隙两侧之间,保持自动排序', () => {
  // 下午的 C 拖到最前面:前面没有条目,后面是上午的 A,所以只能是上午
  const toTop = moveItem(sample(), { day: 0, index: 2 }, { day: 0, gap: 0 })
  expect(places(toTop, 0)).toEqual(['C', 'A', 'B'])
  expect(byPlace(toTop, 'C').period).toBe('morning')
  // 上午的 A 拖到最后:前面最近的是下午的 C,所以变成下午
  const toEnd = moveItem(sample(), { day: 0, index: 0 }, { day: 0, gap: 3 })
  expect(places(toEnd, 0)).toEqual(['B', 'C', 'A'])
  expect(byPlace(toEnd, 'A').period).toBe('afternoon')
})

test('自己的时段落在缝隙允许的范围里就保持不变', () => {
  // 显示顺序:M1(上午) P1(下午) P2(下午) E(晚上)。缝隙 1 夹在 M1 和 P1 之间,允许上午或下午
  const it = sample()
  it.days[0].items = [
    item({ place: 'M1' }),
    item({ place: 'P1', period: 'afternoon' }),
    item({ place: 'P2', period: 'afternoon' }),
    item({ place: 'E', period: 'evening' }),
  ]
  const kept = moveItem(it, { day: 0, index: 2 }, { day: 0, gap: 1 }) // P2(下午)在范围内,不变
  expect(places(kept, 0)).toEqual(['M1', 'P2', 'P1', 'E'])
  expect(byPlace(kept, 'P2').period).toBe('afternoon')
  const clamped = moveItem(it, { day: 0, index: 3 }, { day: 0, gap: 1 }) // E(晚上)超出范围,夹成下午
  expect(places(clamped, 0)).toEqual(['M1', 'E', 'P1', 'P2'])
  expect(byPlace(clamped, 'E').period).toBe('afternoon')
})

test('自定义条目拖到哪就在哪,不受时段限制', () => {
  const it = sample()
  it.days[0].items = [
    item({ place: 'A' }),
    item({ place: 'X', period: 'evening', period_label: '夜宵' }),
    item({ place: 'C', period: 'afternoon' }),
  ]
  const next = moveItem(it, { day: 0, index: 1 }, { day: 0, gap: 0 })
  expect(places(next, 0)).toEqual(['X', 'A', 'C'])
  expect(byPlace(next, 'X')).toMatchObject({ period: 'evening', period_label: '夜宵' }) // 没被夹取
  // 显示顺序也不会把它挪走
  expect(displayOrder(next.days[0].items).map((i) => i.place)).toEqual(['X', 'A', 'C'])
})

test('跨天拖到另一天的缝隙', () => {
  const next = moveItem(sample(), { day: 0, index: 1 }, { day: 1, gap: 1 }) // B 到 D 后面
  expect(places(next, 0)).toEqual(['A', 'C'])
  expect(places(next, 1)).toEqual(['D', 'B'])
  expect(byPlace(next, 'C').stale).toBe(true) // 原来那天 B 后面的
  expect(byPlace(next, 'B').stale).toBe(true)
})

test('拖到空的一天', () => {
  const next = moveItem(sample(), { day: 0, index: 0 }, { day: 2, gap: 0 })
  expect(places(next, 0)).toEqual(['B', 'C'])
  expect(places(next, 2)).toEqual(['A'])
})

test('放回自己上面或下面的缝隙是空操作', () => {
  const it = sample()
  expect(moveItem(it, { day: 0, index: 1 }, { day: 0, gap: 1 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 1 }, { day: 0, gap: 2 })).toBe(it)
})

test('目标不存在时原样返回', () => {
  const it = sample()
  expect(moveItem(it, { day: 0, index: 0 }, { day: 7, gap: 0 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 9 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 0 }, { day: 1, gap: -1 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 9 }, { day: 1, gap: 0 })).toBe(it)
})

test('编辑保留天气和其他天的条目', () => {
  const it = sample()
  it.days[0].weather = { summary: '晴' }
  const next = moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 0 })
  expect(next.days[0].weather).toEqual({ summary: '晴' })
  expect(byPlace(next, 'D').travel_minutes).toBe(15)
})

test('所有操作都不修改入参', () => {
  const it = sample()
  const snapshot = JSON.stringify(it)
  updateItem(it, { day: 0, index: 1 }, { place: 'X', period: 'evening' })
  removeItem(it, { day: 0, index: 0 })
  addItem(it, 0, { label: 'x' }, 'X')
  addItem(it, 0, { period: 'morning' }, 'X')
  moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 0 })
  expect(JSON.stringify(it)).toBe(snapshot)
})

test('新增条目可以同时带正文;不带就是空', () => {
  const withBody = addItem(sample(), 2, { period: 'morning' }, '宽窄巷子', '逛老街、喝盖碗茶')
  expect(withBody.days[2].items[0]).toMatchObject({ place: '宽窄巷子', description: '逛老街、喝盖碗茶', user_edited: true })
  const custom = addItem(sample(), 2, { label: '夜宵' }, '烧烤', '微辣')
  expect(custom.days[2].items[0]).toMatchObject({ period_label: '夜宵', description: '微辣' })
  expect(addItem(sample(), 2, { period: 'morning' }, 'x').days[2].items[0].description).toBe('')
})

// ---------- 现实信息(facts)跟着地点走 ----------

const sourcedFacts = [
  { kind: 'opening_hours' as const, text: '9:00-17:00', url: 'https://wlt.sc.gov.cn/n', checked_on: '2026-12-07', official: true },
]
const withSourcedFacts: Itinerary = {
  destination: '成都',
  assumptions: [],
  days: [
    {
      day: 1,
      items: [
        { period: 'morning', place: '成都博物馆', description: '', source: 'model', facts: sourcedFacts },
        { period: 'afternoon', place: '武侯祠', description: '', source: 'model' },
      ],
    },
  ],
}

test('改了地点,旧地点的开放时间、门票、闭馆信息和来源一并去掉(它们说的是别的地方)', () => {
  const out = updateItem(withSourcedFacts, { day: 0, index: 0 }, { place: '四川博物院' })
  expect(out.days[0].items[0].place).toBe('四川博物院')
  expect(out.days[0].items[0].facts).toBeUndefined()
})

test('只改描述、时段、顺序,现实信息保留', () => {
  expect(updateItem(withSourcedFacts, { day: 0, index: 0 }, { description: '看文物' }).days[0].items[0].facts).toEqual(sourcedFacts)
  expect(updateItem(withSourcedFacts, { day: 0, index: 0 }, { period: 'evening' }).days[0].items.find((i) => i.place === '成都博物馆')?.facts).toEqual(sourcedFacts)
  expect(moveItem(withSourcedFacts, { day: 0, index: 0 }, { day: 0, gap: 2 }).days[0].items.find((i) => i.place === '成都博物馆')?.facts).toEqual(sourcedFacts)
})

test('地点只是多了空格,不算换了地点', () => {
  const out = updateItem(withSourcedFacts, { day: 0, index: 0 }, { place: '成都博物馆', description: 'x' })
  expect(out.days[0].items[0].facts).toEqual(sourcedFacts)
})
