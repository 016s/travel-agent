import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'

import ItineraryPanel from './ItineraryPanel'
import type { Itinerary } from './itinerary'

const itinerary: Itinerary = {
  destination: '成都',
  assumptions: [],
  days: [
    {
      day: 1,
      items: [
        { period: 'afternoon', place: '武侯祠', description: '', source: 'map' },
        { period: 'morning', place: '宽窄巷子', description: '', source: 'map' },
        { period: 'evening', place: '锦里', description: '', source: 'map' },
      ],
    },
    { day: 2, items: [{ period: 'morning', place: '熊猫基地', description: '', source: 'map' }] },
  ],
}

type StaticReply = { image: string | null; labels: (string | null)[]; message?: string | null }
type PointsReply = { points: ({ lat: number; lng: number } | null)[]; labels: (string | null)[]; message?: string | null }

const IMAGE = 'data:image/jpeg;base64,/9j/4AAQ'

const staticReply = ({ image, labels, message = null }: StaticReply) =>
  new Response(JSON.stringify({ image, labels, message, attribution: '地图数据:腾讯地图' }), { status: 200 })
const pointsReply = ({ points, labels, message = null }: PointsReply) =>
  new Response(JSON.stringify({ points, labels, message, attribution: '地图数据:腾讯地图' }), { status: 200 })

type Queue = (Response | Error)[]

/** 按地址分发的后端桩:config 给浏览器地图 Key(没有就是静态图),route 是静态图,points 是坐标 */
function mockApi(
  opts: { jsKey?: string | null; jsProxy?: string | null; route?: Queue; points?: Queue; configFails?: boolean } = {},
) {
  const queues = { route: [...(opts.route ?? [])], points: [...(opts.points ?? [])] }
  const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
    if (url.endsWith('/api/map/config')) {
      if (opts.configFails) throw new Error('network')
      return new Response(JSON.stringify({ js_key: opts.jsKey ?? null, js_proxy: opts.jsProxy ?? null }), { status: 200 })
    }
    const kind = url.endsWith('/api/map/points') ? 'points' : 'route'
    const next = queues[kind].shift()
    if (!next) throw new Error(`没有准备 ${kind} 的回复`)
    if (next instanceof Error) throw next
    return next
  })
  vi.stubGlobal('fetch', fetchMock)
  return {
    /** 发给 route / points 的请求体 */
    sent: (kind: 'route' | 'points') =>
      fetchMock.mock.calls
        .filter(([url]) => url.endsWith(`/api/map/${kind}`))
        .map(([, init]) => JSON.parse(init?.body as string)),
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
  delete (window as { TMap?: unknown }).TMap
  delete (window as { _TMapSecurityConfig?: unknown })._TMapSecurityConfig
  document.querySelectorAll('script[src*="gljs"]').forEach((s) => s.remove())
})

const day1 = () => screen.getByRole('region', { name: '第 1 天' })
const toggle = (day = day1()) => within(day).getByRole('button', { name: /路线图/ })
const badges = () => within(day1()).queryAllByLabelText(/路线图编号/).map((n) => n.textContent)

// ---------- 入口与折叠 ----------

test('有地点的那天都有折叠的路线图入口,哪怕只有一个地点;没有地点的那天不显示,也不会请求地图', () => {
  const api = mockApi()
  const withEmptyDay: Itinerary = {
    ...itinerary,
    days: [...itinerary.days, { day: 3, items: [{ period: 'morning', place: '', description: '', source: 'model' }] }],
  }
  render(<ItineraryPanel itinerary={withEmptyDay} />)

  expect(toggle()).toHaveAttribute('aria-expanded', 'false')
  expect(toggle()).toHaveTextContent('3 个地点')
  // 第 2 天只有一个地点:也有入口,这样用户能看到它在哪
  expect(toggle(screen.getByRole('region', { name: '第 2 天' }))).toHaveTextContent('1 个地点')
  // 第 3 天只有一个还没填标题的条目:没有地点可标
  expect(within(screen.getByRole('region', { name: '第 3 天' })).queryByRole('button', { name: /路线图/ })).toBeNull()
  expect(api.sent('route')).toHaveLength(0)
  expect(api.sent('points')).toHaveLength(0)
})

