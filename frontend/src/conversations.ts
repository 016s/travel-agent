import { apiFetch } from './api'
import { parseItinerary } from './itinerary'
import type { Itinerary } from './itinerary'

export type ChatMessage = { role: 'user' | 'assistant'; content: string; unfinished?: boolean }
/** 最后一轮的状态摘要(ADR-0012):running=服务端还在执行,failed=失败可重新生成,done=正常结束 */
export type TurnSnapshot = {
  turn_id: string | null
  status: 'running' | 'failed' | 'done'
  partial_text: string
  tool_activity: string | null
  retry: { attempt: number; total: number } | null
  error: string | null
  code: string | null
  /** 这一轮是点「同步」触发的:失败时不单独给「重新生成」按钮 */
  sync?: boolean
}
export type ConversationSummary = { id: string; title: string; updated_at: string }
/** 偏好笔记的一条:stated=用户明说,inferred=推测(界面上标「(推测)」) */
export type Note = { id: number; topic: string; text: string; source: 'stated' | 'inferred' }
export type Conversation = ConversationSummary & {
  messages: ChatMessage[]
  itinerary: Itinerary | null
  notes: Note[]
  turn?: TurnSnapshot | null
}

async function request(path: string, init?: RequestInit): Promise<Response> {
  let res: Response
  try {
    res = await apiFetch(path, init)
  } catch {
    throw new Error('无法连接后端,请稍后重试')
  }
  if (res.status === 401) throw new Error('需要访问口令')
  if (res.status === 429) throw new Error('请求太频繁,请稍后再试')
  if (!res.ok) throw new Error(res.status === 404 ? '行程不存在或已被删除' : `服务异常(HTTP ${res.status})`)
  return res
}

export async function listConversations(): Promise<ConversationSummary[]> {
  return (await request('/api/conversations')).json()
}

export async function getConversation(id: string): Promise<Conversation> {
  const raw = await (await request(`/api/conversations/${encodeURIComponent(id)}`)).json()
  return { ...raw, itinerary: raw.itinerary ? parseItinerary(raw.itinerary) : null, notes: raw.notes ?? [] }
}

export async function updateNote(conversationId: string, noteId: number, text: string): Promise<Note> {
  const path = `/api/conversations/${encodeURIComponent(conversationId)}/notes/${noteId}`
  return (
    await request(path, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    })
  ).json()
}

export async function deleteNote(conversationId: string, noteId: number): Promise<void> {
  await request(`/api/conversations/${encodeURIComponent(conversationId)}/notes/${noteId}`, { method: 'DELETE' })
}

export async function deleteConversation(id: string): Promise<void> {
  await request(`/api/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

/** 取错误里的可读信息;不是 Error 对象时用兜底文案。 */
export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error ? err.message : fallback
}
