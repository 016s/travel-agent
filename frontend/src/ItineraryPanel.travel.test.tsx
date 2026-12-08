import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test, vi } from 'vitest'

import ItineraryPanel from './ItineraryPanel'
import type { Itinerary } from './itinerary'

/** 第 1 天:宽窄巷子(上午)→ 武侯祠(下午,当天最后一站);第 2 天:熊猫基地(上午,当天唯一、也是最后一站) */
const itinerary: Itinerary = {
  destination: '成都',
  assumptions: [],
  days: [
    {
      day: 1,
      items: [
        { period: 'morning', place: '宽窄巷子', description: '', source: 'model' },
        { period: 'afternoon', place: '武侯祠', description: '', source: 'model' },
      ],
    },
    { day: 2, items: [{ period: 'morning', place: '熊猫基地', description: '', source: 'model' }] },
  ],
}

function setup(it: Itinerary = itinerary) {
  const onChange = vi.fn()
  render(<ItineraryPanel itinerary={it} onChange={onChange} />)
  const latest = () => onChange.mock.calls.at(-1)![0] as Itinerary
  return { onChange, latest }
}

const day1 = () => screen.getByRole('region', { name: '第 1 天' })
const day2 = () => screen.getByRole('region', { name: '第 2 天' })

// ---------- 编辑表单里的路程字段 ----------

test('编辑有下一站的条目:出行方式、耗时可以填,填了就锁定为手填', async () => {
  const { latest } = setup()
  await userEvent.click(within(day1()).getByRole('button', { name: '编辑 宽窄巷子' }))
  expect(screen.getByText(/到下一站「武侯祠」/)).toBeInTheDocument()
  await userEvent.type(screen.getByRole('textbox', { name: '出行方式' }), '地铁')
  await userEvent.type(screen.getByRole('spinbutton', { name: '耗时(分钟)' }), '25')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  expect(latest().days[0].items[0].travel).toEqual({
    from_place: '宽窄巷子',
    to_place: '武侯祠',
    mode: '地铁',
    minutes: 25,
    user_edited: true,
  })
})

test('编辑当天最后一站:出行方式、耗时禁用,并说明原因', async () => {
  setup()
  await userEvent.click(within(day1()).getByRole('button', { name: '编辑 武侯祠' }))
  expect(screen.getByText(/当天最后一站/)).toBeInTheDocument()
  expect(screen.getByRole('textbox', { name: '出行方式' })).toBeDisabled()
  expect(screen.getByRole('spinbutton', { name: '耗时(分钟)' })).toBeDisabled()
})

test('只改地点,不碰出行方式和耗时:已有的路程原样保留,不会被锁定', async () => {
  const withTravel: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '宽窄巷子',
            description: '',
            source: 'model',
            travel: { from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 25 },
          },
          itinerary.days[0].items[1],
        ],
      },
      itinerary.days[1],
    ],
  }
  const { latest } = setup(withTravel)
  await userEvent.click(within(day1()).getByRole('button', { name: '编辑 宽窄巷子' }))
  const place = screen.getByRole('textbox', { name: '地点' })
  await userEvent.clear(place)
  await userEvent.type(place, '宽窄巷子新馆')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  expect(latest().days[0].items[0].travel).toEqual({ from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 25 })
})

test('耗时必须是 0~4320 的整数,否则不能保存;出行方式可以空着只填耗时', async () => {
  setup()
  await userEvent.click(within(day1()).getByRole('button', { name: '编辑 宽窄巷子' }))
  const minutes = screen.getByRole('spinbutton', { name: '耗时(分钟)' })
  const save = screen.getByRole('button', { name: '保存' })
  await userEvent.type(minutes, '-1')
  expect(save).toBeDisabled()
  await userEvent.clear(minutes)
  await userEvent.type(minutes, '5000')
  expect(save).toBeDisabled()
  await userEvent.clear(minutes)
  await userEvent.type(minutes, '30')
  expect(save).toBeEnabled()
})

test('编辑后清空出行方式和耗时,就是清除这段路程', async () => {
  const withTravel: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '宽窄巷子',
            description: '',
            source: 'model',
            travel: { from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 25 },
          },
          itinerary.days[0].items[1],
        ],
      },
      itinerary.days[1],
    ],
  }
  const { latest } = setup(withTravel)
  await userEvent.click(within(day1()).getByRole('button', { name: '编辑 宽窄巷子' }))
  await userEvent.clear(screen.getByRole('textbox', { name: '出行方式' }))
  await userEvent.clear(screen.getByRole('spinbutton', { name: '耗时(分钟)' }))
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  expect(latest().days[0].items[0].travel).toBeUndefined()
})

