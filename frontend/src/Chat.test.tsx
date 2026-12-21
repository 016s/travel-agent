import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'

import Chat from './Chat'

afterEach(() => {
  localStorage.clear() // 草稿存在 localStorage 里,不能在测试之间串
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
    message: '你好',
  })
})

test('第二轮请求只发新消息,历史由服务端保存', async () => {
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

  const second = JSON.parse(fetchMock.mock.calls[1][1].body)
  expect(second).toEqual({ message: '三天' })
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

test('流在没有结束事件时中断,提示回复中断并保留已收到的文字', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(sseResponse(['event: delta\ndata: {"text":"前半句"}\n\n'])),
  )

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('回复中断')
  expect(screen.getByText('前半句')).toBeInTheDocument()
})

test('出错且没有任何文字时不留下空的助手消息', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(sseResponse(['event: error\ndata: {"message":"上游中断"}\n\n']))
    .mockResolvedValueOnce(
      sseResponse(['event: delta\ndata: {"text":"好"}\n\nevent: done\ndata: {}\n\n']),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByRole('alert')

  expect(screen.getAllByRole('listitem')).toHaveLength(1)

  await userEvent.type(screen.getByRole('textbox'), '再试一次')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('好')

  expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ message: '再试一次' })
})

test('HTTP 错误显示服务端给出的原因,而不是无法连接', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: '模型未配置:LLM_API_KEY 未配置' }), {
        status: 503,
      }),
    ),
  )

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('LLM_API_KEY 未配置')
})

test('HTTP 错误没有可读原因时显示状态码', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response('boom', { status: 500 })),
  )

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('500')
  expect(alert).not.toHaveTextContent('无法连接后端')
})

const itineraryEvent = (place: string) =>
  `event: itinerary\ndata: ${JSON.stringify({
    destination: '成都',
    days: [{ day: 1, items: [{ period: 'morning', place, description: '', source: 'model' }] }],
  })}\n\n`

test('收到 itinerary 事件后面板显示行程,再次收到则整体替换', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      sseResponse([itineraryEvent('宽窄巷子'), 'event: delta\ndata: {"text":"好了"}\n\nevent: done\ndata: {}\n\n']),
    )
    .mockResolvedValueOnce(
      sseResponse([itineraryEvent('青城山'), 'event: done\ndata: {}\n\n']),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat />)
  expect(screen.getByText(/还没有行程/)).toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox'), '想去成都')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('宽窄巷子')).toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox'), '换成爬山')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('青城山')).toBeInTheDocument()
  expect(screen.queryByText('宽窄巷子')).not.toBeInTheDocument()
})

test('行程数据畸形时提示错误且保留原行程', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValue(
      sseResponse([itineraryEvent('宽窄巷子'), 'event: itinerary\ndata: {"destination":1}\n\nevent: done\ndata: {}\n\n']),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), 'hi')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('行程')
  expect(screen.getByText('宽窄巷子')).toBeInTheDocument()
})

test('修改行程时,请求会带上面板上当前的行程', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      sseResponse([itineraryEvent('宽窄巷子'), 'event: done\ndata: {}\n\n']),
    )
    .mockResolvedValueOnce(sseResponse(['event: done\ndata: {}\n\n']))
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '想去成都')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('宽窄巷子')
  await userEvent.type(screen.getByRole('textbox'), '轻松一点')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
  const body = JSON.parse(fetchMock.mock.calls[1][1].body)
  expect(body.itinerary.destination).toBe('成都')
  expect(body.itinerary.days[0].items[0].place).toBe('宽窄巷子')
})

const draftEvent = (assumptions: string[]) =>
  `event: itinerary\ndata: ${JSON.stringify({
    destination: '成都',
    assumptions,
    days: [{ day: 1, items: [{ period: 'morning', place: '宽窄巷子', description: '', source: 'model' }] }],
  })}\n\n`

test('用户更正假设后,面板上的假设同步更新', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      sseResponse([draftEvent(['默认玩 3 天', '默认 2 人出行']), 'event: done\ndata: {}\n\n']),
    )
    .mockResolvedValueOnce(
      sseResponse([draftEvent(['默认 2 人出行']), 'event: done\ndata: {}\n\n']),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '想去成都')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  expect(await screen.findByText('默认玩 3 天')).toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox'), '玩 5 天')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  await vi.waitFor(() => expect(screen.queryByText('默认玩 3 天')).not.toBeInTheDocument())
  expect(screen.getByText('默认 2 人出行')).toBeInTheDocument()
})

