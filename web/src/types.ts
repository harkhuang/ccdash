export type Provider = 'claude' | 'codex' | 'shell'
export type RuntimeStatus = 'working' | 'waiting' | 'idle' | 'closed' | 'unknown'
export type NavPage =
  | 'overview'
  | 'terminals'
  | 'projects'
  | 'sessions'
  | 'inbox'
  | 'messages'
  | 'usage'
  | 'diagnostics'
  | 'orchestration'

export interface TerminalPeer {
  client_tty: string
  source: 'cli' | 'web'
  width: number
  height: number
  pid: number
  is_self?: boolean
  readonly?: boolean
}

export interface SharedTerminalItem {
  tmux_socket: string
  tmux_session: string
  tmux_window: string
  tmux_pane: string
  pane_tty: string
  pane_pid: number
  current_command: string
  cwd: string
  provider: Provider
  session_id: string
  stable_key: string
  project_name: string
  title: string
  status: RuntimeStatus | string
  status_reason: string
  attached_clients: number
  cli_clients: number
  web_clients: number
  peers: TerminalPeer[]
  local_attach_command: string
  ssh_attach_command: string
}

export interface AuthStatus {
  auth_required: boolean
  authenticated: boolean
  host?: string
}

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
  attached_clients?: number
  cli_clients?: number
  web_clients?: number
  peers?: TerminalPeer[]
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
  can_takeover?: boolean
  tmux_session?: string | null
  powershell_command: string
  remote_command: string
  pane: string | null
  note: string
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
  can_takeover: boolean
  takeover_reason: string
  takeover_requires_strong_confirm: boolean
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
  shell_sessions?: number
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
  shell_sessions?: number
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
  overview: OverviewStats
  hourly: TrendBucket[]
  daily_7d: TrendBucket[]
  by_model: ModelUsageRow[]
  accounting_notes: { claude: string; codex: string }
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
    binary?: string
    version?: string
    min_required?: string
    version_ok?: boolean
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
  hooks?: {
    installed: boolean
    files: Array<{ shell: string; rc_file: string; exists: boolean; installed: boolean; conflicts: Array<{ path: string; line_no: number; line: string }> }>
  }
  issues: Array<{ severity: string; scope: string; message: string }>
}

export type OrchTaskStatus =
  | 'pending'
  | 'ready'
  | 'awaiting_approval'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'cancelled'

export interface OrchestrationTask {
  graph_id: string
  task_key: string
  title: string
  prompt: string
  provider: Provider
  cwd: string
  depends_on: string[]
  status: OrchTaskStatus
  priority: number
  max_retries: number
  retry_count: number
  approval_required: boolean
  approved: boolean
  timeout_s: number
  order_index: number
  tmux_session: string | null
  tmux_pane: string | null
  tmux_socket: string | null
  assigned_session_id: string | null
  assigned_provider: string | null
  dispatch_started_at_ms: number | null
  prompt_injected: boolean
  result_summary: string
  last_error: string
  created_at_ms: number
  started_at_ms: number | null
  completed_at_ms: number | null
}

export interface OrchestrationEvent {
  id: number
  graph_id: string
  task_key: string
  timestamp_ms: number
  kind: string
  message: string
  data: Record<string, unknown>
}

export interface OrchestrationGraph {
  id: string
  name: string
  goal: string
  status: string
  cwd: string
  provider: Provider
  max_concurrency: number
  default_timeout_s: number
  config: Record<string, unknown>
  created_at_ms: number
  updated_at_ms: number
  tasks?: OrchestrationTask[]
  events?: OrchestrationEvent[]
  counts?: Record<string, number>
  task_total?: number
}

export interface BotProposedAction {
  action: string
  graph_id: string
  task_key: string
  args: Record<string, unknown>
  summary: string
  risk: 'normal' | 'high'
  valid: boolean
  error?: string
}

export interface BotActionResult {
  ok: boolean
  action: string
  summary: string
  error?: string
  result?: Record<string, unknown>
}

export interface BotMessage {
  id: number
  session_id: string
  user_text: string
  bot_reply: string
  proposed_actions: BotProposedAction[]
  status: 'answered' | 'pending_confirm' | 'executed' | 'cancelled' | string
  graph_id: string | null
  provider: string | null
  created_at_ms: number
  decided_at_ms: number | null
  results: BotActionResult[]
  error_text: string
  brain_source?: string
}
