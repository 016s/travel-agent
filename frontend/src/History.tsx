import type { ConversationSummary } from './conversations'

type Props = {
  /** null 表示列表还在加载 */
  conversations: ConversationSummary[] | null
  activeId: string | null
  onOpen: (id: string) => void
  onNew: () => void
  onDelete: (id: string) => void
}

function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return `${d.getMonth() + 1}月${d.getDate()}日`
}

export default function History({ conversations, activeId, onOpen, onNew, onDelete }: Props) {
  return (
    <nav id="history-sidebar" className="history" aria-label="历史行程">
      <button type="button" className="history-new" onClick={onNew}>
        <svg width="13" height="13" viewBox="0 0 13 13" fill="none" aria-hidden="true">
          <path d="M6.5 1.8v9.4M1.8 6.5h9.4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
        新建行程
      </button>
      <div className="history-head">
        <span className="label">行程</span>
        {conversations && <span className="meta">{conversations.length}</span>}
      </div>
      {conversations === null ? (
        <p className="history-empty" role="status">
          加载中…
        </p>
      ) : conversations.length === 0 ? (
        <p className="history-empty">还没有历史行程</p>
      ) : (
        <ul>
          {conversations.map((c) => (
            <li key={c.id} data-active={c.id === activeId}>
              <button
                type="button"
                className="history-open"
                aria-current={c.id === activeId ? 'true' : undefined}
                onClick={() => onOpen(c.id)}
              >
                <span className="history-title">{c.title}</span>
                <small>{formatTime(c.updated_at)}</small>
              </button>
              <button
                type="button"
                className="history-delete"
                aria-label={`删除 ${c.title}`}
                onClick={() => onDelete(c.id)}
              >
                <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
                  <path d="M2.4 2.4l7.2 7.2M9.6 2.4 2.4 9.6" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
                </svg>
              </button>
            </li>
          ))}
        </ul>
      )}
    </nav>
  )
}
