import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test, vi } from 'vitest'

import TravelRow from './TravelRow'
import type { ItineraryItem, TravelLeg } from './itinerary'

const item = (place: string, travel?: TravelLeg): ItineraryItem => ({
  period: 'morning',
  place,
  description: '',
  source: 'model',
  ...(travel && { travel }),
})

const leg = (over: Partial<TravelLeg> = {}): TravelLeg => ({ from_place: 'A', to_place: 'B', mode: '地铁', minutes: 25, ...over })

function setup(props: Partial<Parameters<typeof TravelRow>[0]> = {}) {
  const onEdit = vi.fn()
  const onClear = vi.fn()
  const { container } = render(
    <TravelRow item={item('A')} next={item('B')} editable={false} onEdit={onEdit} onClear={onClear} {...props} />,
  )
  return { onEdit, onClear, container }
}

test('没有路程、也没有下一个条目(当天最后一站):什么都不显示', () => {
  const { container } = setup({ item: item('A'), next: undefined })
  expect(container).toBeEmptyDOMElement()
})

test('没有路程、但有下一个条目,只读时是淡色的提示文字,不是按钮', () => {
  setup({ item: item('A'), next: item('B'), editable: false })
  expect(screen.getByText(/还没有路程/)).toBeInTheDocument()
  expect(screen.getByText(/「B」/)).toBeInTheDocument()
  expect(screen.queryByRole('button')).toBeNull()
})

test('没有路程、有下一个条目,可编辑时是按钮,点击触发编辑', async () => {
  const { onEdit } = setup({ item: item('A'), next: item('B'), editable: true })
  const btn = screen.getByRole('button', { name: /还没有路程/ })
  await userEvent.click(btn)
  expect(onEdit).toHaveBeenCalledTimes(1)
})

test('路程对得上现在的下一站:显示方式和耗时,没有「手填」标记', () => {
  setup({ item: item('A', leg()), next: item('B') })
  expect(screen.getByText(/地铁/)).toBeInTheDocument()
  expect(screen.getByText(/25 分钟/)).toBeInTheDocument()
  expect(screen.getByText(/「B」/)).toBeInTheDocument()
  expect(screen.queryByText('手填')).toBeNull()
})

test('路程对得上,且是用户手填的:带「手填」标记', () => {
  setup({ item: item('A', leg({ user_edited: true })), next: item('B') })
  expect(screen.getByText('手填')).toBeInTheDocument()
})

test('对不上、没手填过:「待更新」样式,说明原来是什么、现在下一站是什么', () => {
  setup({ item: item('A', leg()), next: item('X') }) // 下一站换了
  const text = screen.getByText(/待更新/)
  expect(text).toHaveTextContent('A')
  expect(text).toHaveTextContent('B') // 原来的终点
  expect(text).toHaveTextContent('X') // 现在的下一站
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.queryByRole('button')).toBeNull() // 没手填过不需要操作按钮
})

test('对不上、没手填过、现在是当天最后一站(没有下一个条目):说明是最后一站', () => {
  setup({ item: item('A', leg()), next: undefined })
  expect(screen.getByText(/待更新/)).toHaveTextContent('当天最后一站')
})

test('对不上、手填过:严重问题样式(role=alert),可编辑时有「重新填写」「清除这段路程」按钮', async () => {
  const { onEdit, onClear } = setup({ item: item('A', leg({ user_edited: true })), next: item('X'), editable: true })
  const alert = screen.getByRole('alert')
  expect(alert).toHaveTextContent('A')
  expect(alert).toHaveTextContent('B')
  expect(alert).toHaveTextContent('X')
  expect(alert).toHaveTextContent('手填')

  await userEvent.click(screen.getByRole('button', { name: '重新填写' }))
  expect(onEdit).toHaveBeenCalledTimes(1)
  await userEvent.click(screen.getByRole('button', { name: '清除这段路程' }))
  expect(onClear).toHaveBeenCalledTimes(1)
})

test('对不上、手填过,但不可编辑时:照样显示严重问题,但没有操作按钮', () => {
  setup({ item: item('A', leg({ user_edited: true })), next: item('X'), editable: false })
  expect(screen.getByRole('alert')).toBeInTheDocument()
  expect(screen.queryByRole('button')).toBeNull()
})

test('对不上、手填过、现在是当天最后一站:也是严重问题', () => {
  setup({ item: item('A', leg({ user_edited: true })), next: undefined, editable: true })
  expect(screen.getByRole('alert')).toHaveTextContent('当天最后一站')
})
