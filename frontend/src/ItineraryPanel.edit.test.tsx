import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'

import ItineraryPanel from './ItineraryPanel'
import type { Itinerary } from './itinerary'

afterEach(() => {
  vi.restoreAllMocks()
  // jsdom 没有 elementFromPoint,拖动测试里补的桩要清掉
  delete (document as { elementFromPoint?: unknown }).elementFromPoint
})

const itinerary: Itinerary = {
  destination: '成都',
  assumptions: [],
  days: [
    {
      day: 1,
      items: [
        { period: 'morning', place: '宽窄巷子', description: '逛老街', source: 'model' },
        { period: 'afternoon', place: '武侯祠', description: '三国文化', source: 'map', transport: '地铁', travel_minutes: 25 },
        { period: 'evening', place: '九眼桥', description: '', source: 'model' },
      ],
    },
    { day: 2, items: [{ period: 'evening', place: '锦里', description: '夜市', source: 'model' }] },
    { day: 3, items: [] },
  ],
}

const places = (it: Itinerary, day: number) => it.days[day].items.map((i) => i.place)

/** 渲染一个可编辑的面板,返回 onChange 收到的最新行程 */
function setup(props: { onUndo?: () => void } = {}) {
  const onChange = vi.fn()
  render(<ItineraryPanel itinerary={itinerary} onChange={onChange} {...props} />)
  const latest = () => onChange.mock.calls.at(-1)![0] as Itinerary
  return { onChange, latest }
}

/** 模拟拖动:在手柄上按下,移到指定的感应区上方,松开。zone 是感应区所属的 (天下标, 缝隙下标)。 */
function dragTo(handleName: string, zone: { day: number; gap: number } | null) {
  fireEvent.pointerDown(screen.getByRole('button', { name: handleName }), { button: 0, clientX: 5, clientY: 5 })
  const el = zone
    ? document.querySelector<HTMLElement>(`[data-gap-day="${zone.day}"][data-gap-index="${zone.gap}"]`)
    : null
  document.elementFromPoint = () => el
  fireEvent.pointerMove(document, { clientX: 50, clientY: 50 })
  fireEvent.pointerUp(document)
}

test('不传 onChange 时是只读的:没有编辑、删除、添加、拖动、撤销', () => {
  render(<ItineraryPanel itinerary={itinerary} onUndo={undefined} />)
  expect(screen.queryByRole('button', { name: /编辑|删除|添加|拖动|撤销/ })).toBeNull()
})

test('撤销按钮:传了 onUndo 才出现,点击调用它', async () => {
  const onUndo = vi.fn()
  setup({ onUndo })
  await userEvent.click(screen.getByRole('button', { name: '撤销' }))
  expect(onUndo).toHaveBeenCalledOnce()
})

test('编辑:改地点和描述后保存,交给上层的行程带用户改过和待更新标记', async () => {
  const { latest } = setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  const place = screen.getByRole('textbox', { name: '地点' })
  await userEvent.clear(place)
  await userEvent.type(place, '杜甫草堂')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  expect(latest().days[0].items[1]).toMatchObject({
    place: '杜甫草堂',
    user_edited: true,
    stale: true,
    travel_minutes: 25,
  })
})

test('编辑时可以改成别的时段,条目挪到新时段里', async () => {
  const { latest } = setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 宽窄巷子' }))
  expect(screen.getByRole('combobox', { name: '时段' })).toHaveValue('morning')
  await userEvent.selectOptions(screen.getByRole('combobox', { name: '时段' }), 'afternoon')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  expect(places(latest(), 0)).toEqual(['武侯祠', '宽窄巷子', '九眼桥'])
  expect(latest().days[0].items[1]).toMatchObject({ period: 'afternoon', user_edited: true })
})

test('编辑时可以选"自定义…"并输入时段名,条目位置不变;名字不能为空', async () => {
  const { latest } = setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  await userEvent.selectOptions(screen.getByRole('combobox', { name: '时段' }), 'custom')
  expect(screen.getByRole('button', { name: '保存' })).toBeDisabled() // 自定义名还没写
  await userEvent.type(screen.getByRole('textbox', { name: '自定义时段' }), '午后茶歇')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  expect(places(latest(), 0)).toEqual(['宽窄巷子', '武侯祠', '九眼桥'])
  expect(latest().days[0].items[1]).toMatchObject({ period_label: '午后茶歇', user_edited: true })
})

