import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'

import App from './App'

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
  delete document.documentElement.dataset.theme
})

const CHENGDU = {
  id: 'c1',
  title: '想去成都玩三天',
  updated_at: '2026-11-18T10:00:00Z',
  messages: [
    { role: 'user', content: '想去成都玩三天' },
    { role: 'assistant', content: '已为你安排成都行程' },
  ],
  itinerary: { destination: '成都', assumptions: [], days: [] },
}
const XIAN = {
  id: 'c2',
  title: '西安周末游',
  updated_at: '2026-11-17T10:00:00Z',
  messages: [{ role: 'user', content: '西安周末游' }],
  itinerary: null,
}

function json(body: unknown, status = 200) {
  return new Response(status === 204 ? null : JSON.stringify(body), { status })
}

function sseDone(text: string, conversationId?: string) {
  const created = conversationId
    ? `event: conversation\ndata: ${JSON.stringify({ id: conversationId })}\n\n`
    : ''
  return new Response(
    `${created}event: delta\ndata: ${JSON.stringify({ text })}\n\nevent: done\ndata: {}\n\n`,
    { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
  )
}

/** 模拟后端:按路径和方法分发,并记录所有调用。 */
function mockBackend(initial = [CHENGDU, XIAN], chatResponse?: () => Response) {
  const store = new Map(initial.map((c) => [c.id, c]))
  const calls: { method: string; path: string; body?: any }[] = []
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const path = new URL(url).pathname
    const method = init?.method ?? 'GET'
    const body = init?.body ? JSON.parse(init.body as string) : undefined
    calls.push({ method, path, body })
    if (path === '/api/health') return json({ status: 'ok' })
    if (path === '/api/chat' && chatResponse) return chatResponse()
    if (path === '/api/chat') return sseDone('收到', body.create_conversation ? 'new1' : undefined)
    if (path === '/api/conversations' && method === 'GET') {
      return json([...store.values()].map(({ id, title, updated_at }) => ({ id, title, updated_at })))
    }
    if (path === '/api/conversations' && method === 'POST') {
      const c = { id: 'new1', title: '新行程', updated_at: 'now', messages: [], itinerary: null }
      store.set(c.id, c)
      return json(c, 201)
    }
    const id = path.split('/').pop()!
    if (method === 'GET') return store.has(id) ? json(store.get(id)) : json({ detail: '行程不存在' }, 404)
    if (method === 'DELETE') {
      store.delete(id)
      return json(null, 204)
    }
    return json({}, 404)
  })
  vi.stubGlobal('fetch', fetchMock)
  return { calls }
}

test('显示历史行程列表,点开后恢复对话和行程,并能继续对话', async () => {
  const { calls } = mockBackend()
  render(<App />)

  const history = await screen.findByRole('navigation', { name: '历史行程' })
  expect(await within(history).findByText('想去成都玩三天')).toBeInTheDocument()
  expect(within(history).getByText('西安周末游')).toBeInTheDocument()

  await userEvent.click(within(history).getByRole('button', { name: /^想去成都玩三天/ }))

  expect(await screen.findByText('已为你安排成都行程')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '成都行程' })).toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox'), '加一天')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByText('收到')).toBeInTheDocument()
  const chat = calls.find((c) => c.path === '/api/chat')!
  expect(chat.body.conversation_id).toBe('c1')
  expect(chat.body.create_conversation).toBeUndefined()
  expect(chat.body.messages.at(-1)).toEqual({ role: 'user', content: '加一天' })
  expect(chat.body.messages).toHaveLength(3)
  expect(chat.body.itinerary.destination).toBe('成都')
})

