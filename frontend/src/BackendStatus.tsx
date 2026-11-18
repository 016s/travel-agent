import { useEffect, useState } from 'react'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

type Status = 'checking' | 'connected' | 'disconnected'

const LABELS: Record<Status, string> = {
  checking: '正在连接后端…',
  connected: '后端已连接',
  disconnected: '后端未连接',
}

export default function BackendStatus() {
  const [status, setStatus] = useState<Status>('checking')

  useEffect(() => {
    let cancelled = false
    fetch(`${API_BASE_URL}/api/health`)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(String(res.status)))))
      .then((body) => {
        if (!cancelled) setStatus(body.status === 'ok' ? 'connected' : 'disconnected')
      })
      .catch(() => {
        if (!cancelled) setStatus('disconnected')
      })
    return () => {
      cancelled = true
    }
  }, [])

  return (
    <p role="status" className="backend-status" data-status={status}>
      {LABELS[status]}
    </p>
  )
}
