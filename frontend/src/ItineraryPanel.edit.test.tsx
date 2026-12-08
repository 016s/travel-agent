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
        {
          period: 'morning',
          place: '宽窄巷子',
          description: '逛老街',
          source: 'model',
          travel: { from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 25 },
        },
        { period: 'afternoon', place: '武侯祠', description: '三国文化', source: 'map' },
        { period: 'evening', place: '九眼桥', description: '', source: 'model' },
      ],
    },
    { day: 2, items: [{ period: 'evening', place: '锦里', description: '夜市', source: 'model' }] },
    { day: 3, items: [] },
  ],
}

const places = (it: Itinerary, day: number) => it.days[day].items.map((i) => i.place)

/** 渲染一个可编辑的面板,返回 onChange 收到的最新行程 */
function setup() {
  const onChange = vi.fn()
  render(<ItineraryPanel itinerary={itinerary} onChange={onChange} />)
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

test('不传 onChange 时是只读的:没有编辑、删除、添加、拖动', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.queryByRole('button', { name: /编辑|删除|添加|拖动/ })).toBeNull()
})

test('可编辑时面板上也没有撤销按钮(撤销靠 Ctrl+Z)', () => {
  setup()
  expect(screen.queryByRole('button', { name: '撤销' })).toBeNull()
})

test('编辑:改地点和描述后保存;原来连向它的路程(挂在前一个条目上)原样保留,但对不上了', async () => {
  const { latest } = setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))
  const place = screen.getByRole('textbox', { name: '地点' })
  await userEvent.clear(place)
  await userEvent.type(place, '杜甫草堂')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  expect(latest().days[0].items[1]).toMatchObject({ place: '杜甫草堂', user_edited: true })
  // 宽窄巷子的路程没被这次编辑动过:内容原样保留(from_place 还写着"武侯祠")
  expect(latest().days[0].items[0].travel).toEqual({ from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 25 })

  const second = render(<ItineraryPanel itinerary={latest()} onChange={vi.fn()} />)
  const kuan = within(second.container).getByText('宽窄巷子').closest('li')!
  expect(within(kuan).getByText(/待更新/)).toBeInTheDocument() // 下一站已经是杜甫草堂,不再是武侯祠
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

test('编辑时的时段只有上午、下午、晚上,没有"自定义…"', async () => {
  setup()
  await userEvent.click(screen.getByRole('button', { name: '编辑 武侯祠' }))

  const options = within(screen.getByRole('combobox', { name: '时段' })).getAllByRole('option')
  expect(options.map((o) => o.textContent)).toEqual(['上午', '下午', '晚上'])
  expect(screen.queryByRole('textbox', { name: '自定义时段' })).toBeNull()
})

test('旧数据里自定义时段的条目:仍显示自己的时段名;编辑保存后变回普通时段、按时段排位', async () => {
  const custom: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '宽窄巷子', description: '', source: 'model' },
          { period: 'afternoon', period_label: '夜宵', place: '烧烤', description: '', source: 'model' },
          { period: 'afternoon', place: '武侯祠', description: '', source: 'model' },
        ],
      },
    ],
  }
  const onChange = vi.fn()
  render(<ItineraryPanel itinerary={custom} onChange={onChange} />)
  expect(within(screen.getByText('烧烤').closest('li')!).getByText('夜宵')).toBeInTheDocument()

  await userEvent.click(screen.getByRole('button', { name: '编辑 烧烤' }))
  expect(screen.getByRole('combobox', { name: '时段' })).toHaveValue('afternoon')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  const saved = onChange.mock.calls.at(-1)![0] as Itinerary
  expect(saved.days[0].items.find((i) => i.place === '烧烤')!.period_label).toBeUndefined()
  expect(places(saved, 0).slice(0, 1)).toEqual(['宽窄巷子'])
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

test('删除条目:删掉中间那个,前一个条目留着的路程原样不动,但现在对不上了', async () => {
  const { latest } = setup()
  await userEvent.click(screen.getByRole('button', { name: '删除 武侯祠' }))
  expect(places(latest(), 0)).toEqual(['宽窄巷子', '九眼桥'])
  expect(latest().days[0].items[0].travel).toEqual({ from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 25 })

  const second = render(<ItineraryPanel itinerary={latest()} onChange={vi.fn()} />)
  const kuan = within(second.container).getByText('宽窄巷子').closest('li')!
  expect(within(kuan).getByText(/待更新/)).toBeInTheDocument() // 下一站已经是九眼桥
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

test('新增条目:时段只有上午、下午、晚上,没有"自定义…"', async () => {
  setup()
  const day2 = screen.getByRole('region', { name: '第 2 天' })
  await userEvent.click(within(day2).getByRole('button', { name: '+ 添加条目' }))

  const options = within(within(day2).getByRole('combobox', { name: '时段' })).getAllByRole('option')
  expect(options.map((o) => o.textContent)).toEqual(['上午', '下午', '晚上'])
  expect(within(day2).queryByRole('textbox', { name: '自定义时段' })).toBeNull()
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

test('按住手柄拖动期间,每个条目上下各有一个感应区,空的一天也有', () => {
  setup()
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(0) // 平时没有
  fireEvent.pointerDown(screen.getByRole('button', { name: '拖动 宽窄巷子' }), { button: 0 })
  // 第 1 天 3 个条目 ×2 + 第 2 天 1 个 ×2 + 第 3 天(空)1 个
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(9)
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(0) // Esc 取消
})

test('同一天内拖到自己时段的范围里:可以排先后', () => {
  const sameDay: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '宽窄巷子', description: '', source: 'model' },
          { period: 'morning', place: '杜甫草堂', description: '', source: 'model' },
          { period: 'afternoon', place: '武侯祠', description: '', source: 'model' },
        ],
      },
      ...itinerary.days.slice(1),
    ],
  }
  const onChange = vi.fn()
  render(<ItineraryPanel itinerary={sameDay} onChange={onChange} />)
  dragTo('拖动 杜甫草堂', { day: 0, gap: 0 })
  expect(places(onChange.mock.calls.at(-1)![0], 0)).toEqual(['杜甫草堂', '宽窄巷子', '武侯祠'])
})