test('收到 tool 事件时显示工具活动提示,完成后消失', async () => {
  let release!: () => void
  const gate = new Promise<void>((r) => (release = r))
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    async start(controller) {
      controller.enqueue(
        encoder.encode('event: tool\ndata: {"name":"get_weather","status":"running","label":"正在查询成都天气"}\n\n'),
      )
      await gate
      controller.enqueue(
        encoder.encode(
          'event: tool\ndata: {"name":"get_weather","status":"done","label":"正在查询成都天气"}\n\n' +
            'event: delta\ndata: {"text":"好了"}\n\nevent: done\ndata: {}\n\n',
        ),
      )
      controller.close()
    },
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(stream, { status: 200 })))

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '去成都')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByText('正在查询成都天气')).toBeInTheDocument()
  // 提示文字后面跟着三个动态的点,表示还在查询
  const status = screen.getByRole('status')
  expect(within(status).getByText('正在查询成都天气')).toBeInTheDocument()
  expect(within(status).getByTestId('tool-dots').children).toHaveLength(3)
  release()
  expect(await screen.findByText('好了')).toBeInTheDocument()
  expect(screen.queryByText('正在查询成都天气')).not.toBeInTheDocument()
  expect(screen.queryByTestId('tool-dots')).not.toBeInTheDocument()
})

test('空对话的提示里说明主要规划国内行程,也可以问别的', () => {
  render(<Chat />)

  expect(screen.getByText(/规划国内行程/)).toBeInTheDocument()
  expect(screen.getByText(/其他问题/)).toBeInTheDocument()
})

const CONTEXT_TOO_LONG =
  'event: error\ndata: {"message":"这段对话太长,超出了模型能处理的长度。你的行程已经保留,请从当前行程开启一个新对话继续","code":"context_too_long"}\n\n'

test('对话超出模型上下文时,显示提示和"从当前行程开启新对话"入口,点击后交出当前行程', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(sseResponse([CONTEXT_TOO_LONG])))
  const onStartFromItinerary = vi.fn()
  const itinerary = { destination: '成都', assumptions: [], days: [] }

  render(<Chat initialItinerary={itinerary} onStartFromItinerary={onStartFromItinerary} />)
  await userEvent.type(screen.getByRole('textbox'), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('这段对话太长')
  await userEvent.click(screen.getByRole('button', { name: '从当前行程开启新对话' }))
  expect(onStartFromItinerary).toHaveBeenCalledWith(itinerary)
})

test('普通错误不显示"开启新对话"入口(重试有用时不该引导用户放弃当前对话)', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(sseResponse(['event: error\ndata: {"message":"上游中断"}\n\n'])),
  )

  render(<Chat onStartFromItinerary={vi.fn()} />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('上游中断')
  expect(screen.queryByRole('button', { name: '从当前行程开启新对话' })).not.toBeInTheDocument()
})

test('下一次发送会清掉上一次的错误和"开启新对话"入口', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValueOnce(sseResponse([CONTEXT_TOO_LONG]))
      .mockResolvedValueOnce(
        sseResponse(['event: delta\ndata: {"text":"好"}\n\nevent: done\ndata: {}\n\n']),
      ),
  )

  render(<Chat onStartFromItinerary={vi.fn()} />)
  await userEvent.type(screen.getByRole('textbox'), '一')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByRole('button', { name: '从当前行程开启新对话' })
  await userEvent.type(screen.getByRole('textbox'), '二')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByText('好')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '从当前行程开启新对话' })).not.toBeInTheDocument()
})

const draft = {
  destination: '成都',
  assumptions: [],
  days: [
    {
      day: 1,
      items: [{ period: 'morning', place: '宽窄巷子', description: '', source: 'model' }],
    },
  ],
}

