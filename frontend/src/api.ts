/**
 * 访问后端的统一入口。每个请求都带上:
 * - X-Client-Id:这个浏览器的随机标识。公开部署时后端按它隔离会话,别人看不到你的行程(ADR-0010)。
 * - X-Access-Code:访问口令(如果输过)。后端没开口令时这两个头都没人看,照常工作。
 * 后端回 401(要口令,或者口令不对了)时清掉存着的口令并通知界面弹出口令页。
 */

/** 留空(VITE_API_BASE_URL=)表示和页面同一个域名:docker-compose 里 nginx 把前端和后端放在一起。没设才用本机默认地址。 */
export const API_BASE_URL: string = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

const CODE_KEY = 'travel-agent:access-code'
const CLIENT_KEY = 'travel-agent:client-id'

let memoryClientId: string | null = null // localStorage 用不了(隐私模式等)时,至少本次页面内保持不变

function randomId(): string {
  // 不用 crypto.randomUUID:它只在 https 和 localhost 下才有,而演示站可能就是 http://IP
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

export function clientId(): string {
  try {
    const saved = localStorage.getItem(CLIENT_KEY)
    if (saved && /^[0-9a-f]{32}$/.test(saved)) return saved
    const fresh = randomId()
    localStorage.setItem(CLIENT_KEY, fresh)
    return fresh
  } catch {
    memoryClientId ??= randomId()
    return memoryClientId
  }
}

export function getAccessCode(): string | null {
  try {
    return localStorage.getItem(CODE_KEY)
  } catch {
    return null
  }
}

export function setAccessCode(code: string | null): void {
  try {
    if (code) localStorage.setItem(CODE_KEY, code)
    else localStorage.removeItem(CODE_KEY)
  } catch {
    // 存不了就每次刷新都要重新输入
  }
}

const listeners = new Set<() => void>()

/** 订阅「需要口令」;返回取消订阅的函数。 */
export function onAccessRequired(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers)
  headers.set('X-Client-Id', clientId())
  const code = getAccessCode()
  if (code) headers.set('X-Access-Code', code)
  const res = await fetch(`${API_BASE_URL}${path}`, { ...init, headers })
  if (res.status === 401) {
    setAccessCode(null)
    listeners.forEach((listener) => listener())
  }
  return res
}
