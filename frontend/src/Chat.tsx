import { useState } from 'react'
import type { FormEvent } from 'react'

import { parseSse } from './sse'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

type ChatMessage = { role: 'user' | 'assistant'; content: string }

export default function Chat() {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function send(e: FormEvent) {
    e.preventDefault()
    const text = input.trim()
    if (!text || sending) return

    const history: ChatMessage[] = [...messages, { role: 'user', content: text }]
    setMessages([...history, { role: 'assistant', content: '' }])
    setInput('')
    setError(null)
    setSending(true)

    try {
      const res = await fetch(`${API_BASE_URL}/api/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: history }),
      })
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`)
      for await (const { event, data } of parseSse(res.body)) {
        if (event === 'delta') {
          const { text: delta } = data as { text: string }
          setMessages((prev) => {
            const last = prev[prev.length - 1]
            return [...prev.slice(0, -1), { ...last, content: last.content + delta }]
          })
        } else if (event === 'error') {
          setError((data as { message: string }).message)
        }
      }
    } catch {
      setError('无法连接后端,请稍后重试')
    } finally {
      setSending(false)
    }
  }

  return (
    <section>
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
  )
}
