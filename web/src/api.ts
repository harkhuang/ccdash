import type {
  AuthStatus,
  BotMessage,
  BootstrapPayload,
  DoctorReport,
  MessageItem,
  OrchestrationGraph,
  Provider,
  Session,
  SharedTerminalItem,
} from './types'

export class UnauthorizedError extends Error {
  constructor(message = '需要访问口令鉴权') {
    super(message)
    this.name = 'UnauthorizedError'
  }
}

export async function fetchAuthStatus(): Promise<AuthStatus> {
  const res = await fetch('/api/auth/status')
  if (!res.ok) throw new Error(`检查鉴权状态失败 (${res.status})`)
  return res.json()
}

export async function loginAuth(token: string): Promise<void> {
  const res = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `口令验证失败 (${res.status})`)
}

export async function logoutAuth(): Promise<void> {
  await fetch('/api/auth/logout', { method: 'POST' })
}

export async function fetchBootstrap(): Promise<BootstrapPayload> {
  const res = await fetch('/api/bootstrap')
  if (res.status === 401) throw new UnauthorizedError()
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

export interface TakeoverResult {
  ok: boolean
  provider: string
  session_id: string
  reason: string
  killed_pid: number | null
  tmux_session: string | null
  tmux_pane: string | null
  requires_force: boolean
}

export async function takeoverSession(
  provider: string,
  sessionId: string,
  force = false
): Promise<TakeoverResult> {
  const res = await fetch(
    `/api/sessions/${encodeURIComponent(provider)}/${encodeURIComponent(sessionId)}/takeover`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force }),
    }
  )
  if (!res.ok) throw new Error(`接管请求失败 (${res.status})`)
  return res.json()
}

export async function fetchOrchGraphs(): Promise<OrchestrationGraph[]> {
  const res = await fetch('/api/orchestration/graphs')
  if (!res.ok) throw new Error(`加载任务图失败 (${res.status})`)
  const data = await res.json()
  return data.graphs || []
}

export async function fetchOrchGraph(graphId: string): Promise<OrchestrationGraph> {
  const res = await fetch(`/api/orchestration/graphs/${encodeURIComponent(graphId)}`)
  if (!res.ok) throw new Error(`加载任务图详情失败 (${res.status})`)
  return res.json()
}

export async function createOrchGraph(spec: unknown, activate = true): Promise<OrchestrationGraph> {
  const res = await fetch('/api/orchestration/graphs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ spec, activate }),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `创建任务图失败 (${res.status})`)
  return data.graph
}

export async function planOrchGoal(payload: {
  goal: string
  provider?: string
  cwd?: string
  name?: string
  activate?: boolean
}): Promise<OrchestrationGraph> {
  const res = await fetch('/api/orchestration/plan', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `规划失败 (${res.status})`)
  return data.graph
}

export async function orchGraphAction(graphId: string, action: 'activate' | 'pause' | 'resume' | 'cancel'): Promise<OrchestrationGraph> {
  const res = await fetch(`/api/orchestration/graphs/${encodeURIComponent(graphId)}/${action}`, { method: 'POST' })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `操作失败 (${res.status})`)
  return data.graph
}

export async function orchTaskAction(
  graphId: string,
  taskKey: string,
  action: 'approve' | 'reject' | 'retry' | 'complete' | 'fail',
  payload: { result?: string; reason?: string } = {}
): Promise<void> {
  const res = await fetch(
    `/api/orchestration/graphs/${encodeURIComponent(graphId)}/tasks/${encodeURIComponent(taskKey)}/${action}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ result: payload.result || '', reason: payload.reason || '' }),
    }
  )
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `任务操作失败 (${res.status})`)
}

export async function fetchBotMessages(limit = 30): Promise<BotMessage[]> {
  const res = await fetch(`/api/bot/messages?limit=${limit}`)
  if (!res.ok) throw new Error(`加载总控对话失败 (${res.status})`)
  const data = await res.json()
  return data.messages || []
}

export async function askBot(payload: {
  text: string
  graph_id?: string
  provider?: string
  session_id?: string
}): Promise<BotMessage> {
  const res = await fetch('/api/bot/messages', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      text: payload.text,
      graph_id: payload.graph_id || null,
      provider: payload.provider || null,
      session_id: payload.session_id || 'default',
    }),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `总控 Bot 请求失败 (${res.status})`)
  return data.message
}

export async function confirmBotMessage(id: number): Promise<BotMessage> {
  const res = await fetch(`/api/bot/messages/${id}/confirm`, { method: 'POST' })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `确认执行失败 (${res.status})`)
  return data.message
}

export async function cancelBotMessage(id: number): Promise<BotMessage> {
  const res = await fetch(`/api/bot/messages/${id}/cancel`, { method: 'POST' })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `取消失败 (${res.status})`)
  return data.message
}

export interface TerminalsListResponse {
  count: number
  tmux_socket: string
  default_cwd: string
  home_dir: string
  terminals: SharedTerminalItem[]
}

export async function fetchTerminals(): Promise<TerminalsListResponse> {
  const res = await fetch('/api/terminals')
  if (res.status === 401) throw new UnauthorizedError()
  if (!res.ok) throw new Error(`加载共享终端列表失败 (${res.status})`)
  return res.json()
}

export async function createSharedTerminal(payload: {
  provider: Provider
  cwd?: string
  args?: string[]
  name?: string
}): Promise<{
  ok: boolean
  tmux_socket: string
  tmux_session: string
  tmux_pane: string
  provider: Provider
  cwd: string
  local_attach_command: string
  ssh_attach_command: string
  terminal: SharedTerminalItem | null
}> {
  const res = await fetch('/api/terminals', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      provider: payload.provider,
      cwd: payload.cwd || null,
      args: payload.args || [],
      name: payload.name || null,
    }),
  })
  const data = await res.json().catch(() => ({}))
  if (res.status === 401) throw new UnauthorizedError()
  if (!res.ok) throw new Error(data.detail || `创建共享终端失败 (${res.status})`)
  return data
}

export async function closeSharedTerminal(tmuxSession: string): Promise<void> {
  const res = await fetch(`/api/terminals/${encodeURIComponent(tmuxSession)}`, {
    method: 'DELETE',
  })
  const data = await res.json().catch(() => ({}))
  if (res.status === 401) throw new UnauthorizedError()
  if (!res.ok) throw new Error(data.detail || `关闭共享终端失败 (${res.status})`)
}

export function buildTerminalWsUrl(
  tmuxSession: string,
  opts: { cols: number; rows: number; readonly?: boolean; spectatorSize?: boolean; markRead?: boolean } = {
    cols: 120,
    rows: 36,
  }
): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const params = new URLSearchParams({
    cols: String(opts.cols),
    rows: String(opts.rows),
    readonly: opts.readonly ? 'true' : 'false',
    spectator_size: opts.spectatorSize ? 'true' : 'false',
    mark_read: opts.markRead ? 'true' : 'false',
  })
  return `${proto}//${window.location.host}/api/terminals/${encodeURIComponent(tmuxSession)}/ws?${params.toString()}`
}
