import type { BootstrapPayload, DoctorReport, MessageItem, Session } from './types'

export async function fetchBootstrap(): Promise<BootstrapPayload> {
  const res = await fetch('/api/bootstrap')
  if (!res.ok) throw new Error(`加载总览失败 (${res.status})`)
  return res.json()
}

export async function fetchMessages(
  provider: string,
  sessionId: string,
  limit = 200
): Promise<{
  provider: string
  session_id: string
  session: Session | null
  messages: MessageItem[]
  meta: { has_more?: boolean; status?: string; status_reason?: string; backend?: string }
}> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/messages?limit=${limit}`
  )
  if (!res.ok) throw new Error(`加载消息失败 (${res.status})`)
  return res.json()
}

export async function markSessionRead(
  provider: string,
  sessionId: string,
  payload: { message_id?: string | null; timestamp_ms?: number; ordinal?: number; source?: string } = {}
): Promise<void> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/read`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message_id: payload.message_id ?? null,
        timestamp_ms: payload.timestamp_ms ?? 0,
        ordinal: payload.ordinal ?? 0,
        source: payload.source ?? 'web:manual',
      }),
    }
  )
  if (!res.ok) throw new Error(`标记已读失败 (${res.status})`)
}

export async function fetchAnalytics(params: { project_key?: string; provider?: string }) {
  const q = new URLSearchParams()
  if (params.project_key) q.set('project_key', params.project_key)
  if (params.provider) q.set('provider', params.provider)
  const res = await fetch(`/api/analytics?${q.toString()}`)
  if (!res.ok) throw new Error(`加载统计失败 (${res.status})`)
  return res.json()
}

export async function fetchDoctor(): Promise<DoctorReport> {
  const res = await fetch('/api/doctor')
  if (!res.ok) throw new Error(`运行自检失败 (${res.status})`)
  return res.json()
}

export function fmtTokens(n: number | null | undefined): string {
  if (n === null || n === undefined) return '不可用'
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`
  return String(n)
}

export function fmtRelativeTime(tsMs: number): string {
  if (!tsMs) return '-'
  const diff = Math.max(0, Math.floor((Date.now() - tsMs) / 1000))
  if (diff < 60) return `${diff}秒前`
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)}小时前`
  return `${Math.floor(diff / 86400)}天前`
}

export function fmtClock(tsMs: number): string {
  if (!tsMs) return ''
  return new Date(tsMs).toLocaleTimeString('zh-CN', { hour12: false })
}
