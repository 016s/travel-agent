import { expect, test } from 'vitest'

import type { Itinerary, ItineraryItem } from './itinerary'
import { addItem, clearTravel, displayOrder, moveItem, removeItem, updateItem } from './itineraryEdit'

const item = (over: Partial<ItineraryItem> & { place: string }): ItineraryItem => ({
  period: 'morning',
  description: '',
  source: 'map',
  ...over,
})

/** 第 1 天:上午 A、B,下午 C(A→B 地铁 25 分钟、B→C 步行 10 分钟,C 是最后一站没有路程);第 2 天:上午 D;第 3 天空 */
function sample(): Itinerary {
  return {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          item({ place: 'A', travel: { from_place: 'A', to_place: 'B', mode: '地铁', minutes: 25 } }),
          item({ place: 'B', travel: { from_place: 'B', to_place: 'C', mode: '步行', minutes: 10 } }),
          item({ place: 'C', period: 'afternoon' }),
        ],
      },
      { day: 2, items: [item({ place: 'D' })] },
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

test('旧数据里的自定义时段名只用来显示,排序严格按 period', () => {
  const items = [
    item({ place: '早1' }),
    item({ place: '夜宵', period: 'evening', period_label: '夜宵' }),
    item({ place: '午', period: 'afternoon' }),
    item({ place: '早2', period_label: '早茶' }),
  ]
  expect(displayOrder(items).map((i) => i.place)).toEqual(['早1', '早2', '午', '夜宵'])
})

// ---------- 改条目 ----------

test('改地点:带用户改过标记;已有的路程原样不动(对不对得上由状态函数实时判断)', () => {
  const next = updateItem(sample(), { day: 0, index: 1 }, { place: 'B2' })
  const b = byPlace(next, 'B2')
  expect(b.user_edited).toBe(true)
  expect(b.travel).toEqual({ from_place: 'B', to_place: 'C', mode: '步行', minutes: 10 }) // 起点还写着旧地点 B
  expect(byPlace(next, 'A').travel).toEqual({ from_place: 'A', to_place: 'B', mode: '地铁', minutes: 25 }) // 终点还是旧的 B
})

test('只改描述:带用户改过标记,路程不动', () => {
  const b = byPlace(updateItem(sample(), { day: 0, index: 1 }, { description: '早点去' }), 'B')
  expect(b.user_edited).toBe(true)
  expect(b.travel).toEqual({ from_place: 'B', to_place: 'C', mode: '步行', minutes: 10 })
})

test('内容没变就原样返回,不产生用户改过标记', () => {
  const it = sample()
  expect(updateItem(it, { day: 0, index: 1 }, { place: 'B', description: '', period: 'morning' })).toBe(it)
})

test('用户可以把地点改成空,不做格式校验', () => {
  expect(updateItem(sample(), { day: 0, index: 0 }, { place: '' }).days[0].items[0].place).toBe('')
})

test('改时段:挪到新时段的末尾,当天仍严格按上午→下午→晚上', () => {
  const next = updateItem(sample(), { day: 0, index: 1 }, { period: 'afternoon' }) // B 上午→下午
  expect(places(next, 0)).toEqual(['A', 'C', 'B'])
  expect(byPlace(next, 'B')).toMatchObject({ period: 'afternoon', user_edited: true })
})

test('旧数据里自定义时段的条目被编辑保存后:去掉自定义名,按时段重新排位', () => {
  const legacy = sample()
  legacy.days[0].items = legacy.days[0].items.map((i) => (i.place === 'B' ? { ...i, period_label: '夜宵' } : i))
  const back = updateItem(legacy, { day: 0, index: 1 }, { period: 'morning' })
  expect(byPlace(back, 'B').period_label).toBeUndefined()
  expect(places(back, 0)).toEqual(['A', 'B', 'C'])
  expect(byPlace(back, 'B').user_edited).toBe(true)
})

// ---------- 改路程 ----------