test('新建行程清空当前对话,首次发送才创建会话,已有行程不受影响', async () => {
  const { calls } = mockBackend()
  render(<App />)
  const history = await screen.findByRole('navigation', { name: '历史行程' })
  await userEvent.click(await within(history).findByRole('button', { name: /^想去成都玩三天/ }))
  await screen.findByText('已为你安排成都行程')

  await userEvent.click(screen.getByRole('button', { name: /新建行程/ }))

  expect(screen.queryByText('已为你安排成都行程')).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '成都行程' })).not.toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox'), '想去杭州')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('收到')

  // 新会话由聊天请求本身创建,前端不单独调用创建接口
  expect(calls.some((c) => c.method === 'POST' && c.path === '/api/conversations')).toBe(false)
  const first = calls.find((c) => c.path === '/api/chat')!
  expect(first.body.create_conversation).toBe(true)
  expect(first.body.conversation_id).toBeUndefined()
  expect(first.body.messages).toEqual([{ role: 'user', content: '想去杭州' }])
  expect(first.body.itinerary).toBeUndefined()

  // 拿到后端告知的 id 之后,后续消息都发到这个会话
  await userEvent.type(screen.getByRole('textbox'), '再加一天')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await vi.waitFor(() => expect(calls.filter((c) => c.path === '/api/chat')).toHaveLength(2))
  const second = calls.filter((c) => c.path === '/api/chat')[1]
  expect(second.body.conversation_id).toBe('new1')
  expect(second.body.create_conversation).toBeUndefined()
  expect(calls.some((c) => c.method === 'DELETE')).toBe(false)
})

test('删除历史行程后从列表消失;删除当前打开的行程会清空对话', async () => {
  const { calls } = mockBackend()
  render(<App />)
  const history = await screen.findByRole('navigation', { name: '历史行程' })
  await userEvent.click(await within(history).findByRole('button', { name: /^想去成都玩三天/ }))
  await screen.findByText('已为你安排成都行程')

  await userEvent.click(within(history).getByRole('button', { name: '删除 西安周末游' }))
  await vi.waitFor(() => expect(within(history).queryByText('西安周末游')).not.toBeInTheDocument())
  expect(screen.getByText('已为你安排成都行程')).toBeInTheDocument()

  await userEvent.click(within(history).getByRole('button', { name: '删除 想去成都玩三天' }))
  await vi.waitFor(() => expect(screen.queryByText('已为你安排成都行程')).not.toBeInTheDocument())
  expect(calls.filter((c) => c.method === 'DELETE').map((c) => c.path)).toEqual([
    '/api/conversations/c2',
    '/api/conversations/c1',
  ])
})

test('回复还在流式输出时切换到别的行程,侧栏高亮不会被旧的聊天抢走', async () => {
  const encoder = new TextEncoder()
  let stream!: ReadableStreamDefaultController<Uint8Array>
  const pending = new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        stream = controller
      },
    }),
    { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
  )
  const { calls } = mockBackend([CHENGDU, XIAN], () => pending)
  render(<App />)
  const history = await screen.findByRole('navigation', { name: '历史行程' })
  await within(history).findByText('西安周末游')

  await userEvent.type(screen.getByRole('textbox'), '想去杭州')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await vi.waitFor(() => expect(calls.some((c) => c.path === '/api/chat')).toBe(true))

  // 回复还没开始,用户切到西安
  await userEvent.click(within(history).getByRole('button', { name: /^西安周末游/ }))
  await within(screen.getByRole('list', { name: '对话' })).findByText('西安周末游')

  // 旧的聊天这时才收到新会话的 id 并结束
  const listCalls = calls.filter((c) => c.method === 'GET' && c.path === '/api/conversations').length
  stream.enqueue(
    encoder.encode(
      'event: conversation' + String.fromCharCode(10) + 'data: {"id":"new1"}' + String.fromCharCode(10, 10) +
        'event: delta' + String.fromCharCode(10) + 'data: {"text":"x"}' + String.fromCharCode(10, 10) +
        'event: done' + String.fromCharCode(10) + 'data: {}' + String.fromCharCode(10, 10),
    ),
  )
  stream.close()
  await vi.waitFor(() =>
    expect(calls.filter((c) => c.method === 'GET' && c.path === '/api/conversations').length).toBeGreaterThan(
      listCalls,
    ),
  )

  expect(within(history).getByRole('button', { name: /^西安周末游/ })).toHaveAttribute(
    'aria-current',
    'true',
  )
})