test('在面板里改行程后显示未同步提示,下一条消息会带着改过的行程发出,提示随之消失', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValue(sseResponse(['event: delta\ndata: {"text":"好"}\n\nevent: done\ndata: {}\n\n']))
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat initialItinerary={draft as never} />)
  expect(screen.queryByText('有未同步的改动')).toBeNull()

  await userEvent.click(screen.getByRole('button', { name: '编辑 宽窄巷子' }))
  const place = screen.getByRole('textbox', { name: '地点' })
  await userEvent.clear(place)
  await userEvent.type(place, '人民公园')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  expect(fetchMock).not.toHaveBeenCalled() // 改动只留在前端,不会自己发请求

  await userEvent.type(screen.getByRole('textbox', { name: /消息|输入/ }), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('好')

  const body = JSON.parse(fetchMock.mock.calls[0][1].body)
  expect(body.itinerary.days[0].items[0]).toMatchObject({ place: '人民公园', user_edited: true })
  expect(screen.queryByText('有未同步的改动')).toBeNull()
})

test('助手回复期间不能编辑行程,回复完恢复', async () => {
  let finish!: () => void
  const gate = new Promise<void>((resolve) => (finish = resolve))
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    async start(controller) {
      controller.enqueue(encoder.encode('event: delta\ndata: {"text":"思考中"}\n\n'))
      await gate
      controller.enqueue(encoder.encode('event: done\ndata: {}\n\n'))
      controller.close()
    },
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(stream, { status: 200 })))

  render(<Chat initialItinerary={draft as never} />)
  expect(screen.getByRole('button', { name: '编辑 宽窄巷子' })).toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox', { name: /消息|输入/ }), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('思考中')
  expect(screen.queryByRole('button', { name: '编辑 宽窄巷子' })).toBeNull()

  finish()
  expect(await screen.findByRole('button', { name: '编辑 宽窄巷子' })).toBeInTheDocument()
})

test('助手推来新行程后,未同步提示清除', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      sseResponse([itineraryEvent('锦里'), 'event: done\ndata: {}\n\n']),
    ),
  )
  render(<Chat initialItinerary={draft as never} />)
  await userEvent.click(screen.getByRole('button', { name: '删除 宽窄巷子' }))
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox', { name: /消息|输入/ }), '重排')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('锦里')
  expect(screen.queryByText('有未同步的改动')).toBeNull()
})

// ---------- 撤销 ----------

async function renameFirstItem(to: string) {
  await userEvent.click(screen.getByRole('button', { name: '编辑 宽窄巷子' }))
  const place = screen.getByRole('textbox', { name: '地点' })
  await userEvent.clear(place)
  await userEvent.type(place, to)
  await userEvent.click(screen.getByRole('button', { name: '保存' }))
}

test('Ctrl+Z 撤销上一步行程改动;撤销回原样后未同步提示消失', async () => {
  render(<Chat initialItinerary={draft as never} />)
  await renameFirstItem('人民公园')
  expect(screen.getByText('人民公园')).toBeInTheDocument()
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()

  await userEvent.keyboard('{Control>}z{/Control}')
  expect(screen.getByText('宽窄巷子')).toBeInTheDocument()
  expect(screen.queryByText('人民公园')).toBeNull()
  expect(screen.queryByText('有未同步的改动')).toBeNull()
})

test('Cmd+Z 同样可以撤销,多次改动可以一步步撤回', async () => {
  render(<Chat initialItinerary={draft as never} />)
  await renameFirstItem('甲')
  await userEvent.click(screen.getByRole('button', { name: '编辑 甲' }))
  const place = screen.getByRole('textbox', { name: '地点' })
  await userEvent.clear(place)
  await userEvent.type(place, '乙')
  await userEvent.click(screen.getByRole('button', { name: '保存' }))

  await userEvent.keyboard('{Meta>}z{/Meta}')
  expect(screen.getByText('甲')).toBeInTheDocument()
  await userEvent.keyboard('{Meta>}z{/Meta}')
  expect(screen.getByText('宽窄巷子')).toBeInTheDocument()
})

test('面板上没有"撤销"按钮,撤销只靠 Ctrl+Z', async () => {
  render(<Chat initialItinerary={draft as never} />)
  expect(screen.queryByRole('button', { name: '撤销' })).toBeNull()
  await renameFirstItem('人民公园')
  expect(screen.queryByRole('button', { name: '撤销' })).toBeNull() // 改过之后也没有
})

test('焦点在输入框里时 Ctrl+Z 留给输入框自己的文字撤销,不撤销行程', async () => {
  render(<Chat initialItinerary={draft as never} />)
  await renameFirstItem('人民公园')
  await userEvent.click(screen.getByRole('textbox', { name: '消息' }))
  await userEvent.keyboard('{Control>}z{/Control}')
  expect(screen.getByText('人民公园')).toBeInTheDocument() // 行程没动
})