test('填路程:从这个条目到当天下一个条目,锁定为用户手填;不给条目加「用户改过」', () => {
  const next = updateItem(sample(), { day: 0, index: 1 }, { travel: { mode: ' 打车 ', minutes: 12 } }) // B → C
  const b = byPlace(next, 'B')
  expect(b.travel).toEqual({ from_place: 'B', to_place: 'C', mode: '打车', minutes: 12, user_edited: true })
  expect(b.user_edited).toBeUndefined() // 只改了路程,条目内容没动
})

test('只填方式或只填耗时也可以', () => {
  const a = byPlace(updateItem(sample(), { day: 0, index: 0 }, { travel: { mode: '步行', minutes: null } }), 'A')
  expect(a.travel).toEqual({ from_place: 'A', to_place: 'B', mode: '步行', user_edited: true })
  const b = byPlace(updateItem(sample(), { day: 0, index: 0 }, { travel: { mode: '', minutes: 7 } }), 'A')
  expect(b.travel).toEqual({ from_place: 'A', to_place: 'B', minutes: 7, user_edited: true })
})

test('方式和耗时都清空,就是清除这段路程', () => {
  const a = byPlace(updateItem(sample(), { day: 0, index: 0 }, { travel: { mode: '  ', minutes: null } }), 'A')
  expect(a.travel).toBeUndefined()
})

test('当天最后一个条目没有下一站,填路程被忽略', () => {
  const it = sample()
  expect(updateItem(it, { day: 0, index: 2 }, { travel: { mode: '地铁', minutes: 5 } })).toBe(it)
  expect(updateItem(it, { day: 1, index: 0 }, { travel: { mode: '地铁', minutes: 5 } })).toBe(it)
})

test('同时改地点和路程:起点写成新地点,终点是下一个条目', () => {
  const next = updateItem(sample(), { day: 0, index: 0 }, { place: 'A2', travel: { mode: '地铁', minutes: 20 } })
  expect(byPlace(next, 'A2')).toMatchObject({
    user_edited: true,
    travel: { from_place: 'A2', to_place: 'B', mode: '地铁', minutes: 20, user_edited: true },
  })
})

test('同时改时段和路程:按挪动之后的下一个条目算', () => {
  // A 上午→下午:当天变成 B C A,A 排在最后,没有下一站,路程被忽略,原来的路程原样保留
  const moved = updateItem(sample(), { day: 0, index: 0 }, { period: 'afternoon', travel: { mode: '地铁', minutes: 20 } })
  expect(places(moved, 0)).toEqual(['B', 'C', 'A'])
  expect(byPlace(moved, 'A').travel).toEqual({ from_place: 'A', to_place: 'B', mode: '地铁', minutes: 25 })
})

test('路程和原来一模一样,原样返回', () => {
  const once = updateItem(sample(), { day: 0, index: 0 }, { travel: { mode: '打车', minutes: 9 } })
  expect(updateItem(once, { day: 0, index: 0 }, { travel: { mode: '打车', minutes: 9 } })).toBe(once)
})

test('改了没手填过的路程,就变成手填(锁定);只改描述不会把它锁住', () => {
  expect(byPlace(sample(), 'A').travel!.user_edited).toBeUndefined()
  const locked = byPlace(updateItem(sample(), { day: 0, index: 0 }, { travel: { mode: '地铁', minutes: 26 } }), 'A')
  expect(locked.travel!.user_edited).toBe(true)
  const untouched = byPlace(updateItem(sample(), { day: 0, index: 0 }, { description: 'x' }), 'A')
  expect(untouched.travel!.user_edited).toBeUndefined()
})

test('清除路程:只去掉这个条目的路程,不动别的', () => {
  const next = clearTravel(sample(), { day: 0, index: 0 })
  expect(byPlace(next, 'A').travel).toBeUndefined()
  expect(byPlace(next, 'B').travel).toBeDefined()
  expect(byPlace(next, 'A').user_edited).toBeUndefined()
  const it = sample()
  expect(clearTravel(it, { day: 0, index: 2 })).toBe(it) // 本来就没有
  expect(clearTravel(it, { day: 9, index: 0 })).toBe(it)
  expect(clearTravel(it, { day: 0, index: 9 })).toBe(it)
})

// ---------- 删除 ----------

