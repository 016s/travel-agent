import { useState } from 'react'
import type { FormEvent } from 'react'

import type { Note } from './conversations'

/**
 * 这次旅行的偏好笔记(ADR-0005):用户可见、可改、可删。
 * 用户删掉的条目,助手不会再自己补回;推测的条目标「(推测)」,用户亲手改写之后就算明说。
 * 没有笔记时不显示。回复进行中(disabled)不能改删,免得和助手这一轮的写入打架。
 */
export default function NotesPanel({
  notes,
  onEdit,
  onDelete,
  disabled = false,
}: {
  notes: Note[]
  onEdit: (id: number, text: string) => void
  onDelete: (id: number) => void
  disabled?: boolean
}) {
  const [editing, setEditing] = useState<number | null>(null)
  const [draft, setDraft] = useState('')

  if (notes.length === 0) return null

  function start(note: Note) {
    setEditing(note.id)
    setDraft(note.text)
  }

  function submit(e: FormEvent, note: Note) {
    e.preventDefault()
    const text = draft.trim()
    setEditing(null)
    if (text && text !== note.text) onEdit(note.id, text)
  }

  return (
    <details className="notes" aria-label="偏好笔记">
      <summary>偏好笔记({notes.length})</summary>
      <ul>
        {notes.map((note) => (
          <li key={note.id}>
            {editing === note.id ? (
              <form onSubmit={(e) => submit(e, note)} onKeyDown={(e) => e.key === 'Escape' && setEditing(null)}>
                <input aria-label="笔记内容" value={draft} onChange={(e) => setDraft(e.target.value)} autoFocus />
                <button type="submit" className="btn btn-sm btn-primary" disabled={!draft.trim()}>
                  保存
                </button>
                <button type="button" className="btn btn-sm" onClick={() => setEditing(null)}>
                  取消
                </button>
              </form>
            ) : (
              <>
                <span className="note-text">
                  {note.text}
                  {note.source === 'inferred' && <em>(推测)</em>}
                </span>
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={`修改 ${note.text}`}
                  disabled={disabled}
                  onClick={() => start(note)}
                >
                  修改
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  aria-label={`删除 ${note.text}`}
                  disabled={disabled}
                  onClick={() => onDelete(note.id)}
                >
                  删除
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
    </details>
  )
}