test('助手回复期间 Ctrl+Z 不撤销行程', async () => {
  let finish!: () => void
  const gate = new Promise<void>((resolve) => (finish = resolve))
  const encoder = new TextEncoder()
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(
        new ReadableStream({
          async start(controller) {
            controller.enqueue(encoder.encode('event: delta\ndata: {"text":"思考中"}\n\n'))
            await gate
            controller.enqueue(encoder.encode('event: done\ndata: {}\n\n'))
            controller.close()
          },
        }),
        { status: 200 },
      ),
    ),
  )
  render(<Chat initialItinerary={draft as never} />)
  await renameFirstItem('人民公园')
  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('思考中')
  await userEvent.keyboard('{Control>}z{/Control}')
  expect(screen.getByText('人民公园')).toBeInTheDocument()
  finish()
  await screen.findByRole('button', { name: '编辑 人民公园' }) // 回复完,可以编辑了
  await userEvent.keyboard('{Control>}z{/Control}')
  expect(screen.getByText('宽窄巷子')).toBeInTheDocument() // 回复完恢复撤销
})

test('助手推来新行程后撤销栈清空', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(sseResponse([itineraryEvent('锦里'), 'event: done\ndata: {}\n\n'])),
  )
  render(<Chat initialItinerary={draft as never} />)
  await renameFirstItem('人民公园')
  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '重排')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('锦里')
  await userEvent.keyboard('{Control>}z{/Control}')
  expect(screen.getByText('锦里')).toBeInTheDocument() // 旧版本已经没有意义,撤不回去
})

// ---------- 行程同步(ADR-0005) ----------

const savedHistory = [
  { role: 'user' as const, content: '想去成都' },
  { role: 'assistant' as const, content: '好的,草稿在右边' },
]

async function editFirstPlace(to: string) {
  await userEvent.click(screen.getByRole('button', { name: '编辑 宽窄巷子' }))
  const place = screen.getByRole('textbox', { name: '地点' })
  await userEvent.clear(place)
  await userEvent.type(place, to)
  await userEvent.click(screen.getByRole('button', { name: '保存' }))
}

test('同步按钮只在有未同步改动时可点;点击后把改过的行程交给助手,对话里显示同步提示和助手的理解', async () => {
  const fetchMock = vi.fn().mockResolvedValue(
    sseResponse([
      'event: synced\ndata: {}\n\n',
      'event: delta\ndata: {"text":"收到,你把宽窄巷子换成了人民公园"}\n\n',
      'event: done\ndata: {}\n\n',
    ]),
  )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  expect(screen.getByRole('button', { name: '同步' })).toBeDisabled()

  await editFirstPlace('人民公园')
  expect(screen.getByRole('button', { name: '同步' })).toBeEnabled()

  await userEvent.click(screen.getByRole('button', { name: '同步' }))
  expect(await screen.findByText('收到,你把宽窄巷子换成了人民公园')).toBeInTheDocument()

  expect(fetchMock).toHaveBeenCalledTimes(1)
  const body = JSON.parse(fetchMock.mock.calls[0][1].body)
  expect(body).toMatchObject({ sync: true, conversation_id: 'c1' })
  expect(body.message).toBeUndefined()
  expect(body.itinerary.days[0].items[0]).toMatchObject({ place: '人民公园', user_edited: true })

  expect(screen.getByText(/已同步/)).toBeInTheDocument()
  // 同步不是用户发的消息:对话里没有新增用户气泡
  expect(within(screen.getByRole('list', { name: '对话' })).getAllByRole('listitem').filter((li) => li.dataset.role === 'user')).toHaveLength(1)
  expect(screen.queryByText('有未同步的改动')).toBeNull()
  expect(screen.getByRole('button', { name: '同步' })).toBeDisabled()
})

test('带着未同步改动发消息时同步失败:这条消息不发,输入框文字还在,显示原因,改动仍是未同步', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      sseResponse([
        'event: error\ndata: {"message":"同步失败:无法保存你的改动,这条消息没有发送","code":"sync_failed"}\n\n',
      ]),
    ),
  )

  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  await editFirstPlace('人民公园')
  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '再加一个景点')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('同步失败:无法保存你的改动,这条消息没有发送')
  // 消息没有发出去:对话里没有这条用户消息,文字回到输入框,可以直接重发
  expect(screen.queryByText('再加一个景点', { selector: '.bubble' })).toBeNull()
  expect(screen.getByRole('textbox', { name: '消息' })).toHaveValue('再加一个景点')
  // 改动还没让助手知道
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '同步' })).toBeEnabled()
})