test('自定义时段的条目显示自己的时段名,编辑时下拉里选中"自定义…"', async () => {
  const custom: Itinerary = {
    ...itinerary,
    days: [{ day: 1, items: [{ period: 'morning', period_label: '夜宵', place: '烧烤', description: '', source: 'model' }] }],
  }
  render(<ItineraryPanel itinerary={custom} onChange={vi.fn()} />)
  expect(within(screen.getByText('烧烤').closest('li')!).getByText('夜宵')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: '编辑 烧烤' }))
  expect(screen.getByRole('combobox', { name: '时段' })).toHaveValue('custom')
  expect(screen.getByRole('textbox', { name: '自定义时段' })).toHaveValue('夜宵')
})

test('取消或按 Esc 不改动', async () => {
  const { onChange } = setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  await userEvent.type(screen.getByRole('textbox', { name: '地点' }), '改')
  await userEvent.click(screen.getByRole('button', { name: '取消' }))
  expect(screen.queryByRole('textbox', { name: '地点' })).toBeNull()

  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  await userEvent.type(screen.getByRole('textbox', { name: '地点' }), '改{Escape}')
  expect(screen.queryByRole('textbox', { name: '地点' })).toBeNull()
  expect(onChange).not.toHaveBeenCalled()
})

test('地点被清空时不能保存(想去掉条目请用删除)', async () => {
  const { onChange } = setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  await userEvent.clear(screen.getByRole('textbox', { name: '地点' }))
  expect(screen.getByRole('button', { name: '保存' })).toBeDisabled()
  expect(onChange).not.toHaveBeenCalled()
})

test('行程被外部换掉后,正在进行的编辑会关闭(下标可能已经指向别的条目)', async () => {
  const { rerender } = render(<ItineraryPanel itinerary={itinerary} onChange={vi.fn()} />)
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  expect(screen.getByRole('textbox', { name: '地点' })).toBeInTheDocument()
  rerender(<ItineraryPanel itinerary={{ ...itinerary }} onChange={vi.fn()} />)
  expect(screen.queryByRole('textbox', { name: '地点' })).toBeNull()
})

test('删除条目', async () => {
  const { latest } = setup()
  await userEvent.click(screen.getByRole('button', { name: '删除 宽窄巷子' }))
  expect(places(latest(), 0)).toEqual(['武侯祠', '九眼桥'])
  expect(latest().days[0].items[0].stale).toBe(true) // 它的上一站变了
})

test('新增条目:选时段、写地点', async () => {
  const { latest } = setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.selectOptions(within(day2).getByRole('combobox', { name: '时段' }), 'afternoon')
  await userEvent.type(within(day2).getByRole('textbox', { name: '地点' }), '人民公园')
  await userEvent.click(within(day2).getByRole('button', { name: '添加' }))

  expect(places(latest(), 1)).toEqual(['人民公园', '锦里']) // 下午排在晚上前面
  expect(latest().days[1].items[0]).toMatchObject({ period: 'afternoon', user_edited: true })
})

test('新增条目:选"自定义…"自己输入时段名,放在当天最后', async () => {
  const { latest } = setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.selectOptions(within(day2).getByRole('combobox', { name: '时段' }), 'custom')
  const add = within(day2).getByRole('button', { name: '添加' })
  await userEvent.type(within(day2).getByRole('textbox', { name: '地点' }), '烧烤')
  expect(add).toBeDisabled() // 自定义时段名没写
  await userEvent.type(within(day2).getByRole('textbox', { name: '自定义时段' }), '夜宵')
  await userEvent.click(add)

  expect(latest().days[1].items.at(-1)).toMatchObject({ place: '烧烤', period_label: '夜宵', user_edited: true })
})

test('新增条目:选好时段就能添加,标题和正文都可以先空着', async () => {
  const { latest } = setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  expect(within(day2).getByRole('button', { name: '添加' })).toBeEnabled() // 默认就选着上午
  await userEvent.selectOptions(within(day2).getByRole('combobox', { name: '时段' }), 'afternoon')
  await userEvent.click(within(day2).getByRole('button', { name: '添加' }))

  expect(latest().days[1].items[0]).toMatchObject({
    period: 'afternoon',
    place: '',
    description: '',
    user_edited: true,
  })
})

