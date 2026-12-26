import type {
  BootstrapPayload,
  FolderItem,
  MessageDispatch,
  MessageItem,
  SendCapability,
  Session,
} from './types'

let cachedWriteToken = ''

function readWriteTokenFromDocument(): string {
  if (typeof document === 'undefined') return ''
  const meta = document.querySelector('meta[name="ccdash-write-token"]')
  const content = meta?.getAttribute('content')
  return content || ''
}

const initialMetaToken = readWriteTokenFromDocument()
if (initialMetaToken) cachedWriteToken = initialMetaToken

export function setWriteToken(token: string | undefined | null): void {
  if (token) cachedWriteToken = token
}

export function getWriteToken(): string {
  return cachedWriteToken
}

export class AuthRequiredError extends Error {
  constructor(message = '需要输入访问密码登录') {
    super(message)
    this.name = 'AuthRequiredError'
  }
}

export interface AuthStatus {
  password_required: boolean
  authenticated: boolean
  write_token?: string | null
}

export async function fetchAuthStatus(): Promise<AuthStatus> {
  const res = await fetch('/api/auth/status')
  if (!res.ok) throw new Error(`检查登录状态失败 (${res.status})`)
  const data: AuthStatus = await res.json()
  if (data.write_token) setWriteToken(data.write_token)
  return data
}

export async function loginWithPassword(password: string): Promise<AuthStatus> {
  const res = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
  })
  let body: Record<string, unknown> = {}
  try {
    body = await res.json()
  } catch {
    body = {}
  }
  if (!res.ok) {
    const detail = typeof body.detail === 'string' ? body.detail : `登录失败 (${res.status})`
    throw new Error(detail)
  }
  const data = body as unknown as AuthStatus
  if (data.write_token) setWriteToken(data.write_token)
  return data
}

export async function logoutAuth(): Promise<void> {
  await fetch('/api/auth/logout', { method: 'POST' })
  cachedWriteToken = ''
}

export async function fetchBootstrap(): Promise<BootstrapPayload> {
  const res = await fetch('/api/bootstrap')
  if (res.status === 401) throw new AuthRequiredError('需要输入访问密码登录')
  if (!res.ok) throw new Error(`加载总览失败 (${res.status})`)
  const data: BootstrapPayload = await res.json()
  if (data.write_token) setWriteToken(data.write_token)
  const metaToken = readWriteTokenFromDocument()
  if (metaToken) setWriteToken(metaToken)
  return data
}

export async function fetchMessages(
  provider: string,
  sessionId: string,
  limit = 200,
  beforeOrdinal?: number
): Promise<{
  provider: string
  session_id: string
  session: Session | null
  messages: MessageItem[]
  meta: { has_more?: boolean; status?: string; status_reason?: string; backend?: string }
  dispatches?: MessageDispatch[]
  send_capability?: SendCapability | null
}> {
  const q = new URLSearchParams({ limit: String(limit) })
  if (beforeOrdinal !== undefined) {
    q.set('before_ordinal', String(beforeOrdinal))
  }
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/messages?${q.toString()}`
  )
  if (!res.ok) throw new Error(`加载消息失败 (${res.status})`)
  return res.json()
}

export async function sendSessionMessage(
  provider: string,
  sessionId: string,
  payload: { text: string; client_request_id: string; write_token?: string }
): Promise<{
  ok: boolean
  idempotent?: boolean
  code?: string
  detail?: string
  dispatch?: MessageDispatch
  send_capability?: SendCapability
  httpStatus: number
}> {
  const token = payload.write_token || cachedWriteToken
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/send`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CCDash-Token': token,
      },
      body: JSON.stringify({
        text: payload.text,
        client_request_id: payload.client_request_id,
      }),
    }
  )
  let body: Record<string, unknown> = {}
  try {
    body = await res.json()
  } catch {
    body = { ok: false, detail: `HTTP ${res.status}` }
  }
  return {
    ok: Boolean(body.ok && res.ok),
    idempotent: Boolean(body.idempotent),
    code: typeof body.code === 'string' ? body.code : undefined,
    detail: typeof body.detail === 'string' ? body.detail : undefined,
    dispatch: body.dispatch as MessageDispatch | undefined,
    send_capability: body.send_capability as SendCapability | undefined,
    httpStatus: res.status,
  }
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
      headers: {
        'Content-Type': 'application/json',
        ...(cachedWriteToken ? { 'X-CCDash-Token': cachedWriteToken } : {}),
      },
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