test('带着未同步改动发消息:自动同步只发一次请求、不单独触发一轮回复,改动随消息交给助手', async () => {
  const fetchMock = vi.fn().mockResolvedValue(
    sseResponse([
      'event: synced\ndata: {}\n\n',
      'event: delta\ndata: {"text":"好,已经加上了"}\n\n',
      'event: done\ndata: {}\n\n',
    ]),
  )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  await editFirstPlace('人民公园')
  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '再加一个景点')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('好,已经加上了')

  expect(fetchMock).toHaveBeenCalledTimes(1) // 不会先发一个同步请求、再发一个消息请求
  const body = JSON.parse(fetchMock.mock.calls[0][1].body)
  expect(body.sync).toBeUndefined() // 这是一条普通消息,不是点"同步"
  expect(body.message).toBe('再加一个景点')
  expect(body.messages).toBeUndefined()
  expect(body.itinerary.days[0].items[0].place).toBe('人民公园')

  expect(screen.getByText(/已同步/)).toBeInTheDocument()
  const list = within(screen.getByRole('list', { name: '对话' })).getAllByRole('listitem')
  expect(list.filter((li) => li.dataset.role === 'assistant')).toHaveLength(2) // 原来那条 + 这一条回复
  expect(screen.queryByText('有未同步的改动')).toBeNull()
})

test('点"同步"失败:显示原因,按钮仍可点,可以重试,不显示已同步', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      sseResponse(['event: error\ndata: {"message":"同步失败:无法保存你的改动","code":"sync_failed"}\n\n']),
    )
    .mockResolvedValueOnce(
      sseResponse(['event: synced\ndata: {}\n\nevent: delta\ndata: {"text":"收到"}\n\nevent: done\ndata: {}\n\n']),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  await editFirstPlace('人民公园')
  await userEvent.click(screen.getByRole('button', { name: '同步' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('同步失败:无法保存你的改动')
  expect(screen.queryByText(/已同步/)).toBeNull()
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '同步' })).toBeEnabled()

  await userEvent.click(screen.getByRole('button', { name: '同步' }))
  expect(await screen.findByText('收到')).toBeInTheDocument()
  expect(screen.getByText(/已同步/)).toBeInTheDocument()
  expect(screen.queryByRole('alert')).toBeNull()
})

test('没有保存的会话时同步按钮不可点(没有地方落库)', async () => {
  render(<Chat initialItinerary={draft as never} />)
  await editFirstPlace('人民公园')
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '同步' })).toBeDisabled()
})

test('助手回复期间同步按钮不可点', async () => {
  let finish!: () => void
  const gate = new Promise<void>((resolve) => (finish = resolve))
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    async start(controller) {
      controller.enqueue(encoder.encode('event: delta\ndata: {"text":"思考中"}\n\n'))
      await gate
      controller.enqueue(encoder.encode('event: done\ndata: {}\n\n'))
      controller.close()
    },
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(stream, { status: 200 })))

  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('思考中')
  expect(screen.getByRole('button', { name: '同步' })).toBeDisabled()

  finish()
  await screen.findByRole('button', { name: '编辑 宽窄巷子' })
})

// ---------- 刷新不丢改动 / 模型失败不吞改动 ----------

test('改了行程还没同步就刷新页面:改动还在,仍是未同步,仍可点同步', async () => {
  const props = { conversationId: 'c1', initialMessages: savedHistory, initialItinerary: draft as never }
  const first = render(<Chat {...props} />)
  await editFirstPlace('人民公园')
  first.unmount() // 刷新页面:组件整个重建,数据重新按服务端存的版本载入

  render(<Chat {...props} />)
  expect(screen.getByText('人民公园')).toBeInTheDocument()
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '同步' })).toBeEnabled()
})

