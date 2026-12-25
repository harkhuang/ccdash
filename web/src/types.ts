export type Provider = 'claude' | 'codex' | 'agy'
export type RuntimeStatus = 'working' | 'waiting' | 'idle' | 'closed' | 'unknown'
export type NavPage =
  | 'overview'
  | 'projects'
  | 'sessions'
  | 'inbox'
  | 'messages'
  | 'usage'
  | 'diagnostics'

export interface TokenUsage {
  input_tokens: number | null
  output_tokens: number | null
  cache_read_tokens: number | null
  cache_write_tokens: number | null
  reasoning_tokens: number | null
  total_tokens: number | null
  context_tokens: number | null
  context_window: number | null
  context_peak_tokens: number | null
  requests: number
  model: string | null
  accounting_note: string
}

export interface TerminalBinding {
  can_jump: boolean
  reason: string
  tmux_socket: string | null
  tmux_session: string | null
  tmux_window: string | null
  tmux_pane: string | null
  pane_tty: string | null
  pane_pid: number | null
  managed: boolean
  source_kind: string
}

export interface RuntimeInstance {
  provider: Provider
  pid: number
  ppid: number
  proc_start: string
  tty: string | null
  cwd: string | null
  cmdline: string
  session_id: string | null
  association_state: string
  association_reason: string
  status: RuntimeStatus
  status_reason: string
}

export interface EntryCommand {
  can_jump: boolean
  powershell_command: string
  remote_command: string
  pane: string | null
  note: string
}

export interface SendChecks {
  session_located: boolean
  input_ready: boolean
  has_uncommitted_draft: boolean
  has_interactive_prompt: boolean
}

export interface SendCapability {
  can_send: boolean
  code: string
  reason: string
  checks: SendChecks
  transport: 'tmux_bracketed_paste' | 'none'
  official_api_note?: string
}

export type DispatchStatus =
  | 'submitting'
  | 'delivered'
  | 'confirmed_received'
  | 'working'
  | 'completed'
  | 'timeout_unknown'
  | 'failed'

export interface MessageDispatch {
  dispatch_id: string
  client_request_id: string
  provider: string
  session_id: string
  text_preview: string
  text_hash: string
  status: DispatchStatus
  status_detail: string
  target_socket: string | null
  target_pane: string | null
  target_pid: number | null
  confirmed_user_msg_id: string | null
  confirmed_user_ordinal: number
  completed_asst_msg_id: string | null
  created_at_ms: number
  delivered_at_ms: number
  confirmed_at_ms: number
  updated_at_ms: number
}

export interface ReadState {
  provider: string
  session_id: string
  read_message_id: string | null
  read_timestamp_ms: number
  read_ordinal: number
  updated_at_ms: number
  updated_by: string
}

export interface Session {
  stable_key: string
  provider: Provider
  session_id: string
  project_key: string
  project_name: string
  cwd: string
  git_branch: string | null
  title: string
  latest_summary: string
  model: string | null
  source_path: string | null
  history_backend: string
  can_discover: boolean
  can_read: boolean
  read_reason: string
  can_jump: boolean
  jump_reason: string
  status: RuntimeStatus
  status_label: string
  status_reason: string
  is_online: boolean
  is_unlinked: boolean
  is_unread: boolean
  unread_count: number
  latest_completed_msg_id: string | null
  latest_completed_msg_ts_ms: number
  latest_completed_msg_ordinal: number
  message_count: number
  read_state: ReadState | null
  created_at_ms: number
  last_activity_ms: number
  has_today_activity: boolean
  started_today: boolean
  usage: TokenUsage
  today_usage: TokenUsage
  recent_5m_tokens: number
  runtime: RuntimeInstance | null
  terminal: TerminalBinding
  tool_stats: Record<string, number>
  file_reads: Record<string, number>
  anomalies: string[]
  needs_attention_reason: string
  what_happened_while_away: string
  entry: EntryCommand
  send_capability?: SendCapability
}

export interface Project {
  project_key: string
  name: string
  cwd: string
  git_branch: string | null
  total_sessions: number
  online_sessions: number
  claude_sessions: number
  codex_sessions: number
  agy_sessions: number
  working_count: number
  waiting_count: number
  unread_count: number
  today_tokens: number
  total_tokens: number
  recent_5m_tokens: number
  token_share_pct: number
  last_activity_ms: number
  session_keys: string[]
}

export interface OverviewStats {
  today_tokens: number
  today_input_tokens: number
  today_output_tokens: number
  today_cache_read_tokens: number
  today_cache_write_tokens: number
  today_requests: number
  today_billed_sessions: number
  recent_5m_tokens: number
  claude_sessions: number
  codex_sessions: number
  agy_sessions: number
  online_sessions: number
  working_count: number
  waiting_count: number
  unread_count: number
  cache_hit_pct: number | null
  avg_context_pct: number | null
  max_context_pct: number | null
  max_context_tokens: number | null
}

export interface TrendBucket {
  hour?: string
  date?: string
  label?: string
  claude_tokens: number
  codex_tokens: number
  agy_tokens: number
  total_tokens: number
  requests: number
}

export interface ModelUsageRow {
  provider: string
  model: string
  requests: number
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  total_tokens: number
}

export interface ToolCallSummary {
  name: string
  summary: string
  file_path: string | null
  timestamp_ms: number | null
}

export interface MessageItem {
  message_id: string
  provider: string
  session_id: string
  role: 'user' | 'assistant' | 'system_notice'
  text: string
  timestamp_ms: number
  ordinal: number
  is_complete: boolean
  is_real_user_input: boolean
  model: string | null
  tool_calls: ToolCallSummary[]
  phase: string | null
}

export interface BootstrapPayload {
  version: string
  host?: string
  write_token?: string
  overview: OverviewStats
  hourly: TrendBucket[]
  daily_7d: TrendBucket[]
  by_model: ModelUsageRow[]
  accounting_notes: { claude: string; codex: string; agy?: string }
  projects: Project[]
  sessions: Session[]
  home_session_keys: string[]
  folded_online_keys: string[]
  refreshed_at_ms: number
}

export interface DoctorReport {
  checked_at: string
  config: Record<string, string>
  storage: Record<string, boolean>
  tmux: {
    socket: string
    server_running: boolean
    desk_exists: boolean
    desk_error: string | null
    pane_count: number
    client_count: number
    clients: Array<{ client_tty: string; client_session: string; pane_id: string; width: number; height: number }>
  }
  discovery: Record<string, number>
  online_details: Array<{
    stable_key: string
    provider: string
    pid: number | null
    tty: string | null
    status: string
    is_unlinked: boolean
    can_read: boolean
    can_jump: boolean
    jump_reason: string
    association_reason: string
  }>
  issues: Array<{ severity: string; scope: string; message: string }>
}