test('历史行程侧栏可以收起和展开,不影响当前对话', async () => {
  mockBackend()
  render(<App />)
  const history = await screen.findByRole('navigation', { name: '历史行程' })
  await userEvent.click(await within(history).findByRole('button', { name: /^想去成都玩三天/ }))
  await screen.findByText('已为你安排成都行程')

  const toggle = screen.getByRole('button', { name: '收起历史行程' })
  expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await userEvent.click(toggle)

  expect(screen.queryByRole('navigation', { name: '历史行程' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '展开历史行程' })).toHaveAttribute('aria-expanded', 'false')
  expect(screen.getByText('已为你安排成都行程')).toBeInTheDocument()

  await userEvent.click(screen.getByRole('button', { name: '展开历史行程' }))

  const reopened = screen.getByRole('navigation', { name: '历史行程' })
  expect(within(reopened).getByText('西安周末游')).toBeInTheDocument()
  expect(within(reopened).getByRole('button', { name: /^想去成都玩三天/ })).toHaveAttribute(
    'aria-current',
    'true',
  )
})

test('收起侧栏后刷新页面,侧栏仍是收起的;再展开后刷新则是展开的', async () => {
  mockBackend()
  const first = render(<App />)
  await userEvent.click(await screen.findByRole('button', { name: '收起历史行程' }))
  first.unmount()

  // 模拟刷新:重新挂载整个应用
  const second = render(<App />)
  expect(await screen.findByRole('button', { name: '展开历史行程' })).toBeInTheDocument()
  expect(screen.queryByRole('navigation', { name: '历史行程' })).not.toBeInTheDocument()

  await userEvent.click(screen.getByRole('button', { name: '展开历史行程' }))
  second.unmount()

  render(<App />)
  expect(await screen.findByRole('navigation', { name: '历史行程' })).toBeInTheDocument()
})

test('localStorage 不可用时侧栏仍能正常收放', async () => {
  mockBackend()
  vi.stubGlobal('localStorage', {
    getItem: () => {
      throw new Error('denied')
    },
    setItem: () => {
      throw new Error('denied')
    },
  })
  render(<App />)

  await userEvent.click(await screen.findByRole('button', { name: '收起历史行程' }))

  expect(screen.queryByRole('navigation', { name: '历史行程' })).not.toBeInTheDocument()
})

test('打开行程后刷新页面,自动重新打开同一个行程', async () => {
  mockBackend()
  const first = render(<App />)
  const history = await screen.findByRole('navigation', { name: '历史行程' })
  await userEvent.click(await within(history).findByRole('button', { name: /^想去成都玩三天/ }))
  await screen.findByText('已为你安排成都行程')
  first.unmount()

  render(<App />)

  expect(await screen.findByText('已为你安排成都行程')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '成都行程' })).toBeInTheDocument()
  const reopened = screen.getByRole('navigation', { name: '历史行程' })
  expect(await within(reopened).findByRole('button', { name: /^想去成都玩三天/ })).toHaveAttribute(
    'aria-current',
    'true',
  )
})

test('新建行程后刷新页面不会再恢复旧行程', async () => {
  mockBackend()
  const first = render(<App />)
  const history = await screen.findByRole('navigation', { name: '历史行程' })
  await userEvent.click(await within(history).findByRole('button', { name: /^想去成都玩三天/ }))
  await screen.findByText('已为你安排成都行程')
  await userEvent.click(screen.getByRole('button', { name: /新建行程/ }))
  first.unmount()

  render(<App />)

  await within(await screen.findByRole('navigation', { name: '历史行程' })).findByText('西安周末游')
  expect(screen.queryByText('已为你安排成都行程')).not.toBeInTheDocument()
})

test('记住的行程已被删除时,刷新后回到空白且不报错', async () => {
  mockBackend([XIAN])
  localStorage.setItem('travel-agent:active-conversation', 'gone')

  render(<App />)

  await within(await screen.findByRole('navigation', { name: '历史行程' })).findByText('西安周末游')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(localStorage.getItem('travel-agent:active-conversation')).toBeNull()
})

