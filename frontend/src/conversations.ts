import { parseItinerary } from './itinerary'
import type { Itinerary } from './itinerary'

export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

export type ChatMessage = { role: 'user' | 'assistant'; content: string }
export type ConversationSummary = { id: string; title: string; updated_at: string }
export type Conversation = ConversationSummary & {
  messages: ChatMessage[]
  itinerary: Itinerary | null
}

async function request(path: string, init?: RequestInit): Promise<Response> {
  let res: Response
  try {
    res = await fetch(`${API_BASE_URL}${path}`, init)
  } catch {
    throw new Error('无法连接后端,请稍后重试')
  }
  if (!res.ok) throw new Error(res.status === 404 ? '行程不存在或已被删除' : `服务异常(HTTP ${res.status})`)
  return res
}

export async function listConversations(): Promise<ConversationSummary[]> {
  return (await request('/api/conversations')).json()
}

export async function getConversation(id: string): Promise<Conversation> {
  const raw = await (await request(`/api/conversations/${encodeURIComponent(id)}`)).json()
  return { ...raw, itinerary: raw.itinerary ? parseItinerary(raw.itinerary) : null }
}

export async function deleteConversation(id: string): Promise<void> {
  await request(`/api/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

/** 取错误里的可读信息;不是 Error 对象时用兜底文案。 */
export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error ? err.message : fallback
}
