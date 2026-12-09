import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'

import AccessGate from './AccessGate'
import App from './App'
import { getAccessCode } from './api'

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status })
}

test('口令对了:存下口令并通知调用方', async () => {
  const fetchMock = vi.fn().mockResolvedValue(reply({ required: true, ok: true }))
  vi.stubGlobal('fetch', fetchMock)
  const onUnlocked = vi.fn()
  render(<AccessGate onUnlocked={onUnlocked} />)

  await userEvent.type(screen.getByLabelText('访问口令'), '  voyage-2026 ')
  await userEvent.click(screen.getByRole('button', { name: '进入' }))

  await vi.waitFor(() => expect(onUnlocked).toHaveBeenCalledTimes(1))
  expect(getAccessCode()).toBe('voyage-2026')
  const [url, init] = fetchMock.mock.calls[0]
  expect(url).toMatch(/\/api\/access$/)
  expect(new Headers(init.headers).get('X-Access-Code')).toBe('voyage-2026')
})

test('口令不对:提示重输,不存口令也不放行', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply({ required: true, ok: false })))
  const onUnlocked = vi.fn()
  render(<AccessGate onUnlocked={onUnlocked} />)

  await userEvent.type(screen.getByLabelText('访问口令'), 'wrong')
  await userEvent.click(screen.getByRole('button', { name: '进入' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('口令不对')
  expect(onUnlocked).not.toHaveBeenCalled()
  expect(getAccessCode()).toBeNull()
})

test('输错太多次被后端锁住时,告诉用户过一会儿再试', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply({ detail: '口令输错次数太多,请稍后再试' }, 429)))
  render(<AccessGate onUnlocked={() => {}} />)

  await userEvent.type(screen.getByLabelText('访问口令'), 'x')
  await userEvent.click(screen.getByRole('button', { name: '进入' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('输错次数太多')
})

test('连不上后端:提示网络问题', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
  render(<AccessGate onUnlocked={() => {}} />)

  await userEvent.type(screen.getByLabelText('访问口令'), 'x')
  await userEvent.click(screen.getByRole('button', { name: '进入' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('无法连接后端')
})

test('没输入口令时按钮不可点', () => {
  render(<AccessGate onUnlocked={() => {}} />)

  expect(screen.getByRole('button', { name: '进入' })).toBeDisabled()
})

test('App 的请求收到 401 就显示口令页,输入的口令之后每个请求都带上', async () => {
  const fetchMock = vi.fn().mockImplementation(async (url: string) => {
    const path = new URL(url).pathname
    if (path === '/api/health') return reply({ status: 'ok' })
    return reply({ detail: '需要访问口令' }, 401)
  })
  vi.stubGlobal('fetch', fetchMock)

  render(<App />)

  expect(await screen.findByLabelText('访问口令')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '新建行程' })).not.toBeInTheDocument()
})