test('同步成功后再刷新:不会把已经同步过的改动当成未同步', async () => {
  const fetchMock = vi.fn().mockResolvedValue(
    sseResponse([
      'event: delta\ndata: {"text":"收到"}\n\n',
      'event: synced\ndata: {}\n\n',
      'event: done\ndata: {}\n\n',
    ]),
  )
  vi.stubGlobal('fetch', fetchMock)
  const props = { conversationId: 'c1', initialMessages: savedHistory, initialItinerary: draft as never }
  const first = render(<Chat {...props} />)
  await editFirstPlace('人民公园')
  await userEvent.click(screen.getByRole('button', { name: '同步' }))
  await screen.findByText(/已同步/)
  await waitFor(() => expect(screen.queryByText('有未同步的改动')).toBeNull())
  const synced = JSON.parse(fetchMock.mock.calls[0][1].body).itinerary
  first.unmount()

  // 刷新后服务端存的已经是同步过的版本
  render(<Chat {...props} initialItinerary={synced} />)
  expect(screen.getByText('人民公园')).toBeInTheDocument()
  expect(screen.queryByText('有未同步的改动')).toBeNull()
  expect(screen.getByRole('button', { name: '同步' })).toBeDisabled()
})

test('点同步但模型失败:改动没有被吞掉,仍是未同步,可以重试', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      sseResponse(['event: error\ndata: {"message":"模型调用失败,请稍后重试"}\n\n']),
    )
    .mockResolvedValueOnce(
      sseResponse(['event: delta\ndata: {"text":"收到"}\n\nevent: synced\ndata: {}\n\nevent: done\ndata: {}\n\n']),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  await editFirstPlace('人民公园')
  await userEvent.click(screen.getByRole('button', { name: '同步' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('模型调用失败')
  expect(screen.getByText('人民公园')).toBeInTheDocument() // 面板上的改动还在
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '同步' })).toBeEnabled()
  expect(screen.queryByText(/已同步/)).toBeNull()

  await userEvent.click(screen.getByRole('button', { name: '同步' }))
  expect(await screen.findByText(/已同步/)).toBeInTheDocument()
  await waitFor(() => expect(screen.queryByText('有未同步的改动')).toBeNull())
})

test('带着改动发消息但模型失败:改动仍是未同步,下一次发送会再带上', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(sseResponse(['event: error\ndata: {"message":"模型调用失败,请稍后重试"}\n\n']))
    .mockResolvedValueOnce(sseResponse(['event: delta\ndata: {"text":"好"}\n\nevent: done\ndata: {}\n\n']))
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  await editFirstPlace('人民公园')
  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('模型调用失败')
  expect(screen.getByText('有未同步的改动')).toBeInTheDocument()

  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '再试一次')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('好')
  const body = JSON.parse(fetchMock.mock.calls[1][1].body)
  expect(body.itinerary.days[0].items[0].place).toBe('人民公园')
})

// ---------- 等待回复的提示 ----------

test('等待回复时在文字下面显示三个点,不再显示"回复中…";回复完成后消失', async () => {
  let finish!: () => void
  const gate = new Promise<void>((resolve) => (finish = resolve))
  const encoder = new TextEncoder()
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(
        new ReadableStream({
          async start(controller) {
            controller.enqueue(encoder.encode('event: delta\ndata: {"text":"先看看"}\n\n'))
            await gate
            controller.enqueue(encoder.encode('event: done\ndata: {}\n\n'))
            controller.close()
          },
        }),
        { status: 200 },
      ),
    ),
  )
  render(<Chat conversationId="c1" initialMessages={savedHistory} />)
  expect(screen.queryByRole('status')).toBeNull() // 空闲时没有

  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))
  await screen.findByText('先看看')

  expect(screen.queryByText('回复中…')).toBeNull()
  // 文字已经出来了,但回复还没结束:三个点仍在文字下面
  const dots = screen.getByRole('status')
  expect(dots).toHaveTextContent('助理正在回复')
  const stream = screen.getByRole('list', { name: '对话' }).parentElement!
  expect(stream.lastElementChild).toBe(dots)

  finish()
  await waitFor(() => expect(screen.queryByRole('status')).toBeNull())
})

test('点同步等待助手回话时也显示三个点', async () => {
  let finish!: () => void
  const gate = new Promise<void>((resolve) => (finish = resolve))
  const encoder = new TextEncoder()
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(
        new ReadableStream({
          async start(controller) {
            await gate
            controller.enqueue(encoder.encode('event: done\ndata: {}\n\n'))
            controller.close()
          },
        }),
        { status: 200 },
      ),
    ),
  )
  render(<Chat conversationId="c1" initialMessages={savedHistory} initialItinerary={draft as never} />)
  await editFirstPlace('人民公园')
  await userEvent.click(screen.getByRole('button', { name: '同步' }))

  expect(await screen.findByRole('status')).toHaveTextContent('助理正在回复')
  finish()
  await waitFor(() => expect(screen.queryByRole('status')).toBeNull())
})

