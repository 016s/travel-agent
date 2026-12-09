import { afterEach, beforeEach, expect, test, vi } from 'vitest'

import { apiFetch, clientId, getAccessCode, onAccessRequired, setAccessCode } from './api'

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function stubFetch(status = 200) {
  const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status }))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

test('浏览器标识是 32 位十六进制,生成一次后一直不变', () => {
  const first = clientId()

  expect(first).toMatch(/^[0-9a-f]{32}$/)
  expect(clientId()).toBe(first)
  expect(localStorage.getItem('travel-agent:client-id')).toBe(first)
})

test('存着的标识格式不对时重新生成', () => {
  localStorage.setItem('travel-agent:client-id', 'not-valid')

  expect(clientId()).toMatch(/^[0-9a-f]{32}$/)
})

test('localStorage 用不了时标识在本次页面内保持不变', () => {
  vi.stubGlobal('localStorage', {
    getItem: () => {
      throw new Error('denied')
    },
    setItem: () => {
      throw new Error('denied')
    },
    removeItem: () => {},
  })

  expect(clientId()).toBe(clientId())
  expect(clientId()).toMatch(/^[0-9a-f]{32}$/)
})

test('每个请求都带浏览器标识;输过口令就带口令,没输过就不带', async () => {
  const fetchMock = stubFetch()

  await apiFetch('/api/conversations')
  let [url, init] = fetchMock.mock.calls[0]
  expect(url).toMatch(/\/api\/conversations$/)
  expect(new Headers(init.headers).get('X-Client-Id')).toBe(clientId())
  expect(new Headers(init.headers).has('X-Access-Code')).toBe(false)

  setAccessCode('voyage-2026')
  await apiFetch('/api/conversations')
  ;[, init] = fetchMock.mock.calls[1]
  expect(new Headers(init.headers).get('X-Access-Code')).toBe('voyage-2026')
})

test('调用方自己的请求头和其余参数原样保留', async () => {
  const fetchMock = stubFetch()

  await apiFetch('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"a":1}' })

  const [, init] = fetchMock.mock.calls[0]
  expect(init.method).toBe('POST')
  expect(init.body).toBe('{"a":1}')
  expect(new Headers(init.headers).get('Content-Type')).toBe('application/json')
})

test('收到 401:清掉存着的口令,并通知界面弹出口令页', async () => {
  setAccessCode('old-code')
  stubFetch(401)
  const listener = vi.fn()
  const off = onAccessRequired(listener)

  const res = await apiFetch('/api/conversations')

  expect(res.status).toBe(401)
  expect(getAccessCode()).toBeNull()
  expect(listener).toHaveBeenCalledTimes(1)
  off()
})

test('其他状态码不会弹出口令页,取消订阅后也不再通知', async () => {
  const listener = vi.fn()
  const off = onAccessRequired(listener)

  stubFetch(429)
  await apiFetch('/api/chat')
  stubFetch(500)
  await apiFetch('/api/chat')
  expect(listener).not.toHaveBeenCalled()

  off()
  stubFetch(401)
  await apiFetch('/api/chat')
  expect(listener).not.toHaveBeenCalled()
})
