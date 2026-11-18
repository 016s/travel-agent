import { useState } from 'react'
import type { FormEvent } from 'react'

import ItineraryPanel from './ItineraryPanel'
import { parseItinerary } from './itinerary'
import type { Itinerary } from './itinerary'
import { parseSse } from './sse'

import { API_BASE_URL, errorMessage } from './conversations'
import type { ChatMessage } from './conversations'

type Props = {
  conversationId?: string | null
  initialMessages?: ChatMessage[]
  initialItinerary?: Itinerary | null
  /** 传入后,第一次发送会让后端新建会话;后端告知新会话 id 时调用 */
  onConversationCreated?: (id: string) => void
  /** 一轮对话结束(成功或失败)后调用,后端已经保存了对话 */
  onSaved?: () => void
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
  onConversationCreated,
  onSaved,
}: Props) {
  const [convId, setConvId] = useState<string | null>(conversationId)
  const [messages, setMessages] = useState<ChatMessage[]>(initialMessages)
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [itinerary, setItinerary] = useState<Itinerary | null>(initialItinerary)

  async function send(e: FormEvent) {
    e.preventDefault()
    const text = input.trim()
    if (!text || sending) return

    const history: ChatMessage[] = [...messages, { role: 'user', content: text }]
    setMessages(history)
    setInput('')
    setError(null)
    setSending(true)

    // 助手气泡在第一段文字到达时才创建,出错时不会留下空消息
    let started = false
    let finished = false
    // 本轮请求要写入的会话;state 里的 convId 在这次异步发送中不会更新,所以用局部变量跟踪
    let targetId = convId
    try {
      let res: Response
      try {
        res = await fetch(`${API_BASE_URL}/api/chat`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          // 把面板上当前的行程一并发给后端,模型才能在它的基础上修改
          body: JSON.stringify({
            messages: history,
            itinerary: itinerary ?? undefined,
            conversation_id: targetId ?? undefined,
            create_conversation: !targetId && onConversationCreated ? true : undefined,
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
              setItinerary(parseItinerary(data))
            } catch {
              setError('收到的行程数据格式异常,已保留原行程')
            }
          } else if (event === 'error') {
            finished = true
            setError((data as { message: string }).message)
          } else if (event === 'done') {
            finished = true
          }
        }
      } catch (err) {
        if (err instanceof SyntaxError) throw new Error('回复格式异常')
        throw new Error('回复中断,请重试')
      }
      if (!finished) throw new Error('回复中断,请重试')
    } catch (err) {
      setError(errorMessage(err, '发生未知错误'))
    } finally {
      setSending(false)
      if (targetId) onSaved?.()
    }
  }

  return (
    <div className="workspace">
      <section className="chat">
        <ul aria-label="对话">
          {messages.map((m, i) => (
            <li key={i} data-role={m.role}>
              {m.content}
            </li>
          ))}
        </ul>
        {error && <p role="alert">{error}</p>}
        <form onSubmit={send}>
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="说说你想去哪里玩"
            aria-label="消息"
          />
          <button type="submit" disabled={sending}>
            发送
          </button>
        </form>
      </section>
      <ItineraryPanel itinerary={itinerary} />
    </div>
  )
}
