import { expect, test } from 'vitest'

import type { ItineraryItem, TravelLeg } from './itinerary'
import { legIssue, legState, linkLabel, travelText } from './itineraryText'

const item = (place: string, travel?: TravelLeg): ItineraryItem => ({
  period: 'morning',
  place,
  description: '',
  source: 'model',
  ...(travel && { travel }),
})

const leg = (over: Partial<TravelLeg> = {}): TravelLeg => ({ from_place: 'A', to_place: 'B', mode: '地铁', minutes: 25, ...over })

test('travelText:方式和耗时拼成一句;只有一样也行;两样都没有是 null', () => {
  expect(travelText(leg())).toBe('地铁 · 25 分钟')
  expect(travelText(leg({ minutes: undefined }))).toBe('地铁')
  expect(travelText(leg({ mode: undefined }))).toBe('25 分钟')
  expect(travelText(leg({ mode: undefined, minutes: undefined }))).toBeNull()
  expect(travelText(leg({ minutes: 0 }))).toBe('地铁 · 0 分钟')
})

test('legState:没有路程是 none', () => {
  expect(legState(item('A'), item('B'))).toBe('none')
  expect(legState(item('A'), undefined)).toBe('none')
})

test('legState:起点是自己、终点是下一个条目,才是 ok(两边的空白不算)', () => {
  expect(legState(item('A', leg()), item('B'))).toBe('ok')
  expect(legState(item(' A ', leg()), item('B '))).toBe('ok')
})

test('legState:下一个条目换了、自己的地点改了、当天没有下一个条目,都是 broken', () => {
  expect(legState(item('A', leg()), item('X'))).toBe('broken') // 下一站换了
  expect(legState(item('A2', leg()), item('B'))).toBe('broken') // 自己改名了,起点对不上
  expect(legState(item('A', leg()), undefined)).toBe('broken') // 现在是当天最后一站
})

test('legIssue:对不上的路程,没手填过是「待更新」,手填过是「严重问题」', () => {
  expect(legIssue(item('A'), item('B'))).toBe('none')
  expect(legIssue(item('A', leg()), item('B'))).toBe('ok')
  expect(legIssue(item('A', leg()), item('X'))).toBe('outdated')
  expect(legIssue(item('A', leg({ user_edited: true })), item('B'))).toBe('ok') // 手填过但对得上,没问题
  expect(legIssue(item('A', leg({ user_edited: true })), item('X'))).toBe('serious')
  expect(legIssue(item('A', leg({ user_edited: true })), undefined)).toBe('serious')
})

test('linkLabel:有来源站点就写「站点 · 标题」,没有就只写标题', () => {
  expect(linkLabel({ title: '蜀大侠火锅', url: 'http://dpurl.cn/a', site: '大众点评' })).toBe('大众点评 · 蜀大侠火锅')
  expect(linkLabel({ title: '蜀大侠火锅', url: 'http://dpurl.cn/a' })).toBe('蜀大侠火锅')
})

test('linkLabel:标题是空的就用站点名,站点也没有就用域名', () => {
  expect(linkLabel({ title: '  ', url: 'http://dpurl.cn/a', site: '大众点评' })).toBe('大众点评')
  expect(linkLabel({ title: '', url: 'https://www.kzxz.com.cn/path?q=1' })).toBe('www.kzxz.com.cn')
  expect(linkLabel({ title: '', url: 'not a url' })).toBe('not a url')
})
