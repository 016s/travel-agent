import { Fragment, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'

import ItineraryPanel from './ItineraryPanel'
import { parseItinerary } from './itinerary'
import type { Itinerary } from './itinerary'
import { parseSse } from './sse'
import { toolActivityText, withToolStatus } from './toolActivity'

import { apiFetch } from './api'
import { deleteNote, errorMessage, updateNote } from './conversations'
import type { ChatMessage, Note } from './conversations'
import NotesPanel from './NotesPanel'

type Props = {
  conversationId?: string | null
  initialMessages?: ChatMessage[]
  initialItinerary?: Itinerary | null
  initialNotes?: Note[]
  /** 传入后,第一次发送会让后端新建会话;后端告知新会话 id 时调用 */
  onConversationCreated?: (id: string) => void
  /** 一轮对话结束(成功或失败)后调用,后端已经保存了对话 */
  onSaved?: () => void
  /** 对话太长、超出模型上下文时,用户选择带着当前行程开启新对话 */
  onStartFromItinerary?: (itinerary: Itinerary | null) => void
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

function appendToLast(messages: ChatMessage[], delta: string): ChatMessage[] {
  const last = messages[messages.length - 1]
  return [...messages.slice(0, -1), { ...last, content: last.content + delta }]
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
  const [toolActivity, setToolActivity] = useState<string | null>(null)
  // 同一轮里几个查询是同时进行的:正在进行的都记着,最后一个结束才清掉提示,不是第一个结束就清
  const runningTools = useRef<string[]>([])
  // 刷新页面时先拿服务端存的行程,再看有没有没同步的草稿盖上去
  const [itinerary, setItinerary] = useState<Itinerary | null>(
    () => loadDraft(conversationId, initialItinerary) ?? initialItinerary,
  )
  const [notes, setNotes] = useState<Note[]>(initialNotes)
  // 对话里的系统提示行:「已记住:……」「已同步:……」。只是界面提示,不属于对话内容,
  // 所以不放进 messages(messages 会发给后端、存进会话)。after 是它出现在第几条消息之后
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

  const saveState = convId ? '已保存' : messages.length > 0 ? '未保存' : '新行程'

  async function send(e: FormEvent) {
    e.preventDefault()
    const text = input.trim()
    if (!text || sending) return

    const history: ChatMessage[] = [...messages, { role: 'user', content: text }]
    setMessages(history)
    setInput('')
    await runTurn(history, false)
  }

  /** 点"同步":不发新消息,只让助手知道面板上的改动,它回一句简短的理解 */
  async function sync() {
    if (sending || !convId || !unsynced) return
    await runTurn(messages, true)
  }

  /** 向后端发一轮请求并处理返回的事件流。history 是发出的对话;clickedSync 为真时是点「同步」发的请求 */
  async function runTurn(history: ChatMessage[], clickedSync: boolean) {
    setError(null)
    setContextTooLong(false)
    setSending(true)
    const askedAt = history.length - 1 // 本轮请求带的最后一条消息;提示行出现在它后面
    const sentItinerary = itinerary // 这一轮交给后端的面板行程;回复成功后才算助手知道了

    // 助手气泡在第一段文字到达时才创建,出错时不会留下空消息
    let started = false
    let finished = false
    let completed = false // 收到 done(没有中断)
    let failed = false // 收到 error
    let pushed = false // 助手推来了新行程,它已经把面板上的行程当作基础改过了
    // 本轮请求要写入的会话;state 里的 convId 在这次异步发送中不会更新,所以用局部变量跟踪
    let targetId = convId
    try {
      let res: Response
      try {
        res = await apiFetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          // 把面板上当前的行程一并发给后端,模型才能在它的基础上修改
          body: JSON.stringify({
            messages: history,
            itinerary: itinerary ?? undefined,
            conversation_id: targetId ?? undefined,
            create_conversation: !targetId && onConversationCreated ? true : undefined,
            sync: clickedSync ? true : undefined,
          }),
        })
      } catch {
        throw new Error('无法连接后端,请稍后重试')
      }
      if (!res.ok || !res.body) throw new Error(await describeHttpError(res))

      try {
        for await (const { event, data } of parseSse(res.body)) {
          if (event === 'delta') {
            const { text: delta } = data as { text: string }
            const first = !started
            started = true
            setMessages((prev) =>
              first
                ? [...prev, { role: 'assistant', content: delta }]
                : appendToLast(prev, delta),
            )
          } else if (event === 'conversation') {
            targetId = (data as { id: string }).id
            setConvId(targetId)
            onConversationCreated?.(targetId)
          } else if (event === 'itinerary') {
            // 行程数据畸形时保留原行程,只提示错误,不中断后续事件
            try {
              const fromAgent = parseItinerary(data)
              pushed = true
              setItinerary(fromAgent)
              setSyncedItinerary(fromAgent)
              setUndoStack([])
            } catch {
              setError('收到的行程数据格式异常,已保留原行程')
            }
          } else if (event === 'note') {
            const note = data as Note
            setNotes((prev) => withNote(prev, note))
            addNotice(askedAt, `已记住${note.source === 'inferred' ? '(推测)' : ''}:${note.text}`)
          } else if (event === 'synced') {
            addNotice(askedAt, '已同步:助理已收到你的改动')
          } else if (event === 'tool') {
            const { status, label } = data as { status: string; label: string }
            runningTools.current = withToolStatus(runningTools.current, status, label)
            setToolActivity(toolActivityText(runningTools.current))
          } else if (event === 'error') {
            finished = true
            failed = true
            const { message, code } = data as { message: string; code?: string }
            setError(message)
            setContextTooLong(code === 'context_too_long')
            if (code === 'sync_failed') {
              // 同步没成功,助手不知道面板上的改动;发消息的那一次就当没发出去
              if (!clickedSync) {
                const unsent = history[history.length - 1].content
                setMessages(history.slice(0, -1))
                setInput((current) => current || unsent)
              }
            }
          } else if (event === 'done') {
            finished = true
            completed = true
          }
        }
      } catch (err) {
        if (err instanceof SyntaxError) throw new Error('回复格式异常')
        throw new Error('回复中断,请重试')
      }
      if (!finished) throw new Error('回复中断,请重试')
      // 助手成功回复了,才算知道了面板上的改动。模型失败、中途断开时不推进:改动仍是"未同步",
      // 用户可以再点同步,下一条消息也会再带上
      if (completed && !failed && !pushed) setSyncedItinerary(sentItinerary)
    } catch (err) {
      setError(errorMessage(err, '发生未知错误'))
    } finally {
      runningTools.current = []
      setToolActivity(null)
      setSending(false)
      if (targetId) onSaved?.()
    }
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
                      <span className="who">助理</span>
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
          {toolActivity && (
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
          {sending && !toolActivity && (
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
        <NotesPanel notes={notes} onEdit={editNote} onDelete={removeNote} disabled={sending} />
        <form className="composer" ref={formRef} onSubmit={send}>
          <textarea
            ref={inputRef}
            rows={1}
            value={input}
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