// ---------- 可续跑轮次(ADR-0012) ----------

const snapshotEvent = (overrides: Record<string, unknown> = {}) =>
  `event: snapshot\ndata: ${JSON.stringify({
    turn_id: 't1',
    status: 'running',
    partial_text: '',
    tool_activity: null,
    retry: null,
    error: null,
    code: null,
    sync: false,
    ...overrides,
  })}\n\n`

test('刷新后最后一轮还在服务端运行:自动接上,按快照显示半截文字再接收增量', async () => {
  let finish!: () => void
  const gate = new Promise<void>((resolve) => (finish = resolve))
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    async start(controller) {
      controller.enqueue(encoder.encode(snapshotEvent({ partial_text: '前半句' })))
      await gate
      controller.enqueue(
        encoder.encode('event: delta\ndata: {"text":"后半句"}\n\nevent: done\ndata: {}\n\n'),
      )
      controller.close()
    },
  })
  const fetchMock = vi.fn().mockResolvedValue(new Response(stream, { status: 200 }))
  vi.stubGlobal('fetch', fetchMock)

  render(
    <Chat
      conversationId="c1"
      initialMessages={[{ role: 'user', content: '你好' }]}
      initialTurn={{
        turn_id: 't1',
        status: 'running',
        partial_text: '前半句',
        tool_activity: null,
        retry: null,
        error: null,
        code: null,
        sync: false,
      }}
    />,
  )

  expect(await screen.findByText('前半句')).toBeInTheDocument()
  expect(fetchMock.mock.calls[0][0]).toMatch(/\/api\/conversations\/c1\/events$/)
  // 运行中输入框和发送按钮都不可用
  expect(screen.getByRole('textbox', { name: '消息' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled()
  finish()
  expect(await screen.findByText('前半句后半句')).toBeInTheDocument()
  expect(screen.queryByText('未完成')).toBeNull()
  expect(screen.getByRole('textbox', { name: '消息' })).toBeEnabled()
})

test('回复流中途断开:自动重连并先按服务端快照替换本地半截文字', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(sseResponse(['event: delta\ndata: {"text":"前半"}\n\n']))
    .mockResolvedValueOnce(
      sseResponse([
        snapshotEvent({ partial_text: '前半句后半' }),
        'event: delta\ndata: {"text":"句"}\n\nevent: done\ndata: {}\n\n',
      ]),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(<Chat conversationId="c1" initialMessages={[{ role: 'user', content: '你好' }]} />)
  await userEvent.type(screen.getByRole('textbox', { name: '消息' }), '继续')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByText('前半')).toBeInTheDocument()
  // 1 秒退避后自动连上 GET events,快照整体替换本地半截文字
  expect(await screen.findByText('前半句后半句', {}, { timeout: 3000 })).toBeInTheDocument()
  expect(fetchMock.mock.calls[1][0]).toMatch(/\/api\/conversations\/c1\/events$/)
  expect(screen.queryByText('前半')).toBeNull()
  expect(screen.queryByText('未完成')).toBeNull()
})

test('断线重连 3 次都失败:提示连接中断,可以手动重新连接', async () => {
  vi.useFakeTimers()
  try {
    let calls = 0
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      calls += 1
      if (init?.method === 'POST') {
        return sseResponse(['event: delta\ndata: {"text":"前半"}\n\n'])
      }
      if (calls <= 4) throw new TypeError('Failed to fetch')
      return sseResponse([snapshotEvent({ status: 'done', partial_text: '' })])
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<Chat conversationId="c1" initialMessages={[{ role: 'user', content: '你好' }]} />)
    fireEvent.change(screen.getByRole('textbox', { name: '消息' }), { target: { value: '继续' } })
    fireEvent.click(screen.getByRole('button', { name: '发送' }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByText('前半')).toBeInTheDocument()

    // 1s / 2s / 4s 三次自动重连都失败
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000)
    })
    expect(screen.getByRole('alert')).toHaveTextContent('连接中断')
    expect(screen.getByRole('textbox', { name: '消息' })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: '重新连接' }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByRole('button', { name: '重新连接' })).toBeNull()
    expect(screen.getByRole('textbox', { name: '消息' })).toBeEnabled()
  } finally {
    vi.useRealTimers()
  }
})

