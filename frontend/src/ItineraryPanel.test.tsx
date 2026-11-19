import { render, screen, within } from '@testing-library/react'
import { expect, test, vi } from 'vitest'

import ItineraryPanel from './ItineraryPanel'
import type { Itinerary } from './itinerary'

const itinerary: Itinerary = {
  destination: '成都',
  start_date: '2026-05-01',
  travelers: 2,
  budget_level: '中等',
  assumptions: [],
  days: [
    {
      day: 1,
      date: '2026-05-01',
      items: [
        { period: 'afternoon', place: '武侯祠', description: '三国文化', source: 'map', transport: '地铁', travel_minutes: 25 },
        { period: 'morning', place: '宽窄巷子', description: '逛老街', source: 'model' },
      ],
    },
    { day: 2, items: [{ period: 'evening', place: '锦里', description: '夜市', source: 'model' }] },
  ],
}

test('没有行程时显示空状态', () => {
  render(<ItineraryPanel itinerary={null} />)
  expect(screen.getByText(/还没有行程/)).toBeInTheDocument()
})

test('显示目的地与概要', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.getByRole('heading', { name: /成都/ })).toBeInTheDocument()
  expect(screen.getByText(/2 人/)).toBeInTheDocument()
  expect(screen.getByText(/中等/)).toBeInTheDocument()
})

test('按天分组,天内按上午/下午/晚上排序', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  const day1 = screen.getByRole('region', { name: '第 1 天' })
  const places = within(day1)
    .getAllByRole('listitem')
    .map((li) => li.getAttribute('data-place'))
  expect(places).toEqual(['宽窄巷子', '武侯祠'])
  expect(within(day1).getByText('上午')).toBeInTheDocument()
  expect(within(day1).getByText('下午')).toBeInTheDocument()
  expect(screen.getByRole('region', { name: '第 2 天' })).toBeInTheDocument()
})

test('每个条目显示数据来源、交通与路上耗时', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  const wuhou = screen.getByText('武侯祠').closest('li')!
  expect(within(wuhou).getByText('地图数据')).toBeInTheDocument()
  expect(within(wuhou).getByText(/地铁/)).toBeInTheDocument()
  expect(within(wuhou).getByText(/25 分钟/)).toBeInTheDocument()
  const kuan = screen.getByText('宽窄巷子').closest('li')!
  expect(within(kuan).getByText('模型知识')).toBeInTheDocument()
})

test('显示假设列表,提示用户确认或更正', () => {
  render(<ItineraryPanel itinerary={{ ...itinerary, assumptions: ['默认玩 3 天', '默认 2 人出行'] }} />)
  const box = screen.getByRole('region', { name: '待确认的假设' })
  expect(within(box).getByText('默认玩 3 天')).toBeInTheDocument()
  expect(within(box).getByText('默认 2 人出行')).toBeInTheDocument()
})

test('没有假设时不显示假设区域', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.queryByRole('region', { name: '待确认的假设' })).not.toBeInTheDocument()
})

test('每天显示天气预报并标注来源为天气服务', () => {
  const withWeather: Itinerary = {
    ...itinerary,
    days: [
      {
        ...itinerary.days[0],
        weather: { summary: '小雨', temp_min: 17, temp_max: 22, precipitation_probability: 80 },
      },
      itinerary.days[1],
    ],
  }
  render(<ItineraryPanel itinerary={withWeather} />)

  const day1 = screen.getByRole('region', { name: '第 1 天' })
  const weather = within(day1).getByLabelText('天气预报')
  expect(weather).toHaveTextContent('小雨')
  expect(weather).toHaveTextContent('17~22℃')
  expect(weather).toHaveTextContent('降水概率 80%')
  expect(weather).toHaveTextContent('天气服务')
  expect(weather).not.toHaveTextContent('暂无天气数据')
})

test('没有天气的天显示暂无天气数据,而不是留空', () => {
  render(<ItineraryPanel itinerary={itinerary} />)

  const day2 = screen.getByRole('region', { name: '第 2 天' })
  const weather = within(day2).getByLabelText('天气预报')
  expect(weather).toHaveTextContent('暂无天气数据')
  expect(weather).not.toHaveTextContent('天气服务')
})

test('没有实时地图数据的条目显示标注,有地图数据的条目不显示', () => {
  const overseas: Itinerary = {
    ...itinerary,
    destination: '东京',
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '浅草寺', description: '', source: 'model', no_map_data: true },
          { period: 'afternoon', place: '武侯祠', description: '', source: 'map', no_map_data: false },
        ],
      },
    ],
  }
  render(<ItineraryPanel itinerary={overseas} />)

  const items = within(screen.getByRole('region', { name: '第 1 天' })).getAllByRole('listitem')
  expect(items[0]).toHaveTextContent('无实时地图数据')
  expect(items[1]).not.toHaveTextContent('无实时地图数据')
})

/** 把"今天"固定下来渲染:预报窗口的判断依赖今天的日期。 */
function renderOn(today: string, dates: (string | undefined)[], withWeather = false) {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(`${today}T10:00:00`))
  try {
    const plan: Itinerary = {
      destination: '成都',
      assumptions: [],
      days: dates.map((date, i) => ({
        day: i + 1,
        date,
        weather: withWeather ? { summary: '晴', temp_min: 8, temp_max: 18 } : undefined,
        items: [],
      })),
    }
    render(<ItineraryPanel itinerary={plan} />)
  } finally {
    vi.useRealTimers()
  }
}

function weatherOfDay(n: number) {
  return within(screen.getByRole('region', { name: `第 ${n} 天` })).getByLabelText('天气预报')
}

test('日期超出预报范围的天提示出行前 15 天内可查看,而不是笼统的暂无数据', () => {
  renderOn('2026-11-19', ['2026-12-04'])

  expect(weatherOfDay(1)).toHaveTextContent('出行前 15 天内可查看预报')
  expect(weatherOfDay(1)).not.toHaveTextContent('暂无天气数据')
})

test('预报范围内但没有天气的天,仍显示暂无天气数据', () => {
  // 今天 + 14 天是范围内的最后一天
  renderOn('2026-11-19', ['2026-12-03', '2026-11-19'])

  expect(weatherOfDay(1)).toHaveTextContent('暂无天气数据')
  expect(weatherOfDay(2)).toHaveTextContent('暂无天气数据')
})

test('已经过去的日期和没有日期的天,显示暂无天气数据', () => {
  renderOn('2026-11-19', ['2026-11-01', undefined])

  expect(weatherOfDay(1)).toHaveTextContent('暂无天气数据')
  expect(weatherOfDay(2)).toHaveTextContent('暂无天气数据')
})

test('有天气的天不显示任何缺失提示,即使日期很远', () => {
  renderOn('2026-11-19', ['2027-03-01'], true)

  expect(weatherOfDay(1)).toHaveTextContent('晴')
  expect(weatherOfDay(1)).not.toHaveTextContent('出行前')
  expect(weatherOfDay(1)).not.toHaveTextContent('暂无天气数据')
})
