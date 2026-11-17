import { render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'

import BackendStatus from './BackendStatus'

afterEach(() => {
  vi.unstubAllGlobals()
})

test('后端健康检查正常时显示已连接', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: 'ok' }), { status: 200 }),
    ),
  )

  render(<BackendStatus />)

  expect(await screen.findByText('后端已连接')).toBeInTheDocument()
})

test('后端不可达时显示未连接', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))

  render(<BackendStatus />)

  expect(await screen.findByText('后端未连接')).toBeInTheDocument()
})