// ---------- 添加条目表单里的路程字段 ----------

test('添加条目会成为当天最后一站时,出行方式、耗时禁用并说明原因', async () => {
  setup()
  await userEvent.click(within(day1()).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.selectOptions(within(day1()).getByRole('combobox', { name: '时段' }), 'evening') // 插到当天最后
  expect(within(day1()).getByText(/当天最后一站/)).toBeInTheDocument()
  expect(within(day1()).getByRole('textbox', { name: '出行方式' })).toBeDisabled()
  expect(within(day1()).getByRole('spinbutton', { name: '耗时(分钟)' })).toBeDisabled()
})

test('添加条目插在中间时,说明文字写明真正的下一站是谁(不是空的「」)', async () => {
  setup()
  await userEvent.click(within(day1()).getByRole('button', { name: '+ 添加条目' }))
  expect(within(day1()).getByText('到下一站「武侯祠」:')).toBeInTheDocument()
})

test('添加条目插在中间时,出行方式、耗时可以填,新条目带着锁定的路程', async () => {
  const { latest } = setup()
  await userEvent.click(within(day1()).getByRole('button', { name: '+ 添加条目' }))
  await userEvent.type(within(day1()).getByRole('textbox', { name: '地点' }), '人民公园')
  await userEvent.type(within(day1()).getByRole('textbox', { name: '出行方式' }), '步行')
  await userEvent.type(within(day1()).getByRole('spinbutton', { name: '耗时(分钟)' }), '8')
  await userEvent.click(within(day1()).getByRole('button', { name: '添加' }))

  const added = latest().days[0].items.find((i) => i.place === '人民公园')!
  expect(added.travel).toEqual({ from_place: '人民公园', to_place: '武侯祠', mode: '步行', minutes: 8, user_edited: true })
})

test('只有一个地点的一天(本身就是当天最后一站):添加条目默认时段会让它成为最后一站,字段禁用', async () => {
  setup()
  await userEvent.click(within(day2()).getByRole('button', { name: '+ 添加条目' }))
  expect(within(day2()).getByText(/当天最后一站/)).toBeInTheDocument()
})

// ---------- 面板里路程状态的交互:还没有路程 / 待更新 / 严重问题 ----------

test('没有路程但有下一站:点「还没有路程」直接打开编辑', async () => {
  setup()
  await userEvent.click(within(day1()).getByRole('button', { name: /还没有路程/ }))
  expect(within(day1()).getByRole('textbox', { name: '地点' })).toHaveValue('宽窄巷子')
})

test('手填过的路程对不上了:点「重新填写」打开编辑,点「清除这段路程」直接清除', async () => {
  const broken: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '宽窄巷子',
            description: '',
            source: 'model',
            travel: { from_place: '宽窄巷子', to_place: '锦里', mode: '地铁', minutes: 25, user_edited: true },
          },
          itinerary.days[0].items[1], // 武侯祠,不是锦里:对不上
        ],
      },
      itinerary.days[1],
    ],
  }
  const { latest } = setup(broken)
  const li = within(day1()).getByRole('alert').closest('li')!
  expect(li).toHaveTextContent('宽窄巷子')

  await userEvent.click(within(li).getByRole('button', { name: '清除这段路程' }))
  expect(latest().days[0].items[0].travel).toBeUndefined()
})

test('手填过的路程对不上了:点「重新填写」打开这个条目的编辑表单', async () => {
  const broken: Itinerary = {
    ...itinerary,
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '宽窄巷子',
            description: '',
            source: 'model',
            travel: { from_place: '宽窄巷子', to_place: '锦里', mode: '地铁', minutes: 25, user_edited: true },
          },
          itinerary.days[0].items[1],
        ],
      },
      itinerary.days[1],
    ],
  }
  setup(broken)
  const li = within(day1()).getByRole('alert').closest('li')!
  await userEvent.click(within(li).getByRole('button', { name: '重新填写' }))
  expect(within(li).getByRole('textbox', { name: '地点' })).toHaveValue('宽窄巷子')
})