test('只有一个地点的那天:静态图只标出这一个点,条目前有编号 1', async () => {
  const api = mockApi({ route: [staticReply({ image: IMAGE, labels: ['1'] })] })
  render(<ItineraryPanel itinerary={itinerary} />)
  const day2 = screen.getByRole('region', { name: '第 2 天' })

  await userEvent.click(toggle(day2))

  expect(await within(day2).findByRole('img', { name: '第 2 天路线图' })).toBeInTheDocument()
  expect(api.sent('route')).toEqual([{ city: '成都', places: ['熊猫基地'] }])
  expect(within(day2).getAllByLabelText(/路线图编号/).map((n) => n.textContent)).toEqual(['1'])
})

// ---------- 静态图(没有配浏览器地图 Key 时) ----------

test('静态图:点开才请求,按面板上显示的顺序发地名,条目前面显示同样的编号', async () => {
  const api = mockApi({ route: [staticReply({ image: IMAGE, labels: ['1', '2', '3'] })] })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  const img = await within(day1()).findByRole('img', { name: '第 1 天路线图' })
  expect(img).toHaveAttribute('src', IMAGE)
  expect(api.sent('route')).toEqual([{ city: '成都', places: ['宽窄巷子', '武侯祠', '锦里'] }])
  expect(within(day1()).getByText('地图数据:腾讯地图')).toBeInTheDocument()
  expect(badges()).toEqual(['1', '2', '3'])
})

test('折叠再展开用缓存,不重复请求', async () => {
  const api = mockApi({ route: [staticReply({ image: IMAGE, labels: ['1', '2', '3'] })] })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())
  await within(day1()).findByRole('img', { name: '第 1 天路线图' })
  await userEvent.click(toggle())
  expect(within(day1()).queryByRole('img', { name: '第 1 天路线图' })).toBeNull()
  await userEvent.click(toggle())

  expect(await within(day1()).findByRole('img', { name: '第 1 天路线图' })).toBeInTheDocument()
  expect(api.sent('route')).toHaveLength(1)
})

test('生成期间显示进度', async () => {
  let finish: (r: Response) => void = () => {}
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string) =>
      url.endsWith('/api/map/config')
        ? Promise.resolve(new Response(JSON.stringify({ js_key: null, js_proxy: null })))
        : new Promise<Response>((resolve) => (finish = resolve)),
    ),
  )
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  expect(await within(day1()).findByText('正在生成路线图…')).toBeInTheDocument()
  finish(staticReply({ image: IMAGE, labels: ['1', '2', '3'] }))
  expect(await within(day1()).findByRole('img', { name: '第 1 天路线图' })).toBeInTheDocument()
  expect(within(day1()).queryByText('正在生成路线图…')).toBeNull()
})

test('定位不到的地点不编号,并在图下提示', async () => {
  mockApi({ route: [staticReply({ image: IMAGE, labels: ['1', null, '2'] })] })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  await within(day1()).findByRole('img', { name: '第 1 天路线图' })
  expect(badges()).toEqual(['1', '2'])
  expect(within(day1()).getByText(/1 个地点未能定位/)).toBeInTheDocument()
})

