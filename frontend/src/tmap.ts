/** 腾讯地图 JavaScript API GL(可拖动、缩放的交互地图)的最小类型声明和脚本加载。
 *
 * 声明只包含本项目用到的类和方法,且严格照「api-docs/腾讯地图JavaScriptGL_Markdown」参考手册:
 * 手册里没有的方法(比如 MultiMarker.destroy)这里就不声明,调用会在编译时报错。
 * 脚本从 map.qq.com 加载;Key 的给法见 loadTMap。 */

type Options = Record<string, unknown>

export interface TMapLatLng {
  getLat(): number
  getLng(): number
}

export interface TMapBounds {
  extend(point: TMapLatLng): TMapBounds
}

/** 点标记图层。手册里没有 destroy:不用时 setMap(null) 从地图上摘掉 */
export interface TMapMarkers {
  setGeometries(geometries: unknown[]): TMapMarkers
  setStyles(styles: Record<string, unknown>): TMapMarkers
  setMap(map: TMapMap | null): TMapMarkers
}

/** 折线图层。手册里有 destroy */
export interface TMapPolyline {
  setGeometries(geometries: unknown[]): TMapPolyline
  setStyles(styles: Record<string, unknown>): TMapPolyline
  destroy(): void
}

export interface TMapMap {
  destroy(): void
  fitBounds(bounds: TMapBounds, options?: Options): TMapMap
  /** 移除默认控件,id 见 TMap.constants.DEFAULT_CONTROL_ID(手册 09_控件) */
  removeControl(id: string): TMapMap
}

export interface TMapNamespace {
  Map: new (el: HTMLElement, options: Options) => TMapMap
  LatLng: new (lat: number, lng: number) => TMapLatLng
  LatLngBounds: new (southWest: TMapLatLng, northEast: TMapLatLng) => TMapBounds
  MultiMarker: new (options: Options) => TMapMarkers
  MultiPolyline: new (options: Options) => TMapPolyline
  MarkerStyle: new (options: Options) => unknown
  PolylineStyle: new (options: Options) => unknown
  constants: { DEFAULT_CONTROL_ID: { ROTATION: string } }
}

declare global {
  interface Window {
    TMap?: TMapNamespace
  }
}

/** 浏览器里加载腾讯地图脚本用的访问 Key(和后端地图工具共用 TENCENT_MAP_KEY) */
export type TMapAccess = { key: string }

const SCRIPT_TIMEOUT_MS = 15_000
let loading: Promise<TMapNamespace> | null = null

/**
 * 加载腾讯地图脚本。已经加载过就直接用;失败(网络、超时、脚本没有定义 TMap)时拒绝,下次可以重试。
 * 脚本地址里带 key(和后端地图工具共用 TENCENT_MAP_KEY):这把 Key 会出现在浏览器里,
 * 要在腾讯位置服务控制台给它设域名白名单。
 */
export function loadTMap(access: TMapAccess): Promise<TMapNamespace> {
  if (window.TMap) return Promise.resolve(window.TMap)
  if (loading) return loading
  loading = new Promise<TMapNamespace>((resolve, reject) => {
    const script = document.createElement('script')
    const fail = (reason: string) => {
      clearTimeout(timer)
      script.remove()
      reject(new Error(reason))
    }
    const timer = setTimeout(() => fail('腾讯地图脚本加载超时'), SCRIPT_TIMEOUT_MS)
    script.src = `https://map.qq.com/api/gljs?v=1.exp&key=${encodeURIComponent(access.key)}`
    script.async = true
    script.onload = () => {
      clearTimeout(timer)
      if (window.TMap) resolve(window.TMap)
      else fail('腾讯地图脚本没有提供 TMap')
    }
    script.onerror = () => fail('腾讯地图脚本加载失败')
    document.head.appendChild(script)
  }).catch((e: unknown) => {
    loading = null
    throw e
  })
  return loading
}