export async function fetchAnalytics(params: { project_key?: string; provider?: string; folder_id?: string }) {
  const q = new URLSearchParams()
  if (params.project_key) q.set('project_key', params.project_key)
  if (params.provider) q.set('provider', params.provider)
  if (params.folder_id) q.set('folder_id', params.folder_id)
  const res = await fetch(`/api/analytics?${q.toString()}`)
  if (!res.ok) throw new Error(`加载统计失败 (${res.status})`)
  return res.json()
}

export async function createFolderApi(name: string, sessionId?: string): Promise<{ folder: FolderItem; folders: FolderItem[] }> {
  const res = await fetch('/api/folders', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CCDash-Token': cachedWriteToken,
    },
    body: JSON.stringify({ name, session_id: sessionId ?? null }),
  })
  if (!res.ok) throw new Error(`创建文件夹失败 (${res.status})`)
  return res.json()
}

export async function updateFolderApi(
  folderId: string,
  payload: { name?: string; collapsed?: boolean; sort_order?: number }
): Promise<{ folder: FolderItem; folders: FolderItem[] }> {
  const res = await fetch(`/api/folders/${encodeURIComponent(folderId)}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      'X-CCDash-Token': cachedWriteToken,
    },
    body: JSON.stringify(payload),
  })
  if (!res.ok) throw new Error(`更新文件夹失败 (${res.status})`)
  return res.json()
}

export async function deleteFolderApi(folderId: string): Promise<{ folders: FolderItem[] }> {
  const res = await fetch(`/api/folders/${encodeURIComponent(folderId)}`, {
    method: 'DELETE',
    headers: {
      'X-CCDash-Token': cachedWriteToken,
    },
  })
  if (!res.ok) throw new Error(`删除文件夹失败 (${res.status})`)
  return res.json()
}

export async function updateSessionMetaApi(
  provider: string,
  sessionId: string,
  payload: { custom_title?: string; folder_id?: string | null }
): Promise<{ preference: { custom_title: string; folder_id: string | null } }> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/meta`,
    {
      method: 'PATCH',
      headers: {
        'Content-Type': 'application/json',
        'X-CCDash-Token': cachedWriteToken,
      },
      body: JSON.stringify(payload),
    }
  )
  if (!res.ok) throw new Error(`更新对话信息失败 (${res.status})`)
  return res.json()
}

export async function trashSessionApi(provider: string, sessionId: string): Promise<void> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/trash`,
    {
      method: 'POST',
      headers: { 'X-CCDash-Token': cachedWriteToken },
    }
  )
  if (!res.ok) throw new Error(`移入回收站失败 (${res.status})`)
}

export async function restoreSessionApi(provider: string, sessionId: string): Promise<void> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/restore`,
    {
      method: 'POST',
      headers: { 'X-CCDash-Token': cachedWriteToken },
    }
  )
  if (!res.ok) throw new Error(`恢复对话失败 (${res.status})`)
}

export async function deleteSessionPermanentlyApi(provider: string, sessionId: string): Promise<void> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}`,
    {
      method: 'DELETE',
      headers: { 'X-CCDash-Token': cachedWriteToken },
    }
  )
  if (!res.ok) throw new Error(`彻底删除失败 (${res.status})`)
}

export async function emptyTrashApi(): Promise<void> {
  const res = await fetch('/api/trash/empty', {
    method: 'POST',
    headers: { 'X-CCDash-Token': cachedWriteToken },
  })
  if (!res.ok) throw new Error(`清空回收站失败 (${res.status})`)
}

export async function takeoverSessionApi(
  provider: string,
  sessionId: string
): Promise<{ ok: boolean; tmux_session?: string }> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/takeover`,
    {
      method: 'POST',
      headers: { 'X-CCDash-Token': cachedWriteToken },
    }
  )
  let body: Record<string, unknown> = {}
  try {
    body = await res.json()
  } catch {
    body = {}
  }
  if (!res.ok) {
    const detail = typeof body.detail === 'string' ? body.detail : `接管会话失败 (${res.status})`
    throw new Error(detail)
  }
  return body as { ok: boolean; tmux_session?: string }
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