test('历史列表还没加载完时显示加载中,而不是"还没有历史行程"', async () => {
  let resolveList!: (res: Response) => void
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string) => {
      const path = new URL(url).pathname
      if (path === '/api/health') return Promise.resolve(json({ status: 'ok' }))
      return new Promise<Response>((resolve) => {
        resolveList = resolve
      })
    }),
  )

  render(<App />)

  const history = await screen.findByRole('navigation', { name: '历史行程' })
  expect(within(history).getByText('加载中…')).toBeInTheDocument()
  expect(within(history).queryByText('还没有历史行程')).not.toBeInTheDocument()

  resolveList(json([]))
  expect(await within(history).findByText('还没有历史行程')).toBeInTheDocument()
  expect(within(history).queryByText('加载中…')).not.toBeInTheDocument()
})

test('收起侧栏时侧栏仍保持挂载(才能播放收起动画),但读屏和键盘都用不到它', async () => {
  mockBackend()
  render(<App />)
  await userEvent.click(await screen.findByRole('button', { name: '收起历史行程' }))

  const nav = document.getElementById('history-sidebar')!
  expect(nav).toBeInTheDocument()
  expect(nav.closest('[aria-hidden="true"]')).not.toBeNull()
  expect(nav.closest('[inert]')).not.toBeNull()

  await userEvent.click(screen.getByRole('button', { name: '展开历史行程' }))

  expect(nav.closest('[aria-hidden="true"]')).toBeNull()
  expect(nav.closest('[inert]')).toBeNull()
  expect(screen.getByRole('navigation', { name: '历史行程' })).toBeInTheDocument()
})

test('主题默认是黑夜;点击右上角按钮切到白天,刷新后保持,再点切回黑夜', async () => {
  mockBackend()
  const first = render(<App />)
  expect(document.documentElement.dataset.theme).toBe('dark')

  await userEvent.click(screen.getByRole('button', { name: '切换到白天模式' }))

  expect(document.documentElement.dataset.theme).toBe('light')
  expect(screen.getByRole('button', { name: '切换到黑夜模式' })).toBeInTheDocument()
  first.unmount()
  delete document.documentElement.dataset.theme // 模拟刷新:页面属性清空,只剩 localStorage

  render(<App />)
  expect(document.documentElement.dataset.theme).toBe('light')

  await userEvent.click(screen.getByRole('button', { name: '切换到黑夜模式' }))
  expect(document.documentElement.dataset.theme).toBe('dark')
})

test('localStorage 不可用时主题仍能切换', async () => {
  mockBackend()
  vi.stubGlobal('localStorage', {
    getItem: () => {
      throw new Error('denied')
    },
    setItem: () => {
      throw new Error('denied')
    },
  })
  render(<App />)

  await userEvent.click(screen.getByRole('button', { name: '切换到白天模式' }))

  expect(document.documentElement.dataset.theme).toBe('light')
})

test('对话太长时点"从当前行程开启新对话":清空对话但保留行程,首次发送新建会话并带上行程', async () => {
  let chats = 0
  const { calls } = mockBackend([CHENGDU, XIAN], () => {
    chats += 1
    if (chats === 1) {
      return new Response(
        'event: error\ndata: {"message":"这段对话太长,超出了模型能处理的长度。你的行程已经保留,请从当前行程开启一个新对话继续","code":"context_too_long"}\n\n',
        { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
      )
    }
    return sseDone('收到', 'new1')
  })
  render(<App />)
  const history = await screen.findByRole('navigation', { name: '历史行程' })
  await userEvent.click(await within(history).findByRole('button', { name: /^想去成都玩三天/ }))
  await screen.findByText('已为你安排成都行程')
  await userEvent.type(screen.getByRole('textbox'), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  await userEvent.click(await screen.findByRole('button', { name: '从当前行程开启新对话' }))

  expect(screen.queryByText('已为你安排成都行程')).not.toBeInTheDocument() // 旧对话清空了
  expect(screen.getByRole('heading', { name: '成都行程' })).toBeInTheDocument() // 行程还在
  await userEvent.type(screen.getByRole('textbox'), '第二天轻松点')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('收到')

  const second = calls.filter((c) => c.path === '/api/chat')[1]
  expect(second.body.messages).toEqual([{ role: 'user', content: '第二天轻松点' }])
  expect(second.body.conversation_id).toBeUndefined()
  expect(second.body.create_conversation).toBe(true)
  expect(second.body.itinerary.destination).toBe('成都')
})
