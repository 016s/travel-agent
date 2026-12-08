/** 每天的路线图:向后端要数据,并按天缓存。
 *
 * 有两种形态,由后端是否配了浏览器地图的访问方式(TENCENT_MAP_JS_PROXY 或 TENCENT_MAP_JS_KEY)决定:
 * - 配了:后端只给坐标和编号,浏览器里画可拖动、缩放的交互地图(腾讯 JavaScript API);
 * - 没配,或者交互地图加载失败:后端画一张静态图(腾讯静态图,Key 不出后端),前端只显示图片。 */
import { useCallback, useRef, useState } from 'react'

import { API_BASE_URL } from './conversations'
import type { TMapAccess } from './tmap'

export type LatLng = { lat: number; lng: number }

export type RouteMapResult = {
  /** 静态图(data URL);交互地图或画不出来时为 null */
  image: string | null
  /** 交互地图用的坐标,和地名一一对应,定位不到的是 null;静态图时为 null */
  points: (LatLng | null)[] | null
  /** 交互地图在浏览器里怎么加载腾讯地图脚本(带 Key 或走代理);有 points 时才有 */
  access: TMapAccess | null
  /** 和请求里的地名一一对应:画出来的是编号,没画的是 null */
  labels: (string | null)[]
  /** 画不出来时的原因 */
  message: string | null
  attribution: string
}

/** 一天的路线图状态 */
export type DayMap = {
  open: boolean
  /** result 对应的请求内容(城市 + 按显示顺序的地名)。和当前内容不同,说明行程在出图之后改过 */
  key: string | null
  result: RouteMapResult | null
  /** 正在请求的内容;null = 没有请求在进行 */
  requested: string | null
}

const EMPTY: DayMap = { open: false, key: null, result: null, requested: null }

export const routeMapKey = (city: string, places: string[]): string => JSON.stringify([city, places])

function failed(places: string[], message: string): RouteMapResult {
  return { image: null, points: null, access: null, labels: places.map(() => null), message, attribution: '' }
}

/** 浏览器里加载腾讯地图的方式:代理优先(Key 不进浏览器),其次是单独的浏览器 Key。读不到都当作没有,走静态图。 */
async function fetchAccess(): Promise<TMapAccess | null> {
  try {
    const res = await fetch(`${API_BASE_URL}/api/map/config`)
    if (!res.ok) return null
    const body = (await res.json()) as { js_key?: unknown; js_proxy?: unknown }
    if (typeof body.js_proxy === 'string' && body.js_proxy) return { proxy: body.js_proxy }
    if (typeof body.js_key === 'string' && body.js_key) return { key: body.js_key }
    return null
  } catch {
    return null
  }
}

type Posted = { body: Record<string, unknown> } | { error: string }

async function post(path: string, city: string, places: string[]): Promise<Posted> {
  let res: Response
  try {
    res = await fetch(`${API_BASE_URL}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ city, places }),
    })
  } catch {
    return { error: '无法连接后端,请稍后重试' }
  }
  if (!res.ok) {
    let detail = ''
    try {
      const body: unknown = await res.json()
      if (typeof body === 'object' && body !== null && typeof (body as { detail?: unknown }).detail === 'string') {
        detail = (body as { detail: string }).detail
      }
    } catch {
      // 不是 JSON 就用通用说法
    }
    return { error: detail || `路线图暂时无法生成(HTTP ${res.status})` }
  }
  try {
    const body: unknown = await res.json()
    if (typeof body !== 'object' || body === null) throw new Error('bad shape')
    return { body: body as Record<string, unknown> }
  } catch {
    return { error: '后端返回了无法识别的路线图' }
  }
}

const isLatLng = (v: unknown): v is LatLng =>
  typeof v === 'object' &&
  v !== null &&
  typeof (v as LatLng).lat === 'number' &&
  typeof (v as LatLng).lng === 'number'

/**
 * 向后端要一天的路线图。不抛异常:任何失败都是「没有图 + 一句原因」,不影响行程显示。
 * interactive 为 false 时(交互地图已经加载失败过)不再尝试交互地图,直接要静态图。
 */
export async function fetchRouteMap(city: string, places: string[], interactive = true): Promise<RouteMapResult> {
  const access = interactive ? await fetchAccess() : null
  const posted = await post(access ? '/api/map/points' : '/api/map/route', city, places)
  if ('error' in posted) return failed(places, posted.error)
  const { body } = posted
  const labels = body.labels
  const validLabels =
    Array.isArray(labels) && labels.length === places.length && labels.every((l) => l === null || typeof l === 'string')
  if (!validLabels) return failed(places, '后端返回了无法识别的路线图')
  const message = typeof body.message === 'string' ? body.message : null
  const attribution = typeof body.attribution === 'string' ? body.attribution : ''
  if (access) {
    const points = body.points
    if (!Array.isArray(points) || points.length !== places.length || !points.every((p) => p === null || isLatLng(p))) {
      return failed(places, '后端返回了无法识别的路线图')
    }
    return { image: null, points: points as (LatLng | null)[], access, labels: labels as (string | null)[], message, attribution }
  }
  if (body.image !== null && typeof body.image !== 'string') return failed(places, '后端返回了无法识别的路线图')
  return {
    image: (body.image as string | null) ?? null,
    points: null,
    access: null,
    labels: labels as (string | null)[],
    message,
    attribution,
  }
}

/**
 * 各天路线图的状态。id 是「目的地 + 第几天」:换了行程(目的地不同)就是全新的状态。
 * 只在用户点开时才请求,同一天内容没变就用缓存;展开着的那天,行程改动后由 DayRouteMap 自动重新请求。
 */
export function useRouteMaps() {
  const [maps, setMaps] = useState<Record<string, DayMap>>({})
  // 交互地图加载失败过:之后都直接用静态图,不再反复尝试
  const interactive = useRef(true)

  const load = useCallback((id: string, city: string, places: string[]) => {
    const key = routeMapKey(city, places)
    setMaps((m) => ({ ...m, [id]: { ...(m[id] ?? EMPTY), requested: key } }))
    void fetchRouteMap(city, places, interactive.current).then((result) =>
      setMaps((m) => {
        const current = m[id]
        // 期间又发起了新的请求(用户接着改了行程):这次的结果作废
        if (!current || current.requested !== key) return m
        return { ...m, [id]: { ...current, key, result, requested: null } }
      }),
    )
  }, [])

  const interactiveFailed = useCallback(
    (id: string, city: string, places: string[]) => {
      interactive.current = false
      load(id, city, places)
    },
    [load],
  )

  const toggle = useCallback(
    (id: string, city: string, places: string[]) => {
      const current = maps[id] ?? EMPTY
      const opening = !current.open
      setMaps((m) => ({ ...m, [id]: { ...(m[id] ?? EMPTY), open: opening } }))
      if (opening && !current.result && current.requested === null) load(id, city, places)
    },
    [maps, load],
  )

  return { maps, toggle, load, interactiveFailed }
}
