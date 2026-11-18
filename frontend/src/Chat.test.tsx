import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'

import Chat from './Chat'

afterEach(() => {
  vi.unstubAllGlobals()
})

function sseResponse(chunks: string[]) {
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    start(controller) {
      for (const c of chunks) controller.enqueue(encoder.encode(c))
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

test('发送消息后显示用户消息和流式回复', async () => {
  const fetchMock = vi.fn().mockResolvedValue(
    sseResponse([
      'event: delta\ndata: {"text":"你好,"}\n\n',
      // 事件被拆成两个网络块,解析器必须能拼接
      'event: delta\ndata: {"text":"我是旅游',
      '助手"}\n\nevent: done\ndata: {}\n\n',
    ]),
  )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByText('你好,我是旅游助手')).toBeInTheDocument()
  expect(screen.getByText('你好')).toBeInTheDocument()

  const [url, init] = fetchMock.mock.calls[0]
  expect(url).toMatch(/\/api\/chat$/)
  expect(JSON.parse(init.body)).toEqual({
    messages: [{ role: 'user', content: '你好' }],
  })
})

test('第二轮请求会带上之前的对话历史', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      sseResponse(['event: delta\ndata: {"text":"几天?"}\n\nevent: done\ndata: {}\n\n']),
    )
    .mockResolvedValueOnce(
      sseResponse(['event: delta\ndata: {"text":"好"}\n\nevent: done\ndata: {}\n\n']),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '去成都')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('几天?')
  await userEvent.type(screen.getByRole('textbox'), '三天')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('好')

  expect(JSON.parse(fetchMock.mock.calls[1][1].body).messages).toEqual([
    { role: 'user', content: '去成都' },
    { role: 'assistant', content: '几天?' },
    { role: 'user', content: '三天' },
  ])
})

test('后端返回 error 事件时显示错误提示', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      sseResponse(['event: error\ndata: {"message":"上游中断"}\n\n']),
    ),
  )

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('上游中断')
})

test('后端不可达时显示错误提示', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('无法连接后端')
})