test('空标题的条目显示"未填写标题",看得出这是个条目', async () => {
  const { latest } = setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.click(within(day2).getByRole('button', { name: '添加' }))

  render(<ItineraryPanel itinerary={latest()} onChange={vi.fn()} />)
  expect(screen.getByText('未填写标题')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '删除 未命名条目' })).toBeInTheDocument()
})

test('新增条目选了"自定义…"但没写时段名时不能添加;写了就可以,标题照样可以空', async () => {
  const { latest } = setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.selectOptions(within(day2).getByRole('combobox', { name: '时段' }), 'custom')
  const add = within(day2).getByRole('button', { name: '添加' })
  expect(add).toBeDisabled()
  await userEvent.type(within(day2).getByRole('textbox', { name: '自定义时段' }), '夜宵')
  expect(add).toBeEnabled()
  await userEvent.click(add)

  expect(latest().days[1].items.at(-1)).toMatchObject({ place: '', period_label: '夜宵' })
})

test('保存和添加是醒目的主按钮,取消是普通按钮', async () => {
  setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  expect(screen.getByRole('button', { name: '保存' })).toHaveClass('btn', 'btn-primary')
  expect(screen.getByRole('button', { name: '取消' })).toHaveClass('btn')
  expect(screen.getByRole('button', { name: '取消' })).not.toHaveClass('btn-primary')
})

// ---------- 拖动 ----------

test('按住手柄拖动期间,每个条目上下各有一个感应区,空的一天也有', () => {
  setup()
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(0) // 平时没有
  fireEvent.pointerDown(screen.getByRole('button', { name: '拖动 宽窄巷子' }), { button: 0 })
  // 第 1 天 3 个条目 ×2 + 第 2 天 1 个 ×2 + 第 3 天(空)1 个
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(9)
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(0) // Esc 取消
})

test('拖到任意两个条目之间的缝隙:武侯祠拖到宽窄巷子前面', () => {
  const { latest } = setup()
  dragTo('拖动 武侯祠', { day: 0, gap: 0 })
  expect(places(latest(), 0)).toEqual(['武侯祠', '宽窄巷子', '九眼桥'])
  // 前面没有条目,后面是上午的宽窄巷子,所以武侯祠只能是上午
  expect(latest().days[0].items[0].period).toBe('morning')
})

test('拖到中间的缝隙:九眼桥拖到宽窄巷子和武侯祠之间', () => {
  const { latest } = setup()
  dragTo('拖动 九眼桥', { day: 0, gap: 1 })
  expect(places(latest(), 0)).toEqual(['宽窄巷子', '九眼桥', '武侯祠'])
  // 夹在上午和下午之间,晚上放不进去,夹成下午
  expect(latest().days[0].items[1].period).toBe('afternoon')
})

test('跨天拖到另一天的缝隙', () => {
  const { latest } = setup()
  dragTo('拖动 武侯祠', { day: 1, gap: 1 })
  expect(places(latest(), 0)).toEqual(['宽窄巷子', '九眼桥'])
  expect(places(latest(), 1)).toEqual(['锦里', '武侯祠'])
})

test('拖到空的一天', () => {
  const { latest } = setup()
  dragTo('拖动 宽窄巷子', { day: 2, gap: 0 })
  expect(places(latest(), 2)).toEqual(['宽窄巷子'])
})

test('松开时指针不在任何感应区上,不产生改动', () => {
  const { onChange } = setup()
  dragTo('拖动 武侯祠', null)
  expect(onChange).not.toHaveBeenCalled()
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(0) // 拖动已结束
})

test('放回自己所在的位置不产生改动内容', () => {
  const { latest } = setup()
  dragTo('拖动 武侯祠', { day: 0, gap: 1 }) // 自己上面的缝隙
  expect(latest()).toBe(itinerary)
})

test('拖动中滚动页面(滚轮)后,按指针下面新出现的感应区计算落点', () => {
  const { latest } = setup()
  fireEvent.pointerDown(screen.getByRole('button', { name: '拖动 武侯祠' }), { button: 0, clientX: 5, clientY: 5 })
  const first = document.querySelector<HTMLElement>('[data-gap-day="0"][data-gap-index="0"]')
  const last = document.querySelector<HTMLElement>('[data-gap-day="1"][data-gap-index="1"]')
  document.elementFromPoint = () => first
  fireEvent.pointerMove(document, { clientX: 50, clientY: 50 })
  document.elementFromPoint = () => last // 滚动后,同一个屏幕位置下面换成了别的感应区
  fireEvent.scroll(document.body)
  fireEvent.pointerUp(document)
  expect(places(latest(), 1)).toEqual(['锦里', '武侯祠'])
})