test('删条目:只删这一条;前一站的路程不动(终点对不上了,由状态函数实时判断)', () => {
  const next = removeItem(sample(), { day: 0, index: 1 }) // 删 B,下一个是 C
  expect(places(next, 0)).toEqual(['A', 'C'])
  expect(byPlace(next, 'A').travel).toEqual({ from_place: 'A', to_place: 'B', mode: '地铁', minutes: 25 })
})

test('删不存在的条目原样返回', () => {
  const it = sample()
  expect(removeItem(it, { day: 0, index: 9 })).toBe(it)
  expect(removeItem(it, { day: 9, index: 0 })).toBe(it)
})

// ---------- 新增 ----------

test('新增普通条目:带用户改过标记,来源沿用 model,描述为空,没有路程', () => {
  expect(addItem(sample(), 2, { period: 'evening' }, '宵夜').days[2].items).toEqual([
    { period: 'evening', place: '宵夜', description: '', source: 'model', user_edited: true },
  ])
})

test('新增普通条目插在该时段末尾', () => {
  const next = addItem(sample(), 0, { period: 'morning' }, '早茶') // A B 早茶 C
  expect(places(next, 0)).toEqual(['A', 'B', '早茶', 'C'])
})

test('新增条目只有时段是必需的:地点、描述、路程都可以空', () => {
  const next = addItem(sample(), 2, { period: 'afternoon' }, '')
  expect(next.days[2].items).toEqual([{ period: 'afternoon', place: '', description: '', source: 'model', user_edited: true }])
})

test('新增条目时填路程:到插入之后的下一个条目,手填锁定', () => {
  const next = addItem(sample(), 0, { period: 'morning' }, '早茶', '', { mode: '步行', minutes: 5 }) // A B 早茶 C
  expect(byPlace(next, '早茶').travel).toEqual({ from_place: '早茶', to_place: 'C', mode: '步行', minutes: 5, user_edited: true })
})

test('新增条目会成为当天最后一个时,填的路程被忽略;空路程不产生路程', () => {
  const last = addItem(sample(), 0, { period: 'evening' }, '宵夜', '', { mode: '步行', minutes: 5 })
  expect(byPlace(last, '宵夜').travel).toBeUndefined()
  const empty = addItem(sample(), 0, { period: 'morning' }, '早茶', '', { mode: '', minutes: null })
  expect(byPlace(empty, '早茶').travel).toBeUndefined()
})

test('新增条目不会动前一个条目的路程(它的终点对不上了,由状态函数实时判断)', () => {
  const next = addItem(sample(), 0, { period: 'morning' }, '早茶')
  expect(byPlace(next, 'B').travel).toEqual({ from_place: 'B', to_place: 'C', mode: '步行', minutes: 10 })
})

test('新增条目只能是上午、下午、晚上:插进当天该时段的末尾,当天顺序始终是上午→下午→晚上', () => {
  let it = sample()
  it = addItem(it, 0, { period: 'evening' }, '宵夜')
  it = addItem(it, 0, { period: 'afternoon' }, '茶馆')
  it = addItem(it, 0, { period: 'morning' }, '早茶')
  expect(places(it, 0)).toEqual(['A', 'B', '早茶', 'C', '茶馆', '宵夜'])
  expect(it.days[0].items.every((i) => !i.period_label)).toBe(true)
})

// ---------- 拖动到缝隙 ----------

test('同一天内拖到缝隙:改变顺序;纯移动不算改内容,路程不动', () => {
  const next = moveItem(sample(), { day: 0, index: 1 }, { day: 0, gap: 0 }) // B 拖到最前
  expect(places(next, 0)).toEqual(['B', 'A', 'C'])
  expect(byPlace(next, 'B').user_edited).toBeUndefined()
  expect(byPlace(next, 'B').travel).toEqual({ from_place: 'B', to_place: 'C', mode: '步行', minutes: 10 }) // 现在下一站是 A,对不上
})

test('拖到任意两个条目之间的缝隙(含中间的缝隙)', () => {
  const it = sample()
  it.days[0].items = ['A', 'B', 'C', 'E'].map((p) => item({ place: p }))
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 0, gap: 3 }), 0)).toEqual(['B', 'C', 'A', 'E'])
  expect(places(moveItem(it, { day: 0, index: 3 }, { day: 0, gap: 1 }), 0)).toEqual(['A', 'E', 'B', 'C'])
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 0, gap: 4 }), 0)).toEqual(['B', 'C', 'E', 'A'])
})

