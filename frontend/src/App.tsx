import { useCallback, useEffect, useRef, useState } from 'react'

import AccessGate from './AccessGate'
import { onAccessRequired } from './api'
import BackendStatus from './BackendStatus'
import Chat from './Chat'
import {
  deleteConversation,
  errorMessage,
  getConversation,
  listConversations,
} from './conversations'
import type { Conversation, ConversationSummary } from './conversations'
import History from './History'
import type { Itinerary } from './itinerary'

const SIDEBAR_KEY = 'travel-agent:sidebar-open'

/** 读取上次的收放状态;没存过或 localStorage 不可用(隐私模式等)时默认展开。 */
function loadSidebarOpen(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_KEY) !== 'false'
  } catch {
    return true
  }
}

function saveSidebarOpen(open: boolean): void {
  try {
    localStorage.setItem(SIDEBAR_KEY, String(open))
  } catch {
    // 存不了就只在本次页面内生效
  }
}

const ACTIVE_KEY = 'travel-agent:active-conversation'

function loadActiveId(): string | null {
  try {
    return localStorage.getItem(ACTIVE_KEY)
  } catch {
    return null
  }
}

/** 记住(或用 null 清除)当前打开的行程,刷新页面后据此恢复。 */
function saveActiveId(id: string | null): void {
  try {
    if (id) localStorage.setItem(ACTIVE_KEY, id)
    else localStorage.removeItem(ACTIVE_KEY)
  } catch {
    // 存不了就只在本次页面内生效
  }
}

/** 当前打开的会话。key 只在"打开/新建"时变化,让 Chat 整体重置;聊天中途创建会话不会重置它。
 * seedItinerary:对话太长时"从当前行程开启新对话",新会话带着的行程(没有已保存的会话)。 */
type Session = { key: number; conversation: Conversation | null; seedItinerary?: Itinerary | null }

export default function App() {
  // null = 列表还没加载完,侧栏显示"加载中",避免先闪一下"还没有历史行程"
  const [conversations, setConversations] = useState<ConversationSummary[] | null>(null)
  const [activeId, setActiveIdState] = useState<string | null>(null)
  const [session, setSession] = useState<Session>({ key: 0, conversation: null })
  const [error, setError] = useState<string | null>(null)
  const [sidebarOpen, setSidebarOpen] = useState(loadSidebarOpen)
  // 公开部署时后端要访问口令:任何请求收到 401 就显示口令页(没开口令的后端永远不会触发)
  const [needsCode, setNeedsCode] = useState(false)
  useEffect(() => onAccessRequired(() => setNeedsCode(true)), [])
  // 最新的会话 key:被替换掉的旧聊天(回复还在流式输出)不能再改侧栏高亮
  const currentKey = useRef(session.key)
  useEffect(() => {
    currentKey.current = session.key
  }, [session.key])

  const setActiveId = useCallback((id: string | null) => {
    setActiveIdState(id)
    saveActiveId(id)
  }, [])

  const refresh = useCallback(async () => {
    try {
      setConversations(await listConversations())
    } catch (err) {
      setError(errorMessage(err, '无法加载历史行程'))
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    listConversations()
      .then(async (list) => {
        if (cancelled) return
        setConversations(list)
        // 刷新页面后恢复上次打开的行程;它已被删除就清掉记录,回到空白
        const id = loadActiveId()
        if (!id) return
        if (!list.some((c) => c.id === id)) {
          saveActiveId(null)
          return
        }
        const conversation = await getConversation(id)
        // 恢复期间用户已经自己打开了别的行程,就不要覆盖
        if (cancelled || currentKey.current !== 0) return
        setActiveIdState(id)
        setSession((s) => ({ key: s.key + 1, conversation }))
      })
      .catch((err) => {
        if (cancelled) return
        setConversations((prev) => prev ?? [])
        setError(errorMessage(err, '无法加载历史行程'))
      })
    return () => {
      cancelled = true
    }
  }, [])

  async function open(id: string) {
    try {
      const conversation = await getConversation(id)
      setError(null)
      setActiveId(id)
      setSession((s) => ({ key: s.key + 1, conversation }))
    } catch (err) {
      setError(errorMessage(err, '无法打开行程'))
      void refresh()
    }
  }

  function startNew() {
    setError(null)
    setActiveId(null)
    setSession((s) => ({ key: s.key + 1, conversation: null }))
  }

  /** 对话太长:丢掉旧对话,只带着当前行程开一个新会话(首次发送时由后端新建并保存)。 */
  function startFromItinerary(itinerary: Itinerary | null) {
    setError(null)
    setActiveId(null)
    setSession((s) => ({ key: s.key + 1, conversation: null, seedItinerary: itinerary }))
  }

  async function remove(id: string) {
    try {
      await deleteConversation(id)
    } catch (err) {
      // 删除失败:保留当前会话,只提示错误
      setError(errorMessage(err, '删除失败'))
      void refresh()
      return
    }
    if (id === activeId) startNew()
    void refresh()
  }

  if (needsCode) return <AccessGate onUnlocked={() => window.location.reload()} />

  return (
    <main className="app">
      <header className="topbar">
        <div className="app-title">
          <button
            type="button"
            className="sidebar-toggle"
            aria-label={sidebarOpen ? '收起历史行程' : '展开历史行程'}
            aria-expanded={sidebarOpen}
            aria-controls="history-sidebar"
            onClick={() => {
              saveSidebarOpen(!sidebarOpen)
              setSidebarOpen(!sidebarOpen)
            }}
          >
            <span aria-hidden="true" className="sidebar-toggle-icon" />
          </button>
          <h1 className="brand">
            <svg width="17" height="17" viewBox="0 0 17 17" fill="none" aria-hidden="true">
              <circle cx="8.5" cy="8.5" r="6.4" stroke="currentColor" strokeWidth="1.1" />
              <circle cx="8.5" cy="8.5" r="1.7" fill="currentColor" />
            </svg>
            <span className="wordmark">VOYAGE</span>
            <span className="divider" aria-hidden="true" />
            <span className="brand-sub">行程助理</span>
          </h1>
        </div>
        <div className="topbar-right">
          <BackendStatus />
        </div>
      </header>
      {error && (
        <p role="alert" className="app-error">
          {error}
        </p>
      )}
      <div className="app-body" data-sidebar={sidebarOpen ? 'open' : 'closed'}>
        {/* 收起时不卸载,而是靠样式收窄淡出,这样才有动画;inert 让键盘和读屏都用不到它 */}
        <div className="rail" aria-hidden={!sidebarOpen || undefined} inert={!sidebarOpen}>
          <History
            conversations={conversations}
            activeId={activeId}
            onOpen={open}
            onNew={startNew}
            onDelete={remove}
          />
        </div>
        <Chat
          key={session.key}
          conversationId={session.conversation?.id ?? null}
          initialMessages={session.conversation?.messages}
          initialItinerary={session.conversation?.itinerary ?? session.seedItinerary ?? null}
          initialNotes={session.conversation?.notes}
          initialTurn={session.conversation?.turn ?? null}
          onConversationCreated={(id) => {
            if (currentKey.current === session.key) setActiveId(id)
          }}
          onSaved={refresh}
          onStartFromItinerary={startFromItinerary}
        />
      </div>
    </main>
  )
}
