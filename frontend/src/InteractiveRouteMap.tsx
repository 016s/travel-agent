import { useEffect, useRef, useState } from 'react'

import type { LatLng } from './routeMap'
import { loadTMap } from './tmap'
import type { TMapAccess, TMapMap, TMapMarkers, TMapNamespace, TMapPolyline } from './tmap'

/** 图上的编号标记:红色圆点加白色数字,和面板里条目前的编号徽标同一个样子 */
function badge(label: string): string {
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28">' +
    '<circle cx="14" cy="14" r="12" fill="#d93f3f" stroke="#fff" stroke-width="2"/>' +
    `<text x="14" y="19" font-size="14" font-weight="700" text-anchor="middle" fill="#fff" font-family="sans-serif">${label}</text>` +
    '</svg>'
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
}

type Stop = { text: string; lat: number; lng: number }

/** 要画的点:有坐标、有编号(0-9、A-Z)的,按地名顺序 */
function stopsOf(points: (LatLng | null)[], labels: (string | null)[]): Stop[] {
  return points.flatMap((p, i) => {
    const text = labels[i]
    return p && text && /^[0-9A-Z]$/.test(text) ? [{ text, lat: p.lat, lng: p.lng }] : []
  })
}

/** 同样的点(坐标、编号、顺序都一样)的指纹:重复渲染时不重画、不抢用户拖到的视角 */
const fingerprint = (stops: Stop[]) => stops.map((s) => `${s.text}@${s.lat},${s.lng}`).join('|')

type Layers = { map: TMapMap; markers: TMapMarkers | null; line: TMapPolyline | null; drawn: string }

/** 只有一个点时,以它为中心取这么大的一块(度,约 1 公里):fitBounds 对「面积为零」的范围会缩放到最大级别 */
const SINGLE_POINT_SPAN = 0.01

function shapesOf(TMap: TMapNamespace, stops: Stop[]) {
  const position = (s: Stop) => new TMap.LatLng(s.lat, s.lng)
  return {
    lineStyles: { route: new TMap.PolylineStyle({ color: '#1E5AD2', width: 4, lineCap: 'round' }) },
    lineGeometries: [{ id: 'route', styleId: 'route', paths: stops.map(position) }],
    markerStyles: Object.fromEntries(
      stops.map((s) => [
        s.text,
        new TMap.MarkerStyle({ width: 28, height: 28, anchor: { x: 14, y: 14 }, src: badge(s.text) }),
      ]),
    ),
    markerGeometries: stops.map((s) => ({ id: s.text, styleId: s.text, position: position(s) })),
  }
}

/**
 * 可拖动、可缩放的路线图(腾讯地图 JavaScript API GL,接口照参考手册)。
 * points 和 labels 与当天的地名一一对应:没有坐标或没有编号的不画;点之间是直线,不是真实道路;
 * 只有一个点时只标出它在哪(没有折线)。
 * 地图和两个图层只建一次;点变了(用户调整了顺序、增删了条目)就用 setGeometries 更新数据并重新缩放到
 * 刚好装下所有点,不销毁重建,所以更新时不闪。点没变就什么都不做,不会把用户拖到的视角抢回去。
 * 脚本加载失败、或者画图时出错,都调用 onUnavailable,由上层退回静态图。
 */
export default function InteractiveRouteMap({
  access,
  points,
  labels,
  label,
  onUnavailable,
}: {
  access: TMapAccess
  points: (LatLng | null)[]
  labels: (string | null)[]
  label: string
  onUnavailable: () => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const layers = useRef<Layers | null>(null)
  const [ready, setReady] = useState(false)
  const unavailable = useRef(onUnavailable)
  useEffect(() => {
    unavailable.current = onUnavailable
  })
  // access 是对象,每次渲染都是新的:用它的内容当依赖
  const accessId = 'proxy' in access ? `proxy:${access.proxy}` : `key:${access.key}`

  // 建地图;收起或换访问方式时销毁
  useEffect(() => {
    let cancelled = false
    loadTMap(access)
      .then((TMap) => {
        if (cancelled || !box.current) return
        const map = new TMap.Map(box.current, {
          center: new TMap.LatLng(35.86, 104.19),
          zoom: 4,
          // 只留拖动和缩放:路线图不需要旋转、倾斜(默认的 3D 视图可以旋转倾斜,容易把用户搞晕)。
          // 不用 viewMode: '2D':手册只说 2D「不可拖拽旋转」,没写清平移是否可用,不拿用户要的拖动冒险
          rotatable: false,
          pitchable: false,
          // 内置深色样式,和页面配色一致;手册说它与 key 无关、不需要在控制台配置
          mapStyleId: 'DARK',
        })
        // 旋转已经关掉了,右上角的指南针就没用了(还会让人以为能转);缩放按钮保留
        map.removeControl(TMap.constants.DEFAULT_CONTROL_ID.ROTATION)
        layers.current = { map, markers: null, line: null, drawn: '' }
        setReady(true)
      })
      .catch(() => {
        if (!cancelled) unavailable.current()
      })
    return () => {
      cancelled = true
      const l = layers.current
      layers.current = null
      setReady(false)
      try {
        // 手册:MultiMarker 没有 destroy,从地图上摘掉;折线和地图有 destroy
        l?.markers?.setMap(null)
        l?.line?.destroy()
        l?.map.destroy()
      } catch {
        // 清理时出错不能再影响页面
      }
    }
    // access 的内容已经体现在 accessId 里
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accessId])

  // 画标记和折线
  useEffect(() => {
    const l = layers.current
    const TMap = window.TMap
    if (!ready || !l || !TMap) return
    try {
      const stops = stopsOf(points, labels)
      const print = fingerprint(stops)
      if (print === l.drawn) return // 点没变:不重画,也不动用户的视角
      l.drawn = print
      if (stops.length === 0) {
        l.markers?.setGeometries([])
        l.line?.setGeometries([])
        return
      }
      const shapes = shapesOf(TMap, stops)
      // 标记有一个点就画;折线至少要两个点(腾讯文档),一个点只标出它在哪
      if (!l.markers) {
        l.markers = new TMap.MultiMarker({
          map: l.map,
          styles: shapes.markerStyles,
          geometries: shapes.markerGeometries,
        })
      } else {
        l.markers.setStyles(shapes.markerStyles).setGeometries(shapes.markerGeometries)
      }
      if (stops.length >= 2) {
        if (!l.line) {
          l.line = new TMap.MultiPolyline({ map: l.map, styles: shapes.lineStyles, geometries: shapes.lineGeometries })
        } else {
          l.line.setGeometries(shapes.lineGeometries)
        }
      } else {
        l.line?.setGeometries([])
      }
      const first = stops[0]
      const half = stops.length === 1 ? SINGLE_POINT_SPAN / 2 : 0
      const bounds = new TMap.LatLngBounds(
        new TMap.LatLng(first.lat - half, first.lng - half),
        new TMap.LatLng(first.lat + half, first.lng + half),
      )
      stops.slice(1).forEach((s) => bounds.extend(new TMap.LatLng(s.lat, s.lng)))
      l.map.fitBounds(bounds, { padding: 48 })
    } catch {
      // 腾讯的接口和预期不一致(版本变了、参数不对):别让页面崩掉,退回静态图
      unavailable.current()
    }
  }, [ready, points, labels])

  return <div ref={box} className="day-map-canvas" aria-label={label} />
}