test('同一天内拖到别的时段的范围:光标照常显示,松手后不动', () => {
  const { latest } = setup()
  fireEvent.pointerDown(screen.getByRole('button', { name: '拖动 武侯祠' }), { button: 0, clientX: 5, clientY: 5 })
  // 拖动期间,落点的横线照常显示
  document.elementFromPoint = () => document.querySelector<HTMLElement>('[data-gap-day="0"][data-gap-index="0"]')
  fireEvent.pointerMove(document, { clientX: 50, clientY: 50 })
  expect(document.querySelector('.drop-line-top')).not.toBeNull()
  fireEvent.pointerUp(document)
  expect(latest()).toBe(itinerary) // 下午的武侯祠拖到上午的范围:不动
})

test('九眼桥(晚上)拖到上午、下午之间:不动', () => {
  const { latest } = setup()
  dragTo('拖动 九眼桥', { day: 0, gap: 1 })
  expect(latest()).toBe(itinerary)
})

test('跨天拖到另一天:归并到那天自己的时段范围,时段不变', () => {
  const { latest } = setup()
  dragTo('拖动 武侯祠', { day: 1, gap: 1 }) // 落在晚上的锦里后面
  expect(places(latest(), 0)).toEqual(['宽窄巷子', '九眼桥'])
  expect(places(latest(), 1)).toEqual(['武侯祠', '锦里']) // 下午排在晚上前面
  expect(latest().days[1].items[0].period).toBe('afternoon')
})

test('跨天拖到另一天的空白处(不在任何条目上):也归并到那天自己的时段范围', () => {
  const { latest } = setup()
  fireEvent.pointerDown(screen.getByRole('button', { name: '拖动 武侯祠' }), { button: 0, clientX: 5, clientY: 5 })
  // 指针在第 2 天的区域里,但不在任何感应区上(比如标题旁边、天与天的间隙)
  document.elementFromPoint = () => screen.getByRole('region', { name: '第 2 天' }).querySelector('h4')
  fireEvent.pointerMove(document, { clientX: 50, clientY: 50 })
  fireEvent.pointerUp(document)
  expect(places(latest(), 1)).toEqual(['武侯祠', '锦里'])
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
  expect(places(latest(), 1)).toEqual(['武侯祠', '锦里'])
})

test('只有主键(左键)才能开始拖动', () => {
  setup()
  fireEvent.pointerDown(screen.getByRole('button', { name: '拖动 武侯祠' }), { button: 2 })
  expect(document.querySelectorAll('[data-gap-day]')).toHaveLength(0)
})

test('用户改过的条目显示"用户改过"而不是地图/模型来源;路程对得上就正常显示,对不上就提示待更新', () => {
  const edited: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '杜甫草堂',
            description: '',
            source: 'map',
            user_edited: true,
            travel: { from_place: '杜甫草堂', to_place: '武侯祠', mode: '地铁', minutes: 25 },
          },
          {
            period: 'afternoon',
            place: '武侯祠',
            description: '',
            source: 'map',
            // 这段路程是别的地方留下的,现在对不上(起点不是武侯祠)
            travel: { from_place: '锦里', to_place: '九眼桥', mode: '步行', minutes: 5 },
          },
        ],
      },
    ],
  }
  render(<ItineraryPanel itinerary={edited} />)

  const du = screen.getByText('杜甫草堂').closest('li')!
  expect(within(du).getByText('用户改过')).toBeInTheDocument()
  expect(within(du).queryByText('地图数据')).toBeNull()
  expect(within(du).getByText(/25 分钟/)).toBeInTheDocument() // 路程对得上,正常显示

  const wu = screen.getByText('武侯祠').closest('li')!
  expect(within(wu).getByText('地图数据')).toBeInTheDocument() // 没被改过,来源照旧
  expect(within(wu).getByText(/待更新/)).toBeInTheDocument() // 路程对不上
})

test('unsynced 为真时显示"有未同步的改动",否则不显示', () => {
  const { rerender } = render(<ItineraryPanel itinerary={itinerary} unsynced />)
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  rerender(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.queryByText('有未同步的改动')).toBeNull()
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
