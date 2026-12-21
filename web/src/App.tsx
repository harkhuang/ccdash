import React, { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  BarChart3,
  FolderGit2,
  Inbox,
  LayoutDashboard,
  ListTree,
  MessageSquareText,
  RefreshCw,
  Stethoscope,
  X,
} from 'lucide-react'
import { fetchBootstrap, fmtTokens } from './api'
import type { BootstrapPayload, NavPage, Session } from './types'
import { DiagnosticsPage } from './components/DiagnosticsPage'
import { InboxPage } from './components/InboxPage'
import { MessagesPage } from './components/MessagesPage'
import { OverviewPage } from './components/OverviewPage'
import { ProjectsPage } from './components/ProjectsPage'
import { SessionsPage } from './components/SessionsPage'
import { CopyCommandBar, ProviderBadge, StatusBadge } from './components/StatusBadge'
import { UsagePage } from './components/UsagePage'

export default function App() {
  const [page, setPage] = useState<NavPage>('overview')
  const [data, setData] = useState<BootstrapPayload | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selectedProjectKey, setSelectedProjectKey] = useState<string | null>(null)
  const [selectedSessionKey, setSelectedSessionKey] = useState<string | null>(null)
  const [inspectSession, setInspectSession] = useState<Session | null>(null)
  const [sseConnected, setSseConnected] = useState(false)

  const loadBootstrap = useCallback(async () => {
    try {
      const payload = await fetchBootstrap()
      setData(payload)
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载失败')
    }
  }, [])

  useEffect(() => {
    loadBootstrap()
    const es = new EventSource('/api/stream')
    es.onopen = () => setSseConnected(true)
    es.onerror = () => setSseConnected(false)
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data)
        if (msg.type === 'snapshot') {
          setData((prev) =>
            prev
              ? {
                  ...prev,
                  overview: msg.overview,
                  projects: msg.projects,
                  sessions: msg.sessions,
                  home_session_keys: msg.home_session_keys ?? prev.home_session_keys,
                  folded_online_keys: msg.folded_online_keys ?? prev.folded_online_keys,
                  refreshed_at_ms: msg.ts,
                }
              : prev
          )
        }
      } catch {
        // ignore
      }
    }
    return () => es.close()
  }, [loadBootstrap])

  const openMessages = (s: Session) => {
    setSelectedSessionKey(s.stable_key)
    setPage('messages')
  }

  const openProject = (projectKey: string) => {
    setSelectedProjectKey(projectKey)
    setPage('projects')
  }

  const navItems: Array<{ id: NavPage; label: string; icon: React.ComponentType<{ className?: string }>; badge?: number }> = [
    { id: 'overview', label: 'Overview 总览', icon: LayoutDashboard },
    { id: 'projects', label: 'Projects 工程', icon: FolderGit2 },
    { id: 'sessions', label: 'Sessions 会话', icon: ListTree, badge: data?.overview.online_sessions },
    {
      id: 'inbox',
      label: 'Inbox 待处理',
      icon: Inbox,
      badge: (data?.overview.waiting_count || 0) + (data?.overview.unread_count || 0),
    },
    { id: 'messages', label: 'Messages 消息中心', icon: MessageSquareText, badge: data?.overview.unread_count },
    { id: 'usage', label: 'Usage 用量分析', icon: BarChart3 },
    { id: 'diagnostics', label: 'Diagnostics 诊断', icon: Stethoscope },
  ]

  return (
    <div className="flex h-screen overflow-hidden bg-[#090d16] text-slate-200">
      {/* 左侧固定导航栏 */}
      <aside className="flex w-56 shrink-0 flex-col border-r border-slate-800/90 bg-[#0b101b]">
        <div className="flex items-center gap-2 border-b border-slate-800/80 px-4 py-3.5">
          <div className="flex h-7 w-7 items-center justify-center rounded-md bg-emerald-500 font-mono text-xs font-extrabold text-slate-950">
            CC
          </div>
          <div>
            <div className="text-sm font-bold tracking-tight text-white">CCDash</div>
            <div className="text-[10px] text-slate-500">AI 多 Agent 总控工作台</div>
          </div>
        </div>

        <nav className="flex-1 space-y-1 p-2.5 text-xs">
          {navItems.map((item) => {
            const Icon = item.icon
            const active = page === item.id
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setPage(item.id)}
                className={`flex w-full items-center justify-between rounded-md px-3 py-2 font-medium transition ${
                  active
                    ? 'bg-slate-800/90 text-white shadow-sm'
                    : 'text-slate-400 hover:bg-slate-800/40 hover:text-slate-200'
                }`}
              >
                <span className="flex items-center gap-2.5">
                  <Icon className={`h-4 w-4 ${active ? 'text-emerald-400' : 'text-slate-500'}`} />
                  {item.label}
                </span>
                {item.badge !== undefined && item.badge > 0 && (
                  <span
                    className={`rounded-full px-1.5 py-0.5 font-mono text-[10px] ${
                      item.id === 'inbox' || item.id === 'messages'
                        ? 'bg-orange-500/20 text-orange-300'
                        : 'bg-slate-800 text-slate-300'
                    }`}
                  >
                    {item.badge}
                  </span>
                )}
              </button>
            )
          })}
        </nav>

        <div className="border-t border-slate-800/80 px-4 py-3 text-[11px] text-slate-500">
          <div className="flex items-center gap-1.5">
            <span className={`h-2 w-2 rounded-full ${sseConnected ? 'bg-emerald-400' : 'bg-amber-400'}`} />
            <span>{sseConnected ? 'SSE 实时同步已连接' : '重连中...'}</span>
          </div>
          <div className="mt-1 font-mono text-[10px]">{data?.host || 'remote'} · v{data?.version || '1.0.0'}</div>
        </div>
      </aside>

      {/* 右侧主内容区 */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-slate-800/90 bg-[#0d1320] px-5">
          <div className="flex items-center gap-3 text-xs">
            <Activity className="h-4 w-4 text-emerald-400" />
            <span className="font-semibold text-slate-100">
              {navItems.find((n) => n.id === page)?.label}
            </span>
            {data && (
              <span className="hidden font-mono text-[11px] text-slate-500 md:inline">
                今日 {fmtTokens(data.overview.today_tokens)} · 工作 {data.overview.working_count} · 等待 {data.overview.waiting_count} · 未读 {data.overview.unread_count}
              </span>
            )}
          </div>
          <button
            type="button"
            onClick={loadBootstrap}
            className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-xs text-slate-300 hover:border-cyan-500/50 hover:text-white"
          >
            <RefreshCw className="h-3.5 w-3.5" /> 立即同步
          </button>
        </header>

        <main className="flex-1 overflow-y-auto p-4">
          {error && (
            <div className="mb-3 rounded border border-red-500/40 bg-red-950/30 px-4 py-2 text-xs text-red-300">
              {error}
            </div>
          )}
          {!data ? (
            <div className="py-20 text-center text-xs text-slate-500">正在同步远端 Claude & Codex 会话数据...</div>
          ) : (
            <>
              {page === 'overview' && (
                <OverviewPage
                  data={data}
                  onOpenMessages={openMessages}
                  onSelectProject={openProject}
                  onInspectSession={setInspectSession}
                />
              )}
              {page === 'projects' && (
                <ProjectsPage
                  projects={data.projects}
                  sessions={data.sessions}
                  initialProjectKey={selectedProjectKey}
                  onOpenMessages={openMessages}
                  onInspectSession={setInspectSession}
                />
              )}
              {page === 'sessions' && (
                <SessionsPage
                  sessions={data.sessions}
                  onOpenMessages={openMessages}
                  onInspectSession={setInspectSession}
                />
              )}
              {page === 'inbox' && (
                <InboxPage
                  sessions={data.sessions}
                  onOpenMessages={openMessages}
                  onRefresh={loadBootstrap}
                />
              )}
              {page === 'messages' && (
                <MessagesPage
                  projects={data.projects}
                  sessions={data.sessions}
                  selectedSessionKey={selectedSessionKey}
                  onSelectSession={setSelectedSessionKey}
                  onReadUpdated={loadBootstrap}
                />
              )}
              {page === 'usage' && <UsagePage data={data} projects={data.projects} />}
              {page === 'diagnostics' && <DiagnosticsPage />}
            </>
          )}
        </main>
      </div>

      {/* 会话详情与诊断抽屉 */}
      {inspectSession && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/60" onClick={() => setInspectSession(null)}>
          <div
            className="flex h-full w-full max-w-lg flex-col border-l border-slate-800 bg-[#0d1421] p-5 text-xs shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-800 pb-3">
              <div className="flex items-center gap-2">
                <ProviderBadge provider={inspectSession.provider} />
                <span className="text-sm font-bold text-white">{inspectSession.project_name}</span>
                <StatusBadge status={inspectSession.status} />
              </div>
              <button type="button" onClick={() => setInspectSession(null)} className="text-slate-400 hover:text-white">
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="mt-4 flex-1 space-y-3 overflow-y-auto">
              <CopyCommandBar
                command={inspectSession.entry.powershell_command}
                label={inspectSession.can_jump ? '进入原始终端命令' : '只读会话说明'}
                note={inspectSession.entry.note}
              />
              <div className="space-y-2 rounded border border-slate-800 bg-[#0b101b] p-3">
                <div><span className="text-slate-500">完整 SID：</span><code className="font-mono text-slate-200">{inspectSession.session_id}</code></div>
                <div><span className="text-slate-500">工程路径：</span><span className="font-mono text-slate-300">{inspectSession.cwd}</span></div>
                <div><span className="text-slate-500">Git 分支：</span><span className="font-mono text-slate-300">{inspectSession.git_branch || '-'}</span></div>
                <div><span className="text-slate-500">状态原因：</span><span className="text-slate-200">{inspectSession.status_reason}</span></div>
                <div><span className="text-slate-500">跳转核验：</span><span className="text-slate-200">{inspectSession.jump_reason}</span></div>
                {inspectSession.runtime && (
                  <div>
                    <span className="text-slate-500">进程身份：</span>
                    <span className="font-mono text-slate-300">
                      PID={inspectSession.runtime.pid} · procStart={inspectSession.runtime.proc_start} · TTY={inspectSession.runtime.tty || '无'}
                    </span>
                  </div>
                )}
                {inspectSession.terminal.tmux_pane && (
                  <div>
                    <span className="text-slate-500">tmux 绑定：</span>
                    <span className="font-mono text-emerald-300">
                      -L {inspectSession.terminal.tmux_socket} / {inspectSession.terminal.tmux_session} / {inspectSession.terminal.tmux_pane} ({inspectSession.terminal.pane_tty})
                    </span>
                  </div>
                )}
              </div>

              <div className="space-y-1.5 rounded border border-slate-800 bg-[#0b101b] p-3">
                <div className="font-semibold text-cyan-300">Token 用量与统计口径</div>
                <div className="grid grid-cols-2 gap-1.5 font-mono">
                  <div>Total: {fmtTokens(inspectSession.usage.total_tokens)}</div>
                  <div>请求: {inspectSession.usage.requests}</div>
                  <div>Input: {fmtTokens(inspectSession.usage.input_tokens)}</div>
                  <div>Output: {fmtTokens(inspectSession.usage.output_tokens)}</div>
                  <div>Cache Read: {fmtTokens(inspectSession.usage.cache_read_tokens)}</div>
                  <div>Cache Write: {fmtTokens(inspectSession.usage.cache_write_tokens)}</div>
                </div>
                <div className="pt-1 text-[11px] text-slate-500">{inspectSession.usage.accounting_note}</div>
              </div>

              {inspectSession.anomalies.length > 0 && (
                <div className="rounded border border-amber-500/30 bg-amber-950/20 p-3 text-amber-200">
                  <div className="font-semibold">异常消耗 / 重复读取提示</div>
                  <ul className="mt-1 list-disc pl-4">
                    {inspectSession.anomalies.map((a, i) => (
                      <li key={i}>{a}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>

            <div className="mt-3 flex justify-end gap-2 border-t border-slate-800 pt-3">
              <button
                type="button"
                onClick={() => {
                  const target = inspectSession
                  setInspectSession(null)
                  openMessages(target)
                }}
                className="rounded bg-cyan-500 px-3 py-1.5 font-semibold text-slate-950 hover:bg-cyan-400"
              >
                打开实时消息页
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