test('只有主键(左键)才能开始拖动', () => {
  setup()
  fireEvent.pointerDown(screen.getByRole('button', { name: '拖动 武侯祠' }), { button: 2 })
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(0)
})

test('用户改过的条目显示"用户改过"而不是地图/模型来源,待更新单独标出', () => {
  const edited: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '杜甫草堂', description: '', source: 'map', user_edited: true, stale: true, travel_minutes: 25 },
          { period: 'afternoon', place: '武侯祠', description: '', source: 'map', stale: true, travel_minutes: 5 },
        ],
      },
    ],
  }
  render(<ItineraryPanel itinerary={edited} />)

  const du = screen.getByText('杜甫草堂').closest('li')!
  expect(within(du).getByText('用户改过')).toBeInTheDocument()
  expect(within(du).getByText('待更新')).toBeInTheDocument()
  expect(within(du).queryByText('地图数据')).toBeNull()
  expect(within(du).getByText(/25 分钟/)).toBeInTheDocument() // 路程数据没有被删

  const wu = screen.getByText('武侯祠').closest('li')!
  expect(within(wu).getByText('地图数据')).toBeInTheDocument() // 没被改过,来源照旧
  expect(within(wu).getByText('待更新')).toBeInTheDocument()
})

test('unsynced 为真时显示"有未同步的改动",否则不显示', () => {
  const { rerender } = render(<ItineraryPanel itinerary={itinerary} unsynced />)
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  rerender(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.queryByText('有未同步的改动')).toBeNull()
})

test('选了"自定义…"后,时段名输入框是空的、已获得焦点,可以直接输入', async () => {
  setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  await userEvent.selectOptions(screen.getByRole('combobox', { name: '时段' }), 'custom')
  const label = screen.getByRole('textbox', { name: '自定义时段' })
  expect(label).toHaveValue('')
  expect(label).toHaveFocus()
  await userEvent.keyboard('茶歇')
  expect(label).toHaveValue('茶歇')
  expect(screen.getByRole('button', { name: '保存' })).toBeEnabled()
})

test('新增条目有标题和正文两个空,框里有引导文字', async () => {
  setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  expect(within(day2).getByRole('textbox', { name: '地点' })).toHaveAttribute('placeholder', expect.stringContaining('标题'))
  expect(within(day2).getByRole('textbox', { name: '描述' })).toHaveAttribute('placeholder', expect.stringContaining('正文'))
})

test('新增条目时一次写好标题和正文,不用建好再回头编辑', async () => {
  const { latest } = setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.type(within(day2).getByRole('textbox', { name: '地点' }), '人民公园')
  await userEvent.type(within(day2).getByRole('textbox', { name: '描述' }), '  喝茶、看相亲角  ')
  await userEvent.click(within(day2).getByRole('button', { name: '添加' }))

  expect(latest().days[1].items.find((i) => i.place === '人民公园')).toMatchObject({
    description: '喝茶、看相亲角', // 首尾空白去掉
    user_edited: true,
  })
})

test('只写标题不写正文也能添加,正文为空', async () => {
  const { latest } = setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.type(within(day2).getByRole('textbox', { name: '地点' }), '人民公园')
  await userEvent.click(within(day2).getByRole('button', { name: '添加' }))
  expect(latest().days[1].items.find((i) => i.place === '人民公园')!.description).toBe('')
})

test('取消新增后再打开,标题和正文都是空的', async () => {
  setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.type(within(day2).getByRole('textbox', { name: '地点' }), '残留')
  await userEvent.type(within(day2).getByRole('textbox', { name: '描述' }), '残留正文')
  await userEvent.click(within(day2).getByRole('button', { name: '取消' }))
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))
  expect(within(day2).getByRole('textbox', { name: '地点' })).toHaveValue('')
  expect(within(day2).getByRole('textbox', { name: '描述' })).toHaveValue('')
})

test('"编辑""删除"是小号按钮', () => {
  setup()
  expect(screen.getByRole('button', { name: '编辑 武侯祠' })).toHaveClass('btn-sm')
  expect(screen.getByRole('button', { name: '删除 武侯祠' })).toHaveClass('btn-sm')
})