test('同一天内:只能在自己的时段范围内排先后,拖到别的时段的范围,松手不动', () => {
  // 显示顺序:M1 M2(上午) P1 P2(下午) E(晚上)
  const it = sample()
  it.days[0].items = [
    item({ place: 'M1' }),
    item({ place: 'M2' }),
    item({ place: 'P1', period: 'afternoon' }),
    item({ place: 'P2', period: 'afternoon' }),
    item({ place: 'E', period: 'evening' }),
  ]
  // 范围内:M2 拖到 M1 前面;P2 拖到 P1 前面
  expect(places(moveItem(it, { day: 0, index: 1 }, { day: 0, gap: 0 }), 0)).toEqual(['M2', 'M1', 'P1', 'P2', 'E'])
  expect(places(moveItem(it, { day: 0, index: 3 }, { day: 0, gap: 2 }), 0)).toEqual(['M1', 'M2', 'P2', 'P1', 'E'])
  // 上午段和下午段交界处的缝隙,两边都算(上午的拖到上午段最后)
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 0, gap: 2 }), 0)).toEqual(['M2', 'M1', 'P1', 'P2', 'E'])
  // 范围外:上午的拖到下午、晚上的范围,下午的拖到上午、晚上的范围,晚上的拖到前面——都原样返回
  expect(moveItem(it, { day: 0, index: 0 }, { day: 0, gap: 3 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 0 }, { day: 0, gap: 5 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 2 }, { day: 0, gap: 0 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 3 }, { day: 0, gap: 5 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 4 }, { day: 0, gap: 0 })).toBe(it)
  expect(moveItem(it, { day: 0, index: 4 }, { day: 0, gap: 3 })).toBe(it)
})

test('拖动从不改变条目的时段', () => {
  const it = sample()
  const next = moveItem(it, { day: 0, index: 1 }, { day: 0, gap: 0 })
  expect(byPlace(next, 'B').period).toBe('morning')
  expect(byPlace(moveItem(it, { day: 0, index: 2 }, { day: 1, gap: 0 }), 'C').period).toBe('afternoon')
})

test('跨天:不管落在那一天的哪个位置,都归并到那一天自己的时段范围里,范围内的位置按落点排', () => {
  // 第 2 天:D1 D2(上午) DP(下午) DE(晚上)
  const it = sample()
  it.days[1].items = [
    item({ place: 'D1' }),
    item({ place: 'D2' }),
    item({ place: 'DP', period: 'afternoon' }),
    item({ place: 'DE', period: 'evening' }),
  ]
  // 上午的 A:落在上午段中间 → 就在那里
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 1 }), 1)).toEqual(['D1', 'A', 'D2', 'DP', 'DE'])
  // 落在最前面 → 上午段最前
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 0 }), 1)).toEqual(['A', 'D1', 'D2', 'DP', 'DE'])
  // 落在下午、晚上的范围里,甚至最后 → 归并到上午段的末尾
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 3 }), 1)).toEqual(['D1', 'D2', 'A', 'DP', 'DE'])
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 4 }), 1)).toEqual(['D1', 'D2', 'A', 'DP', 'DE'])
  // 下午的 C:落在上午范围里 → 归并到下午段最前;落在最后 → 下午段末尾
  expect(places(moveItem(it, { day: 0, index: 2 }, { day: 1, gap: 0 }), 1)).toEqual(['D1', 'D2', 'C', 'DP', 'DE'])
  expect(places(moveItem(it, { day: 0, index: 2 }, { day: 1, gap: 4 }), 1)).toEqual(['D1', 'D2', 'DP', 'C', 'DE'])
})

test('跨天到一个没有同时段条目的日子:放进它该在的位置', () => {
  const it = sample()
  it.days[1].items = [item({ place: 'DE', period: 'evening' })] // 第 2 天只有晚上
  expect(places(moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 1 }), 1)).toEqual(['A', 'DE']) // 上午排在晚上前
  expect(places(moveItem(it, { day: 0, index: 2 }, { day: 1, gap: 1 }), 1)).toEqual(['C', 'DE']) // 下午也是
})