test('画不出来时显示原因,条目没有编号,可以重试', async () => {
  const api = mockApi({
    route: [
      staticReply({ image: null, labels: [null, null, null], message: '地图服务今天的调用额度已用完' }),
      staticReply({ image: IMAGE, labels: ['1', '2', '3'] }),
    ],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  expect(await within(day1()).findByText('地图服务今天的调用额度已用完')).toBeInTheDocument()
  expect(within(day1()).queryByRole('img', { name: '第 1 天路线图' })).toBeNull()
  expect(badges()).toHaveLength(0)

  await userEvent.click(within(day1()).getByRole('button', { name: '重试' }))

  expect(await within(day1()).findByRole('img', { name: '第 1 天路线图' })).toBeInTheDocument()
  expect(api.sent('route')).toHaveLength(2)
})

test('没有配置地图 Key(503)时说明原因,不影响行程显示', async () => {
  mockApi({ route: [new Response(JSON.stringify({ detail: '没有配置腾讯地图 Key,无法生成路线图' }), { status: 503 })] })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  expect(await within(day1()).findByText('没有配置腾讯地图 Key,无法生成路线图')).toBeInTheDocument()
  expect(within(day1()).getByText('宽窄巷子')).toBeInTheDocument()
})

test('连不上后端时说明原因', async () => {
  mockApi({ route: [new Error('network')] })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  expect(await within(day1()).findByText('无法连接后端,请稍后重试')).toBeInTheDocument()
})

test('读不到地图配置时按没有浏览器地图 Key 处理,用静态图', async () => {
  const api = mockApi({ configFails: true, route: [staticReply({ image: IMAGE, labels: ['1', '2', '3'] })] })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  expect(await within(day1()).findByRole('img', { name: '第 1 天路线图' })).toBeInTheDocument()
  expect(api.sent('points')).toHaveLength(0)
})

// ---------- 行程改动后,路线图自动跟着新的顺序重画 ----------

/** 把第 1 天的条目换成 places 指定的(都当上午,顺序就是显示顺序) */
function withDay1(places: string[]): Itinerary {
  return {
    ...itinerary,
    days: [
      { day: 1, items: places.map((place) => ({ period: 'morning' as const, place, description: '', source: 'map' as const })) },
      itinerary.days[1],
    ],
  }
}

test('静态图:行程改动后自动按新顺序重画,不用手动点;期间旧图保留', async () => {
  const api = mockApi({
    route: [
      staticReply({ image: IMAGE, labels: ['1', '2', '3'] }),
      staticReply({ image: 'data:image/jpeg;base64,NEW', labels: ['1', '2'] }),
    ],
  })
  const { rerender } = render(<ItineraryPanel itinerary={withDay1(['宽窄巷子', '武侯祠', '锦里'])} />)
  await userEvent.click(toggle())
  await within(day1()).findByRole('img', { name: '第 1 天路线图' })

  rerender(<ItineraryPanel itinerary={withDay1(['锦里', '宽窄巷子'])} />)

  await vi.waitFor(
    () => expect(within(day1()).getByRole('img', { name: '第 1 天路线图' })).toHaveAttribute('src', 'data:image/jpeg;base64,NEW'),
    { timeout: 3000 },
  )
  expect(api.sent('route').map((r) => r.places)).toEqual([
    ['宽窄巷子', '武侯祠', '锦里'],
    ['锦里', '宽窄巷子'],
  ])
  expect(badges()).toEqual(['1', '2'])
})

test('没有展开路线图的那天,行程改动不会请求地图', async () => {
  const api = mockApi({ route: [staticReply({ image: IMAGE, labels: ['1', '2', '3'] })] })
  const { rerender } = render(<ItineraryPanel itinerary={withDay1(['宽窄巷子', '武侯祠', '锦里'])} />)

  rerender(<ItineraryPanel itinerary={withDay1(['锦里', '宽窄巷子'])} />)
  await new Promise((r) => setTimeout(r, 900))

  expect(api.sent('route')).toHaveLength(0)
})

test('换成另一个行程(目的地不同)后,不会把上一个行程的图显示出来', async () => {
  mockApi({ route: [staticReply({ image: IMAGE, labels: ['1', '2', '3'] })] })
  const { rerender } = render(<ItineraryPanel itinerary={itinerary} />)
  await userEvent.click(toggle())
  await within(day1()).findByRole('img', { name: '第 1 天路线图' })

  rerender(<ItineraryPanel itinerary={{ ...itinerary, destination: '西安' }} />)

  expect(within(day1()).queryByRole('img', { name: '第 1 天路线图' })).toBeNull()
})

// ---------- 可拖动的交互地图(配了浏览器地图 Key 时) ----------

type Call = { kind: string; args: unknown[] }

/**
 * 假的腾讯地图 JS API GL:只记录怎么被调用的。方法的有无严格照「api-docs/腾讯地图JavaScriptGL_Markdown」参考手册:
 * - Map:有 destroy、fitBounds、setBoundary 等;
 * - MultiMarker:没有 destroy,只能 setMap(null) 移除、setGeometries / setStyles 更新;
 * - MultiPolyline:有 destroy、setGeometries、setStyles。
 * 调用手册里没有的方法会直接抛错,和真实 SDK 一样会让页面出错。
 */
function installFakeTMap() {
  const calls: Call[] = []
  const rec = (kind: string, ...args: unknown[]) => calls.push({ kind, args })
  class LatLng {
    lat: number
    lng: number
    constructor(lat: number, lng: number) {
      this.lat = lat
      this.lng = lng
    }
  }
  class LatLngBounds {
    constructor(sw: LatLng, ne: LatLng) {
      rec('bounds', sw, ne)
    }
    extend(p: LatLng) {
      rec('extend', p)
      return this
    }
  }
  class TMapMap {
    constructor(el: HTMLElement, opts: unknown) {
      rec('map', el, opts)
    }
    fitBounds(b: unknown, o: unknown) {
      rec('fitBounds', b, o)
      return this
    }
    removeControl(id: string) {
      rec('removeControl', id)
      return this
    }
    destroy() {
      rec('mapDestroy')
    }
  }
  class MultiMarker {
    constructor(o: unknown) {
      rec('markers', o)
    }
    setGeometries(g: unknown) {
      rec('markersSetGeometries', g)
      return this
    }
    setStyles(s: unknown) {
      rec('markersSetStyles', s)
      return this
    }
    setMap(m: unknown) {
      rec('markersSetMap', m)
      return this
    }
  }
  class MultiPolyline {
    constructor(o: unknown) {
      rec('polyline', o)
    }
    setGeometries(g: unknown) {
      rec('polylineSetGeometries', g)
      return this
    }
    destroy() {
      rec('polylineDestroy')
    }
  }
  class Style {
    o: unknown
    constructor(o: unknown) {
      this.o = o
    }
  }
  ;(window as { TMap?: unknown }).TMap = {
    Map: TMapMap,
    LatLng,
    LatLngBounds,
    MultiMarker,
    MultiPolyline,
    MarkerStyle: Style,
    PolylineStyle: Style,
    constants: { DEFAULT_CONTROL_ID: { ROTATION: 'rotation' } },
  }
  const of = (kind: string) => calls.filter((c) => c.kind === kind)
  return { calls, of }
}

const pts = (...coords: [number, number][]) => coords.map(([lat, lng]) => ({ lat, lng }))

test('配了浏览器地图 Key:画的是可拖动的交互地图,只请求坐标、不请求静态图', async () => {
  const tmap = installFakeTMap()
  const api = mockApi({
    jsKey: 'js-key',
    points: [pointsReply({ points: pts([30.67, 104.055], [30.646, 104.047], [30.647, 104.049]), labels: ['1', '2', '3'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  await vi.waitFor(() => expect(tmap.of('map')).toHaveLength(1))
  expect(api.sent('points')).toEqual([{ city: '成都', places: ['宽窄巷子', '武侯祠', '锦里'] }])
  expect(api.sent('route')).toHaveLength(0)
  expect(within(day1()).queryByRole('img', { name: '第 1 天路线图' })).toBeNull()
  expect(within(day1()).getByLabelText('第 1 天路线图(可拖动、缩放)')).toBeInTheDocument()
  expect(badges()).toEqual(['1', '2', '3'])
  expect(within(day1()).getByText('地图数据:腾讯地图')).toBeInTheDocument()
})

test('交互地图:标记带编号、按顺序连成折线(纬度在前),并缩放到刚好装下所有点', async () => {
  const tmap = installFakeTMap()
  mockApi({
    jsKey: 'js-key',
    points: [pointsReply({ points: pts([30.67, 104.055], [30.646, 104.047], [30.647, 104.049]), labels: ['1', '2', '3'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('polyline')).toHaveLength(1))

  const markers = (tmap.of('markers')[0].args[0] as { geometries: { id: string; styleId: string; position: { lat: number; lng: number } }[] }).geometries
  expect(markers.map((m) => [m.id, m.position.lat, m.position.lng])).toEqual([
    ['1', 30.67, 104.055],
    ['2', 30.646, 104.047],
    ['3', 30.647, 104.049],
  ])
  const line = (tmap.of('polyline')[0].args[0] as { geometries: { paths: { lat: number; lng: number }[] }[] }).geometries[0]
  expect(line.paths.map((p) => [p.lat, p.lng])).toEqual([
    [30.67, 104.055],
    [30.646, 104.047],
    [30.647, 104.049],
  ])
  expect(tmap.of('fitBounds')).toHaveLength(1)
  expect(tmap.of('extend')).toHaveLength(2) // 起点作为初始范围,其余点逐个并入
})

test('交互地图:定位不到的地点不画、不编号,图下提示', async () => {
  const tmap = installFakeTMap()
  mockApi({
    jsKey: 'js-key',
    points: [pointsReply({ points: [{ lat: 30.67, lng: 104.055 }, null, { lat: 30.647, lng: 104.049 }], labels: ['1', null, '2'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('markers')).toHaveLength(1))

  const geometries = (tmap.of('markers')[0].args[0] as { geometries: { id: string }[] }).geometries
  expect(geometries.map((g) => g.id)).toEqual(['1', '2'])
  expect(badges()).toEqual(['1', '2'])
  expect(within(day1()).getByText(/1 个地点未能定位/)).toBeInTheDocument()
})

test('交互地图:行程改动后自动按新顺序更新标记和折线,地图和图层都不重建(用户拖到的视角保留)', async () => {
  const tmap = installFakeTMap()
  const api = mockApi({
    jsKey: 'js-key',
    points: [
      pointsReply({ points: pts([1, 101], [2, 102], [3, 103]), labels: ['1', '2', '3'] }),
      pointsReply({ points: pts([3, 103], [1, 101]), labels: ['1', '2'] }),
    ],
  })
  const { rerender } = render(<ItineraryPanel itinerary={withDay1(['宽窄巷子', '武侯祠', '锦里'])} />)
  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('polyline')).toHaveLength(1))

  rerender(<ItineraryPanel itinerary={withDay1(['锦里', '宽窄巷子'])} />)

  await vi.waitFor(() => expect(tmap.of('polylineSetGeometries')).toHaveLength(1), { timeout: 3000 })
  const line = (tmap.of('polylineSetGeometries')[0].args[0] as { paths: { lat: number }[] }[])[0]
  expect(line.paths.map((p) => p.lat)).toEqual([3, 1])
  const marks = tmap.of('markersSetGeometries')[0].args[0] as { id: string; position: { lat: number } }[]
  expect(marks.map((m) => [m.id, m.position.lat])).toEqual([
    ['1', 3],
    ['2', 1],
  ])
  expect(tmap.of('map')).toHaveLength(1) // 同一个地图
  expect(tmap.of('polyline')).toHaveLength(1) // 同一个折线图层,只更新数据
  expect(tmap.of('markers')).toHaveLength(1)
  expect(api.sent('points').map((r) => r.places)).toEqual([
    ['宽窄巷子', '武侯祠', '锦里'],
    ['锦里', '宽窄巷子'],
  ])
})

test('交互地图:更新后重新缩放到装下所有点;只是同样的点重复渲染时不会把视角抢回来', async () => {
  const tmap = installFakeTMap()
  mockApi({
    jsKey: 'js-key',
    points: [
      pointsReply({ points: pts([1, 101], [2, 102]), labels: ['1', '2'] }),
      pointsReply({ points: pts([5, 105], [6, 106]), labels: ['1', '2'] }),
    ],
  })
  const { rerender } = render(<ItineraryPanel itinerary={withDay1(['A', 'B'])} />)
  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('fitBounds')).toHaveLength(1))

  rerender(<ItineraryPanel itinerary={withDay1(['A', 'B'])} />) // 内容一样,只是重新渲染
  await new Promise((r) => setTimeout(r, 700))
  expect(tmap.of('fitBounds')).toHaveLength(1)

  rerender(<ItineraryPanel itinerary={withDay1(['B', 'A'])} />) // 顺序真的变了
  await vi.waitFor(() => expect(tmap.of('fitBounds')).toHaveLength(2), { timeout: 3000 })
})

test('交互地图:关掉旋转和俯仰,只留拖动和缩放;用内置深色样式,和页面配色一致', async () => {
  const tmap = installFakeTMap()
  mockApi({
    jsKey: 'js-key',
    points: [pointsReply({ points: pts([1, 101], [2, 102], [3, 103]), labels: ['1', '2', '3'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('map')).toHaveLength(1))

  const options = tmap.of('map')[0].args[1] as Record<string, unknown>
  expect(options).toMatchObject({ rotatable: false, pitchable: false, mapStyleId: 'DARK' })
  expect(options.draggable).not.toBe(false) // 默认可拖动
  expect(options.scrollable).not.toBe(false) // 默认可滚轮缩放
  expect(options.viewMode).not.toBe('2D') // 2D 下文档说「不可拖拽旋转」,没写清平移,不冒险
})

test('交互地图:收起时销毁地图,再展开重新建;坐标用缓存不重复请求', async () => {
  const tmap = installFakeTMap()
  const api = mockApi({
    jsKey: 'js-key',
    points: [pointsReply({ points: pts([1, 101], [2, 102], [3, 103]), labels: ['1', '2', '3'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('map')).toHaveLength(1))
  await userEvent.click(toggle())
  expect(tmap.of('mapDestroy')).toHaveLength(1)
  expect(tmap.of('polylineDestroy')).toHaveLength(1)
  expect(tmap.of('markersSetMap').map((c) => c.args[0])).toEqual([null]) // MultiMarker 没有 destroy,从地图上摘掉
  await userEvent.click(toggle())

  await vi.waitFor(() => expect(tmap.of('map')).toHaveLength(2))
  expect(api.sent('points')).toHaveLength(1)
})

test('交互地图加载失败(脚本打不开、Key 没开通等)时,自动退回静态图', async () => {
  // 没有 window.TMap:组件会插入 <script>,这里模拟它加载失败
  const api = mockApi({
    jsKey: 'js-key',
    points: [pointsReply({ points: pts([1, 101], [2, 102], [3, 103]), labels: ['1', '2', '3'] })],
    route: [staticReply({ image: IMAGE, labels: ['1', '2', '3'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())
  const script = await vi.waitFor(() => {
    const el = document.querySelector('script[src*="gljs"]')
    expect(el).not.toBeNull()
    return el!
  })
  expect(script.getAttribute('src')).toContain('key=js-key')
  script.dispatchEvent(new Event('error'))

  expect(await within(day1()).findByRole('img', { name: '第 1 天路线图' })).toBeInTheDocument()
  expect(api.sent('route')).toHaveLength(1)
  expect(badges()).toEqual(['1', '2', '3'])
})

test('交互地图画图时出错(接口和预期不一致等):不会让页面崩溃,退回静态图', async () => {
  const tmap = installFakeTMap()
  ;(window.TMap as unknown as { MultiMarker: unknown }).MultiMarker = class {
    constructor() {
      throw new Error('boom')
    }
  }
  const api = mockApi({
    jsKey: 'js-key',
    points: [pointsReply({ points: pts([1, 101], [2, 102], [3, 103]), labels: ['1', '2', '3'] })],
    route: [staticReply({ image: IMAGE, labels: ['1', '2', '3'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  expect(await within(day1()).findByRole('img', { name: '第 1 天路线图' })).toBeInTheDocument()
  expect(api.sent('route')).toHaveLength(1)
  expect(tmap.of('map')).toHaveLength(1)
})

test('配了代理地址:脚本地址里没有 Key,按手册先设置 _TMapSecurityConfig.serviceHost', async () => {
  mockApi({
    jsProxy: 'http://127.0.0.1:8080/_TMapService',
    points: [pointsReply({ points: pts([1, 101], [2, 102], [3, 103]), labels: ['1', '2', '3'] })],
  })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())

  const script = await vi.waitFor(() => {
    const el = document.querySelector('script[src*="gljs"]')
    expect(el).not.toBeNull()
    return el!
  })
  expect(script.getAttribute('src')).toBe('https://map.qq.com/api/gljs?v=1.exp') // 没有 key=
  expect((window as { _TMapSecurityConfig?: unknown })._TMapSecurityConfig).toEqual({
    serviceHost: 'http://127.0.0.1:8080/_TMapService',
  })
})

test('交互地图:一天只有一个地点时只画标记、不画折线,并缩放到这个点附近(不是缩到最大级别)', async () => {
  const tmap = installFakeTMap()
  mockApi({ jsKey: 'js-key', points: [pointsReply({ points: pts([30.646, 104.047]), labels: ['1'] })] })
  render(<ItineraryPanel itinerary={itinerary} />)
  const day2 = screen.getByRole('region', { name: '第 2 天' })

  await userEvent.click(toggle(day2))
  await vi.waitFor(() => expect(tmap.of('markers')).toHaveLength(1))

  const marks = (tmap.of('markers')[0].args[0] as { geometries: { id: string; position: { lat: number; lng: number } }[] }).geometries
  expect(marks.map((m) => [m.id, m.position.lat, m.position.lng])).toEqual([['1', 30.646, 104.047]])
  expect(tmap.of('polyline')).toHaveLength(0) // 折线至少要两个点
  expect(tmap.of('fitBounds')).toHaveLength(1)
  const [sw, ne] = [tmap.of('bounds')[0].args[0], tmap.of('bounds')[0].args[1]] as { lat: number; lng: number }[]
  expect(ne.lat - sw.lat).toBeGreaterThan(0.005) // 西南角和东北角不是同一个点:单点也有一个像样的视野
  expect(ne.lng - sw.lng).toBeGreaterThan(0.005)
  expect(sw.lat).toBeLessThan(30.646)
  expect(ne.lat).toBeGreaterThan(30.646)
})

test('交互地图:从一个点增加到两个点时,补上折线;减回一个点时清掉折线', async () => {
  const tmap = installFakeTMap()
  mockApi({
    jsKey: 'js-key',
    points: [
      pointsReply({ points: pts([1, 101]), labels: ['1'] }),
      pointsReply({ points: pts([1, 101], [2, 102]), labels: ['1', '2'] }),
      pointsReply({ points: pts([2, 102]), labels: ['1'] }),
    ],
  })
  const dayWith = (places: string[]): Itinerary => ({
    ...itinerary,
    days: [{ day: 1, items: places.map((place) => ({ period: 'morning' as const, place, description: '', source: 'map' as const })) }],
  })
  const { rerender } = render(<ItineraryPanel itinerary={dayWith(['A'])} />)
  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('markers')).toHaveLength(1))
  expect(tmap.of('polyline')).toHaveLength(0)

  rerender(<ItineraryPanel itinerary={dayWith(['A', 'B'])} />)
  await vi.waitFor(() => expect(tmap.of('polyline')).toHaveLength(1), { timeout: 3000 })
  expect(tmap.of('markers')).toHaveLength(1) // 标记图层还是同一个,只更新数据

  rerender(<ItineraryPanel itinerary={dayWith(['B'])} />)
  await vi.waitFor(() => expect(tmap.of('polylineSetGeometries')).toHaveLength(1), { timeout: 3000 })
  expect(tmap.of('polylineSetGeometries')[0].args[0]).toEqual([]) // 折线清空
})

test('交互地图:旋转已关掉,所以把右上角的指南针(旋转控件)也去掉,只留缩放', async () => {
  const tmap = installFakeTMap()
  mockApi({ jsKey: 'js-key', points: [pointsReply({ points: pts([1, 101], [2, 102], [3, 103]), labels: ['1', '2', '3'] })] })
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(toggle())
  await vi.waitFor(() => expect(tmap.of('map')).toHaveLength(1))

  expect(tmap.of('removeControl').map((c) => c.args[0])).toEqual(['rotation'])
})
