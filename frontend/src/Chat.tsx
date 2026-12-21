import { Fragment, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'

import ItineraryPanel from './ItineraryPanel'
import { parseItinerary } from './itinerary'
import type { Itinerary } from './itinerary'
import { parseSse } from './sse'
import { toolActivityText, withToolStatus } from './toolActivity'

import { apiFetch } from './api'
import { deleteNote, errorMessage, getConversation, updateNote } from './conversations'
import type { ChatMessage, Note, TurnSnapshot } from './conversations'
import NotesPanel from './NotesPanel'

type Props = {
  conversationId?: string | null
  initialMessages?: ChatMessage[]
  initialItinerary?: Itinerary | null
  initialNotes?: Note[]
  /** 最后一轮的状态摘要(ADR-0012):刷新页面时如果是 running 就自动接上,是 failed 就显示错误和重新生成 */
  initialTurn?: TurnSnapshot | null
  /** 传入后,第一次发送会让后端新建会话;后端告知新会话 id 时调用 */
  onConversationCreated?: (id: string) => void
  /** 一轮对话结束(成功或失败)后调用,后端已经保存了对话 */
  onSaved?: () => void
  /** 对话太长、超出模型上下文时,用户选择带着当前行程开启新对话 */
  onStartFromItinerary?: (itinerary: Itinerary | null) => void
}

/** 断线后自动重连的等待时间:最多重连 3 次(1s/2s/4s),用尽后交给用户手动重试 */
const RECONNECT_DELAYS = [1000, 2000, 4000]

/** 一轮事件流的状态。POST 流和断线后接上的 GET events 共用同一份,两半事件接着处理 */
type TurnContext = {
  targetId: string | null
  clickedSync: boolean
  regenerate: boolean
  /** 系统提示行(已记住/已同步)出现在第几条消息之后 */
  askedAt: number
  sentItinerary: Itinerary | null
  /** 发消息时带上的文字:同步失败时放回输入框 */
  sentText: string | null
  /** 这一轮是点「同步」触发的:失败后不单独给「重新生成」按钮 */
  syncTurn: boolean
  pushed: boolean
  finished: boolean
  completed: boolean
  failed: boolean
  connectionLost: boolean
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

/** 放进笔记清单:同一件事(topic)上新的覆盖旧的;明说的排在推测前面,各自按先后 */
function withNote(notes: Note[], note: Note): Note[] {
  const rest = notes.filter((n) => n.id !== note.id && n.topic !== note.topic)
  return [...rest, note].sort(
    (a, b) => Number(a.source === 'inferred') - Number(b.source === 'inferred') || a.id - b.id,
  )
}

/** 还没同步的改动存在浏览器里:刷新页面后按"改完还没同步"的样子恢复。每个会话一份 */
const draftKey = (conversationId: string) => `travel-agent:draft:${conversationId}`

function saveDraft(conversationId: string, draft: Itinerary | null): void {
  try {
    if (draft) localStorage.setItem(draftKey(conversationId), JSON.stringify(draft))
    else localStorage.removeItem(draftKey(conversationId))
  } catch {
    // 存不了就只在本次页面内生效
  }
}

/** 取出这个会话没同步的草稿;没有、读不出来、或和服务端存的一样(没有改动)时返回 null */
function loadDraft(conversationId: string | null, saved: Itinerary | null): Itinerary | null {
  if (!conversationId) return null
  try {
    const raw = localStorage.getItem(draftKey(conversationId))
    if (!raw) return null
    const draft = parseItinerary(JSON.parse(raw))
    return JSON.stringify(draft) === JSON.stringify(saved) ? null : draft
  } catch {
    return null
  }
}

/** 往正在生成的助手消息里追加文字;还没有就新建一条标了 unfinished 的消息 */
function appendDelta(messages: ChatMessage[], delta: string): ChatMessage[] {
  const last = messages[messages.length - 1]
  if (last && last.role === 'assistant' && last.unfinished) {
    return [...messages.slice(0, -1), { ...last, content: last.content + delta }]
  }
  return [...messages, { role: 'assistant', content: delta, unfinished: true }]
}

/** 用服务端的半截文字整体替换本地正在生成的那条助手消息(快照/重试时用) */
function withPartial(messages: ChatMessage[], partial: string): ChatMessage[] {
  const last = messages[messages.length - 1]
  const base = last && last.role === 'assistant' && last.unfinished ? messages.slice(0, -1) : messages
  if (!partial) return base
  const previous = base[base.length - 1]
  if (previous && previous.role === 'assistant' && !previous.unfinished && partial.startsWith(previous.content)) {
    // 刷新时服务端消息里可能已经落了这条助手消息(模型节点已完成),不要重复显示
    return [...base.slice(0, -1), { role: 'assistant', content: partial, unfinished: true }]
  }
  return [...base, { role: 'assistant', content: partial, unfinished: true }]
}

/** 一轮正常结束:最后那条正在生成的消息不再标「未完成」 */
function finishPartial(messages: ChatMessage[]): ChatMessage[] {
  const last = messages[messages.length - 1]
  if (!last || last.role !== 'assistant' || !last.unfinished) return messages
  return [...messages.slice(0, -1), { role: 'assistant', content: last.content }]
}

/** 同步失败时把刚发出去、其实没发成的用户消息撤回来 */
function revertUser(messages: ChatMessage[], text: string): ChatMessage[] {
  const last = messages[messages.length - 1]
  if (last && last.role === 'user' && last.content === text) return messages.slice(0, -1)
  return messages
}

async function describeHttpError(res: Response): Promise<string> {
  try {
    const body = await res.json()
    if (typeof body?.detail === 'string') return body.detail
  } catch {
    // 响应体不是 JSON,退回到状态码
  }
  return `服务异常(HTTP ${res.status})`
}

export default function Chat({
  conversationId = null,
  initialMessages = [],
  initialItinerary = null,
  initialNotes = [],
  initialTurn = null,
  onConversationCreated,
  onSaved,
  onStartFromItinerary,
}: Props) {
  const [convId, setConvId] = useState<string | null>(conversationId)
  const [messages, setMessages] = useState<ChatMessage[]>(initialMessages)
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // 对话超出模型上下文:重试没有用,要引导用户带着行程开新对话
  const [contextTooLong, setContextTooLong] = useState(false)
  // 最新一轮失败且可以重跑(非同步轮、不是上下文超长)时显示「重新生成」
  const [canRegenerate, setCanRegenerate] = useState(false)
  // 断线自动重连的提示和用尽重试后的手动重连入口
  const [reconnecting, setReconnecting] = useState(false)
  const [connectionLost, setConnectionLost] = useState(false)
  // 模型瞬时错误自动重试的进度:正在重试 (1/2)…
  const [retry, setRetry] = useState<{ attempt: number; total: number } | null>(null)
  const [toolActivity, setToolActivity] = useState<string | null>(null)
  // 同一轮里几个查询是同时进行的:正在进行的都记着,最后一个结束才清掉提示,不是第一个结束就清
  const runningTools = useRef<string[]>([])
  // 刷新页面时先拿服务端存的行程,再看有没有没同步的草稿盖上去
  const [itinerary, setItinerary] = useState<Itinerary | null>(
    () => loadDraft(conversationId, initialItinerary) ?? initialItinerary,
  )
  const [notes, setNotes] = useState<Note[]>(initialNotes)
  // 对话里的系统提示行:「已记住:……」「已同步:……」。只是界面提示,不属于对话内容,
  // 所以不放进 messages。after 是它出现在第几条消息之后
  const [notices, setNotices] = useState<{ after: number; text: string }[]>([])
  const addNotice = (after: number, text: string) => setNotices((prev) => [...prev, { after, text }])
  // 助手最近一次知道的行程:打开时的、随请求发出的、或助手自己推来的。
  // 面板上的行程和它不是同一份,就是"有未同步的改动";撤销回到同一份时提示自然消失。
  const [syncedItinerary, setSyncedItinerary] = useState<Itinerary | null>(initialItinerary)
  const unsynced = itinerary !== syncedItinerary
  // 有没有同步的改动就存草稿,同步好了(或撤销回原样)就清掉
  useEffect(() => {
    if (convId) saveDraft(convId, unsynced ? itinerary : null)
  }, [convId, itinerary, unsynced])
  // 撤销栈:每次编辑前的行程,最多 50 步。助手推来新行程后清空(旧版本已经没有意义)
  const [undoStack, setUndoStack] = useState<Itinerary[]>([])
  const streamRef = useRef<HTMLDivElement>(null)
  const formRef = useRef<HTMLFormElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  // 当前这一轮的状态(手动重连时接着用同一份)
  const activeCtxRef = useRef<TurnContext | null>(null)

  // 有新内容时滚到底部
  useEffect(() => {
    const el = streamRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages, sending])

  // 输入框随内容增高,最多 120px
  useEffect(() => {
    const el = inputRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 120)}px`
  }, [input])

  // 助手回复期间可能推来新行程,会盖掉这时的改动,所以回复完才能编辑和撤销
  const canEdit = !sending
  const canUndo = canEdit && undoStack.length > 0

  function editItinerary(next: Itinerary) {
    if (itinerary) setUndoStack((stack) => [...stack.slice(-49), itinerary])
    setItinerary(next)
  }

  function undo() {
    const previous = undoStack[undoStack.length - 1]
    if (!previous) return
    setUndoStack(undoStack.slice(0, -1))
    setItinerary(previous)
  }

  async function editNote(id: number, text: string) {
    if (!convId) return
    try {
      const saved = await updateNote(convId, id, text)
      setNotes((prev) => withNote(prev, saved))
    } catch (err) {
      setError(errorMessage(err, '修改笔记失败'))
    }
  }

  async function removeNote(id: number) {
    if (!convId) return
    try {
      await deleteNote(convId, id)
      setNotes((prev) => prev.filter((n) => n.id !== id))
    } catch (err) {
      setError(errorMessage(err, '删除笔记失败'))
    }
  }

  // 键盘监听挂在 document 上,通过 ref 读到最新的 undo,不用每次渲染都重新挂载
  const undoRef = useRef(undo)
  useEffect(() => {
    undoRef.current = undo
  })

  // Ctrl+Z / Cmd+Z 撤销行程改动。焦点在输入框里时让给浏览器自带的文字撤销。
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== 'z') return
      const target = e.target as HTMLElement | null
      if (target?.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target?.tagName ?? '')) return
      if (!canUndo) return
      e.preventDefault()
      undoRef.current()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [canUndo])

  /** 把服务端推来的快照当作这一轮的当前状态(刷新后接上/断线重连时先整体替换本地临时展示) */
  function applySnapshot(snap: TurnSnapshot, ctx: TurnContext) {
    ctx.syncTurn = Boolean(snap.sync)
    setMessages((prev) => withPartial(prev, snap.partial_text))
    setRetry(snap.retry)
    runningTools.current = snap.tool_activity ? [snap.tool_activity] : []
    setToolActivity(snap.tool_activity)
    if (snap.status === 'done') {
      ctx.finished = true
      ctx.completed = true
      setMessages((prev) => finishPartial(prev))
      setRetry(null)
      setToolActivity(null)
      setCanRegenerate(false)
    } else if (snap.status === 'failed') {
      ctx.finished = true
      ctx.failed = true
      setCanRegenerate(
        Boolean(ctx.targetId) && !ctx.syncTurn && snap.code !== 'context_too_long' && snap.code !== 'sync_failed',
      )
      setError(snap.error ?? '模型调用失败,请稍后重试')
      setContextTooLong(snap.code === 'context_too_long')
    }
  }

  /** 处理一个 SSE 事件(POST 的流和 GET events 的流共用) */
  function handleEvent(event: string, data: unknown, ctx: TurnContext) {
    if (event === 'delta') {
      const { text: delta } = data as { text: string }
      setRetry(null)
      setMessages((prev) => appendDelta(prev, delta))
    } else if (event === 'conversation') {
      ctx.targetId = (data as { id: string }).id
      setConvId(ctx.targetId)
      onConversationCreated?.(ctx.targetId)
    } else if (event === 'itinerary') {
      // 行程数据畸形时保留原行程,只提示错误,不中断后续事件
      try {
        const fromAgent = parseItinerary(data)
        ctx.pushed = true
        setItinerary(fromAgent)
        setSyncedItinerary(fromAgent)
        setUndoStack([])
      } catch {
        setError('收到的行程数据格式异常,已保留原行程')
      }
    } else if (event === 'note') {
      const note = data as Note
      setNotes((prev) => withNote(prev, note))
      addNotice(ctx.askedAt, `已记住${note.source === 'inferred' ? '(推测)' : ''}:${note.text}`)
    } else if (event === 'synced') {
      addNotice(ctx.askedAt, '已同步:助理已收到你的改动')
    } else if (event === 'tool') {
      const { status, label } = data as { status: string; label: string }
      runningTools.current = withToolStatus(runningTools.current, status, label)
      setToolActivity(toolActivityText(runningTools.current))
    } else if (event === 'retry') {
      const info = data as { attempt: number; total: number }
      setRetry(info)
      runningTools.current = []
      setToolActivity(null)
      // 上一次尝试流出的半截文字作废
      setMessages((prev) => withPartial(prev, ''))
    } else if (event === 'snapshot') {
      applySnapshot(data as TurnSnapshot, ctx)
    } else if (event === 'error') {
      ctx.finished = true
      ctx.failed = true
      const { message, code } = data as { message: string; code?: string }
      setError(message)
      setContextTooLong(code === 'context_too_long')
      if (code === 'sync_failed') {
        // 同步没成功,助手不知道面板上的改动;发消息的那一次就当没发出去
        if (!ctx.clickedSync && ctx.sentText) {
          const unsent = ctx.sentText
          setMessages((prev) => revertUser(prev, unsent))
          setInput((current) => current || unsent)
        }
        setCanRegenerate(false)
      } else {
        setCanRegenerate(Boolean(ctx.targetId) && !ctx.syncTurn && code !== 'context_too_long')
      }
    } else if (event === 'done') {
      ctx.finished = true
      ctx.completed = true
      setMessages((prev) => finishPartial(prev))
      setRetry(null)
      setToolActivity(null)
      setCanRegenerate(false)
    }
  }

  /** 读完一个事件流;收到 done/error 就把 ctx.finished 置上。流断了(没结束)时正常返回,由调用方重连 */
  async function consumeStream(body: ReadableStream<Uint8Array>, ctx: TurnContext) {
    try {
      for await (const { event, data } of parseSse(body)) {
        handleEvent(event, data, ctx)
        if (ctx.finished) return
      }
    } catch (err) {
      if (err instanceof SyntaxError) throw new Error('回复格式异常')
      // 网络中断:交给调用方重连或报错
    }
  }

  /** 自动重连次数用尽:提示「连接中断」,由用户点「重新连接」手动重试 */
  function giveUpConnection(ctx: TurnContext) {
    ctx.connectionLost = true
    setReconnecting(false)
    setConnectionLost(true)
    setError('连接中断,请稍后重试')
  }

  /** 接上服务端上正在跑的这一轮:先收快照(状态、已生成文字、工具进度、重试信息),再收增量。
   * 连接失败或流又断了就按 1s/2s/4s 自动重连,最多 3 次。delayFirst 用于收流中断后的重连:
   * 先等 1s 再连;刷新/手动重连时立即连一次。 */
  async function attachTurn(targetId: string, ctx: TurnContext, delayFirst = false): Promise<void> {
    let waits = 0
    let needWait = delayFirst
    for (;;) {
      if (needWait) {
        setReconnecting(true)
        await sleep(RECONNECT_DELAYS[Math.min(waits, RECONNECT_DELAYS.length - 1)])
        waits += 1
      }
      needWait = true
      let res: Response | null = null
      try {
        res = await apiFetch(`/api/conversations/${encodeURIComponent(targetId)}/events`, {
          headers: { Accept: 'text/event-stream' },
        })
        if (!res.ok || !res.body) res = null
      } catch {
        res = null
      }
      if (!res || !res.body) {
        if (waits >= RECONNECT_DELAYS.length) return giveUpConnection(ctx)
        continue
      }
      setReconnecting(false)
      let gotEvent = false
      try {
        for await (const { event, data } of parseSse(res.body)) {
          gotEvent = true
          handleEvent(event, data, ctx)
          if (ctx.finished) return
        }
      } catch {
        // 流又断了,按中断继续重连
      }
      if (ctx.finished) return
      if (gotEvent) waits = 0 // 接上过就重新给足重连次数
      if (waits >= RECONNECT_DELAYS.length) return giveUpConnection(ctx)
    }
  }

  /** 一轮结束后的收尾(连接中断时保留状态,等用户手动重连) */
  function finishTurnState(ctx: TurnContext) {
    runningTools.current = []
    setToolActivity(null)
    setRetry(null)
    setReconnecting(false)
    setConnectionLost(false)
    setSending(false)
    if (ctx.targetId) onSaved?.()
  }

  /** 重新生成后从服务端拉一次消息,最终以服务端落盘的为准 */
  async function refreshMessages(targetId: string) {
    try {
      const conversation = await getConversation(targetId)
      setMessages(conversation.messages)
    } catch {
      // 拉不到就保留流式收到的内容
    }
  }

  /** 重新连上服务端上还在跑的这一轮(刷新后自动接上,或用户手动点「重新连接」) */
  async function resumeAttached(ctx: TurnContext) {
    if (!ctx.targetId) return
    ctx.connectionLost = false
    setError(null)
    setConnectionLost(false)
    setRetry(null)
    setSending(true)
    activeCtxRef.current = ctx
    try {
      await attachTurn(ctx.targetId, ctx)
      if (ctx.completed && !ctx.pushed) setSyncedItinerary(ctx.sentItinerary)
      if (ctx.completed && ctx.regenerate && ctx.targetId) await refreshMessages(ctx.targetId)
    } catch (err) {
      setError(errorMessage(err, '发生未知错误'))
    } finally {
      if (!ctx.connectionLost) finishTurnState(ctx)
    }
  }

  /** 发一轮 POST 请求并处理事件流;流断了自动接上服务端上的这一轮 */
  async function postTurn(path: string, body: Record<string, unknown> | null, ctx: TurnContext) {
    setError(null)
    setContextTooLong(false)
    setCanRegenerate(false)
    setConnectionLost(false)
    setRetry(null)
    setSending(true)
    activeCtxRef.current = ctx
    try {
      let res: Response
      try {
        res = await apiFetch(path, {
          method: 'POST',
          headers: body === null ? undefined : { 'Content-Type': 'application/json' },
          body: body === null ? undefined : JSON.stringify(body),
        })
      } catch {
        throw new Error('无法连接后端,请稍后重试')
      }
      if (!res.ok || !res.body) throw new Error(await describeHttpError(res))
      await consumeStream(res.body, ctx)
      if (!ctx.finished) {
        if (ctx.targetId) {
          await attachTurn(ctx.targetId, ctx, true)
        } else {
          throw new Error('回复中断,请重试')
        }
      }
      // 助手成功回复了,才算知道了面板上的改动。模型失败、中途断开时不推进:改动仍是"未同步",
      // 用户可以再点同步,下一条消息也会再带上
      if (ctx.completed && !ctx.failed && !ctx.pushed) setSyncedItinerary(ctx.sentItinerary)
      if (ctx.completed && ctx.regenerate && ctx.targetId) await refreshMessages(ctx.targetId)
    } catch (err) {
      setError(errorMessage(err, '发生未知错误'))
    } finally {
      if (!ctx.connectionLost) finishTurnState(ctx)
    }
  }

  // 刷新页面/打开会话时,最后一轮还在服务端跑:自动接上
  useEffect(() => {
    const turn = initialTurn
    if (!conversationId || !turn) return
    if (turn.status === 'running') {
      setMessages((prev) => withPartial(prev, turn.partial_text))
      setRetry(turn.retry)
      if (turn.tool_activity) {
        runningTools.current = [turn.tool_activity]
        setToolActivity(turn.tool_activity)
      }
      void resumeAttached({
        targetId: conversationId,
        clickedSync: false,
        regenerate: false,
        askedAt: initialMessages.length - 1,
        sentItinerary: initialItinerary,
        sentText: null,
        syncTurn: Boolean(turn.sync),
        pushed: false,
        finished: false,
        completed: false,
        failed: false,
        connectionLost: false,
      })
    } else if (turn.status === 'failed') {
      setMessages((prev) => withPartial(prev, turn.partial_text))
      setError(turn.error ?? '模型调用失败,请稍后重试')
      setContextTooLong(turn.code === 'context_too_long')
      setCanRegenerate(!turn.sync && turn.code !== 'context_too_long' && turn.code !== 'sync_failed')
    }
    // 只在打开会话时跑一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const saveState = convId ? '已保存' : messages.length > 0 ? '未保存' : '新行程'

  async function send(e: FormEvent) {
    e.preventDefault()
    const text = input.trim()
    if (!text || sending) return
    const targetId = convId
    setMessages((prev) => [...prev, { role: 'user', content: text }])
    setInput('')
    await postTurn(
      '/api/chat',
      {
        message: text,
        // 把面板上当前的行程一并发给后端,模型才能在它的基础上修改
        itinerary: itinerary ?? undefined,
        conversation_id: targetId ?? undefined,
        create_conversation: !targetId && onConversationCreated ? true : undefined,
      },
      {
        targetId,
        clickedSync: false,
        regenerate: false,
        askedAt: messages.length,
        sentItinerary: itinerary,
        sentText: text,
        syncTurn: false,
        pushed: false,
        finished: false,
        completed: false,
        failed: false,
        connectionLost: false,
      },
    )
  }

  /** 点"同步":不发新消息,只让助手知道面板上的改动,它回一句简短的理解 */
  async function sync() {
    if (sending || !convId || !unsynced) return
    await postTurn(
      '/api/chat',
      {
        sync: true,
        itinerary: itinerary ?? undefined,
        conversation_id: convId,
      },
      {
        targetId: convId,
        clickedSync: true,
        regenerate: false,
        askedAt: messages.length - 1,
        sentItinerary: itinerary,
        sentText: null,
        syncTurn: true,
        pushed: false,
        finished: false,
        completed: false,
        failed: false,
        connectionLost: false,
      },
    )
  }

  /** 重跑最新一轮失败态:从服务端最后一个已完成的节点继续,不重新发用户消息 */
  async function regenerate() {
    if (sending || !convId) return
    const targetId = convId
    // 先清掉上一次留下的半截输出,新的结果从头显示
    setMessages((prev) => withPartial(prev, ''))
    await postTurn(`/api/conversations/${encodeURIComponent(targetId)}/regenerate`, null, {
      targetId,
      clickedSync: false,
      regenerate: true,
      askedAt: messages.length - 1,
      sentItinerary: null,
      sentText: null,
      syncTurn: false,
      pushed: false,
      finished: false,
      completed: false,
      failed: false,
      connectionLost: false,
    })
  }

  /** 连接中断后手动重试:接着连服务端上的这一轮 */
  function reconnect() {
    const ctx = activeCtxRef.current
    if (!ctx?.targetId || reconnecting) return
    void resumeAttached(ctx)
  }

  return (
    <div className="workspace">
      <section className="chat" aria-label="与助理对话">
        <header className="panel-head">
          <h2>对话</h2>
        </header>
        <div className="stream" ref={streamRef}>
          {messages.length === 0 && !sending && (
            <div className="empty-note">
              <svg className="glyph" viewBox="0 0 26 26" fill="none" aria-hidden="true">
                <circle cx="13" cy="13" r="9.6" stroke="currentColor" strokeWidth="1.1" />
                <circle cx="13" cy="13" r="2.6" fill="currentColor" />
                <path
                  d="M13 3.4v3M13 19.6v3M3.4 13h3M19.6 13h3"
                  stroke="currentColor"
                  strokeWidth="1.1"
                  strokeLinecap="round"
                />
              </svg>
              <b>先说说这趟旅行</b>
              去哪里、几天、和谁、想要什么节奏。我会先给一版草稿,再一起改。我主要规划国内行程,也可以回答其他问题、帮你联网查资料。
            </div>
          )}
          <ul aria-label="对话">
            {messages.map((m, i) => (
              <Fragment key={i}>
                <li data-role={m.role}>
                  {m.role === 'user' ? (
                    <div className="bubble">{m.content}</div>
                  ) : (
                    <div className="text">
                      <span className="who">
                        助理
                        {m.unfinished && <span className="unfinished">未完成</span>}
                      </span>
                      {m.content.split(/\n{2,}/).map((p, j) => (
                        <p key={j}>{p}</p>
                      ))}
                    </div>
                  )}
                </li>
                {notices
                  .filter((n) => n.after === i)
                  .map((n, j) => (
                    <li key={`notice-${j}`} data-role="notice" className="note-line">
                      {n.text}
                    </li>
                  ))}
              </Fragment>
            ))}
          </ul>
          {sending && reconnecting && (
            <p className="tool-activity" role="status">
              正在恢复连接…
            </p>
          )}
          {sending && !reconnecting && retry && (
            <p className="tool-activity" role="status">
              正在重试 ({retry.attempt}/{retry.total})…
            </p>
          )}
          {sending && !reconnecting && !retry && toolActivity && (
            <p className="tool-activity" role="status">
              <span>{toolActivity}</span>
              <span className="dots" data-testid="tool-dots" aria-hidden="true">
                <i />
                <i />
                <i />
              </span>
            </p>
          )}
          {/* 等待回复(含思考、点同步等助手回话):文字下面三个点闪烁,回复结束才消失 */}
          {sending && !reconnecting && !retry && !toolActivity && (
            <div className="typing" role="status">
              <span className="sr-only">助理正在回复</span>
              <i aria-hidden="true" />
              <i aria-hidden="true" />
              <i aria-hidden="true" />
            </div>
          )}
        </div>
        {error && <p role="alert">{error}</p>}
        {error && contextTooLong && onStartFromItinerary && (
          <button
            type="button"
            className="chat-recover"
            onClick={() => onStartFromItinerary(itinerary)}
          >
            从当前行程开启新对话
          </button>
        )}
        {canRegenerate && convId && !contextTooLong && (
          <button type="button" className="chat-recover" onClick={regenerate} disabled={sending}>
            重新生成
          </button>
        )}
        {connectionLost && convId && (
          <button type="button" className="chat-recover" onClick={reconnect} disabled={reconnecting}>
            重新连接
          </button>
        )}
        <NotesPanel notes={notes} onEdit={editNote} onDelete={removeNote} disabled={sending} />
        <form className="composer" ref={formRef} onSubmit={send}>
          <textarea
            ref={inputRef}
            rows={1}
            value={input}
            disabled={sending}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              // Enter 发送,Shift+Enter 换行;输入法选词时的回车不算
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                formRef.current?.requestSubmit()
              }
            }}
            placeholder="说说你想去哪里玩"
            aria-label="消息"
          />
          <button type="submit" className="send" aria-label="发送" disabled={sending || !input.trim()}>
            <svg width="15" height="15" viewBox="0 0 15 15" fill="none" aria-hidden="true">
              <path
                d="M7.5 12.2V3.2M3.6 6.9 7.5 3l3.9 3.9"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
        </form>
        <div className="hint">
          <span>Enter 发送 · Shift + Enter 换行</span>
          <span>{saveState}</span>
        </div>
      </section>
      <ItineraryPanel
        itinerary={itinerary}
        unsynced={unsynced}
        onSync={convId && !sending ? sync : undefined}
        onChange={canEdit ? editItinerary : undefined}
      />
    </div>
  )
}
