import { useCallback, useEffect, useRef, useState } from 'react'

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

/** 当前打开的会话。key 只在"打开/新建"时变化,让 Chat 整体重置;聊天中途创建会话不会重置它。 */
type Session = { key: number; conversation: Conversation | null }

export default function App() {
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [session, setSession] = useState<Session>({ key: 0, conversation: null })
  const [error, setError] = useState<string | null>(null)
  const [sidebarOpen, setSidebarOpen] = useState(loadSidebarOpen)
  // 最新的会话 key:被替换掉的旧聊天(回复还在流式输出)不能再改侧栏高亮
  const currentKey = useRef(session.key)
  useEffect(() => {
    currentKey.current = session.key
  }, [session.key])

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
      .then((list) => {
        if (!cancelled) setConversations(list)
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err, '无法加载历史行程'))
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


  return (
    <main className="app">
      <header className="app-header">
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
          <h1>旅游规划 Agent</h1>
        </div>
        <BackendStatus />
      </header>
      {error && (
        <p role="alert" className="app-error">
          {error}
        </p>
      )}
      <div className="app-body" data-sidebar={sidebarOpen ? 'open' : 'closed'}>
        {sidebarOpen && (
          <History
            conversations={conversations}
            activeId={activeId}
            onOpen={open}
            onNew={startNew}
            onDelete={remove}
          />
        )}
        <Chat
          key={session.key}
          conversationId={session.conversation?.id ?? null}
          initialMessages={session.conversation?.messages}
          initialItinerary={session.conversation?.itinerary ?? null}
          onConversationCreated={(id) => {
            if (currentKey.current === session.key) setActiveId(id)
          }}
          onSaved={refresh}
        />
      </div>
    </main>
  )
}
