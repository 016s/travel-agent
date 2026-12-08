import { useEffect, useRef } from 'react'

import InteractiveRouteMap from './InteractiveRouteMap'
import type { DayMap } from './routeMap'

/** 行程改动后,隔多久自动按新顺序重新生成(连续改动只重画一次) */
export const AUTO_REFRESH_MS = 400

/**
 * 一天的路线图:折叠条 + 展开后的地图。图上的编号和条目前面的编号对应(由 ItineraryPanel 画)。
 * 展开着的时候,行程一改(调顺序、增删条目、改地点),地图自动按新的顺序重画,不用手动点。
 */
export default function DayRouteMap({
  day,
  map,
  currentKey,
  places,
  onToggle,
  onLoad,
  onUnavailable,
}: {
  day: number
  map: DayMap | undefined
  /** 当前行程内容对应的请求内容;和 map.key 不同说明出图之后行程改过 */
  currentKey: string
  /** 这一天按面板显示顺序的地名,空的是还没填标题的条目 */
  places: string[]
  onToggle: () => void
  onLoad: () => void
  /** 交互地图加载失败:由上层改用静态图 */
  onUnavailable: () => void
}) {
  const open = map?.open ?? false
  const result = map?.result ?? null
  const loading = (map?.requested ?? null) !== null
  const outdated = open && !loading && result !== null && map?.key !== currentKey

  const reload = useRef(onLoad)
  useEffect(() => {
    reload.current = onLoad
  })
  useEffect(() => {
    if (!outdated) return
    const timer = setTimeout(() => reload.current(), AUTO_REFRESH_MS)
    return () => clearTimeout(timer)
  }, [outdated, currentKey])

  const interactive = result?.points != null && result.access != null
  const hasMap = interactive || !!result?.image
  const unlocated =
    result && map?.key === currentKey ? result.labels.filter((label, i) => label === null && places[i]).length : 0
  const named = places.filter(Boolean).length
  const mapLabel = `第 ${day} 天路线图`

  return (
    <div className="day-map">
      <button type="button" className="day-map-toggle" aria-expanded={open} onClick={onToggle}>
        <span aria-hidden="true">{open ? '▾' : '▸'}</span> 路线图 <small>{named} 个地点</small>
      </button>
      {open && (
        <div className="day-map-body">
          {result && hasMap && (
            <figure className={loading && !interactive ? 'is-updating' : undefined}>
              {interactive ? (
                <InteractiveRouteMap
                  access={result.access!}
                  points={result.points!}
                  labels={result.labels}
                  label={`${mapLabel}(可拖动、缩放)`}
                  onUnavailable={onUnavailable}
                />
              ) : (
                <img src={result.image!} alt={mapLabel} />
              )}
              <figcaption>
                {result.attribution && <span>{result.attribution}</span>}
                {unlocated > 0 && <span>{unlocated} 个地点未能定位,图上没有画出</span>}
                {loading && <span>正在更新路线图…</span>}
              </figcaption>
            </figure>
          )}
          {loading && !hasMap && <p className="day-map-message">正在生成路线图…</p>}
          {!loading && result && !hasMap && (
            <>
              <p className="day-map-message">{result.message ?? '路线图暂时画不出来'}</p>
              <button type="button" className="btn btn-sm" onClick={onLoad}>
                重试
              </button>
            </>
          )}
        </div>
      )}
    </div>
  )
}
