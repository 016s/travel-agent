import { useState } from 'react'
import type { FormEvent } from 'react'

import { API_BASE_URL, setAccessCode } from './api'

/** 公开部署时的口令页:后端回 401 后显示。口令对了就存下来并通知调用方(App 里是重新加载页面)。 */
export default function AccessGate({ onUnlocked }: { onUnlocked: () => void }) {
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    const typed = code.trim()
    if (!typed || busy) return
    setBusy(true)
    setError(null)
    try {
      // 只验证,不走 apiFetch:输错时不该再弹一次口令页
      const res = await fetch(`${API_BASE_URL}/api/access`, { headers: { 'X-Access-Code': typed } })
      if (res.status === 429) {
        setError('输错次数太多了,请过一会儿再试')
        return
      }
      if (!res.ok) throw new Error(String(res.status))
      const body = (await res.json()) as { ok?: unknown }
      if (body.ok === true) {
        setAccessCode(typed)
        onUnlocked()
      } else {
        setError('口令不对,请重新输入')
      }
    } catch {
      setError('无法连接后端,请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="access-gate">
      <form className="access-card" onSubmit={submit}>
        <h1 className="brand">
          <span className="wordmark">VOYAGE</span>
          <span className="divider" aria-hidden="true" />
          <span className="brand-sub">行程助理</span>
        </h1>
        <p className="access-hint">这是一个演示站,需要访问口令才能使用。口令由邀请你的人提供。</p>
        <label htmlFor="access-code">访问口令</label>
        <input
          id="access-code"
          type="password"
          autoComplete="off"
          autoFocus
          value={code}
          onChange={(e) => setCode(e.target.value)}
        />
        {error && <p role="alert">{error}</p>}
        <button type="submit" disabled={busy || !code.trim()}>
          {busy ? '验证中…' : '进入'}
        </button>
      </form>
    </main>
  )
}