test('跨天拖到另一天的缝隙', () => {
  const next = moveItem(sample(), { day: 0, index: 1 }, { day: 1, gap: 1 }) // B 到 D 后面
  expect(places(next, 0)).toEqual(['A', 'C'])
  expect(places(next, 1)).toEqual(['D', 'B'])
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
  expect(byPlace(next, 'A').travel).toEqual({ from_place: 'A', to_place: 'B', mode: '地铁', minutes: 25 })
})

test('所有操作都不修改入参', () => {
  const it = sample()
  const snapshot = JSON.stringify(it)
  updateItem(it, { day: 0, index: 1 }, { place: 'X', period: 'evening' })
  removeItem(it, { day: 0, index: 0 })
  addItem(it, 0, { period: 'morning' }, 'X', '', { mode: '步行', minutes: 3 })
  updateItem(it, { day: 0, index: 0 }, { travel: { mode: '打车', minutes: 3 } })
  clearTravel(it, { day: 0, index: 0 })
  moveItem(it, { day: 0, index: 0 }, { day: 1, gap: 0 })
  expect(JSON.stringify(it)).toBe(snapshot)
})

test('新增条目可以同时带正文;不带就是空', () => {
  const withBody = addItem(sample(), 2, { period: 'morning' }, '宽窄巷子', '逛老街、喝盖碗茶')
  expect(withBody.days[2].items[0]).toMatchObject({ place: '宽窄巷子', description: '逛老街、喝盖碗茶', user_edited: true })
  const evening = addItem(sample(), 2, { period: 'evening' }, '烧烤', '微辣')
  expect(evening.days[2].items[0]).toMatchObject({ period: 'evening', description: '微辣' })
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

// ---------- 了解更多的链接(links)跟着地点走 ----------

const someLinks = [{ title: '成都博物馆', url: 'http://dpurl.cn/BkFkacMz', site: '大众点评' }]
const withSomeLinks: Itinerary = {
  destination: '成都',
  assumptions: [],
  days: [
    {
      day: 1,
      items: [
        { period: 'morning', place: '成都博物馆', description: '', source: 'model', links: someLinks },
        { period: 'afternoon', place: '武侯祠', description: '', source: 'model' },
      ],
    },
  ],
}

test('改了地点,旧地点的了解更多链接一并去掉(它们说的是别的地方)', () => {
  const out = updateItem(withSomeLinks, { day: 0, index: 0 }, { place: '四川博物院' })
  expect(out.days[0].items[0].place).toBe('四川博物院')
  expect(out.days[0].items[0].links).toBeUndefined()
  expect('links' in out.days[0].items[0]).toBe(false)
})

test('只改描述、时段、路程、顺序,了解更多链接保留;地点没变就不算换地点', () => {
  expect(updateItem(withSomeLinks, { day: 0, index: 0 }, { description: '看文物' }).days[0].items[0].links).toEqual(someLinks)
  expect(updateItem(withSomeLinks, { day: 0, index: 0 }, { period: 'evening' }).days[0].items.find((i) => i.place === '成都博物馆')?.links).toEqual(someLinks)
  expect(
    updateItem(withSomeLinks, { day: 0, index: 0 }, { travel: { mode: '步行', minutes: 10 } }).days[0].items[0].links,
  ).toEqual(someLinks)
  expect(moveItem(withSomeLinks, { day: 0, index: 0 }, { day: 0, gap: 2 }).days[0].items.find((i) => i.place === '成都博物馆')?.links).toEqual(someLinks)
  expect(updateItem(withSomeLinks, { day: 0, index: 0 }, { place: '成都博物馆', description: 'x' }).days[0].items[0].links).toEqual(someLinks)
})

test('新增条目没有了解更多链接;删除别的条目不动它', () => {
  expect('links' in addItem(withSomeLinks, 0, { period: 'evening' }, '夜市').days[0].items[2]).toBe(false)
  expect(removeItem(withSomeLinks, { day: 0, index: 1 }).days[0].items[0].links).toEqual(someLinks)
})