test('模型自动重试时显示进度并清掉上一次的半截文字', async () => {
  let release!: () => void
  const gate = new Promise<void>((resolve) => (release = resolve))
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    async start(controller) {
      controller.enqueue(encoder.encode('event: delta\ndata: {"text":"旧的半截"}\n\n'))
      controller.enqueue(encoder.encode('event: retry\ndata: {"attempt":1,"total":2}\n\n'))
      await gate
      controller.enqueue(
        encoder.encode('event: delta\ndata: {"text":"新的回复"}\n\nevent: done\ndata: {}\n\n'),
      )
      controller.close()
    },
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(stream, { status: 200 })))

  render(<Chat />)
  await userEvent.type(screen.getByRole('textbox'), '你好')
  await userEvent.click(screen.getByRole('button', { name: '发送' }))

  expect(await screen.findByText('正在重试 (1/2)…')).toBeInTheDocument()
  expect(screen.queryByText('旧的半截')).toBeNull()
  release()
  expect(await screen.findByText('新的回复')).toBeInTheDocument()
  expect(screen.queryByText(/正在重试/)).toBeNull()
})

test('最新一轮失败时显示未完成、错误和重新生成;点击后重跑并拉取服务端消息', async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      sseResponse(['event: delta\ndata: {"text":"恢复了"}\n\nevent: done\ndata: {}\n\n']),
    )
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          id: 'c1',
          title: '新行程',
          updated_at: 'now',
          messages: [
            { role: 'user', content: '你好' },
            { role: 'assistant', content: '恢复了' },
          ],
          itinerary: null,
          notes: [],
          turn: { turn_id: 't1', status: 'done', partial_text: '', tool_activity: null, retry: null, error: null, code: null, sync: false },
        }),
        { status: 200 },
      ),
    )
  vi.stubGlobal('fetch', fetchMock)

  render(
    <Chat
      conversationId="c1"
      initialMessages={[
        { role: 'user', content: '你好' },
        { role: 'assistant', content: '前半句', unfinished: true },
      ]}
      initialTurn={{
        turn_id: 't1',
        status: 'failed',
        partial_text: '前半句',
        tool_activity: null,
        retry: null,
        error: '模型调用失败,请稍后重试',
        code: null,
        sync: false,
      }}
    />,
  )

  expect(screen.getByText('前半句')).toBeInTheDocument()
  expect(screen.getByText('未完成')).toBeInTheDocument()
  expect(screen.getByRole('alert')).toHaveTextContent('模型调用失败')
  await userEvent.click(screen.getByRole('button', { name: '重新生成' }))

  expect(await screen.findByText('恢复了')).toBeInTheDocument()
  expect(screen.queryByText('前半句')).toBeNull()
  expect(screen.queryByText('未完成')).toBeNull()
  expect(screen.queryByRole('button', { name: '重新生成' })).toBeNull()
  expect(fetchMock.mock.calls[0][0]).toMatch(/\/api\/conversations\/c1\/regenerate$/)
  expect(fetchMock.mock.calls[0][1].method).toBe('POST')
  expect(fetchMock.mock.calls[1][0]).toMatch(/\/api\/conversations\/c1$/)
})

test('同步轮失败不单独给重新生成按钮', () => {
  render(
    <Chat
      conversationId="c1"
      initialMessages={[
        { role: 'user', content: '你好' },
        { role: 'assistant', content: '好的' },
      ]}
      initialTurn={{
        turn_id: 't1',
        status: 'failed',
        partial_text: '',
        tool_activity: null,
        retry: null,
        error: '模型调用失败,请稍后重试',
        code: null,
        sync: true,
      }}
    />,
  )
  expect(screen.getByRole('alert')).toHaveTextContent('模型调用失败')
  expect(screen.queryByRole('button', { name: '重新生成' })).toBeNull()
})

test('上下文超长的失败不显示重新生成,只引导开启新对话', () => {
  render(
    <Chat
      conversationId="c1"
      onStartFromItinerary={vi.fn()}
      initialTurn={{
        turn_id: 't1',
        status: 'failed',
        partial_text: '',
        tool_activity: null,
        retry: null,
        error: '这段对话太长,超出了模型能处理的长度。',
        code: 'context_too_long',
        sync: false,
      }}
    />,
  )
  expect(screen.getByRole('button', { name: '从当前行程开启新对话' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '重新生成' })).toBeNull()
})
