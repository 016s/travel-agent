import { render, screen, within } from '@testing-library/react'
import { expect, test } from 'vitest'

import ItineraryPanel from './ItineraryPanel'
import type { Itinerary } from './itinerary'

const itinerary: Itinerary = {
  destination: '成都',
  start_date: '2026-05-01',
  travelers: 2,
  budget_level: '中等',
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
