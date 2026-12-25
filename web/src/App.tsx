import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  Activity,
  BarChart3,
  ChevronDown,
  FolderGit2,
  Inbox,
  LayoutDashboard,
  ListTree,
  MessageSquareText,
  RefreshCw,
  Stethoscope,
  Terminal,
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
  const [sseDisconnectedOnce, setSseDisconnectedOnce] = useState(false)
  const [mobileNavOpen, setMobileNavOpen] = useState(false)

  const messagesLeaveAckRef = useRef<(() => Promise<void>) | null>(null)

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
    let hadDisconnect = false
    const es = new EventSource('/api/stream')
    es.onopen = () => {
      setSseConnected(true)
      if (hadDisconnect) {
        hadDisconnect = false
        setSseDisconnectedOnce(false)
        loadBootstrap()
      }
    }
    es.onerror = () => {
      setSseConnected(false)
      hadDisconnect = true
      setSseDisconnectedOnce(true)
    }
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

  const navigateTo = useCallback(
    async (nextPage: NavPage) => {
      setMobileNavOpen(false)
      if (page === 'messages' && nextPage !== 'messages' && messagesLeaveAckRef.current) {
        await messagesLeaveAckRef.current()
      }
      setPage(nextPage)
    },
    [page]
  )

  const openMessages = (s: Session) => {
    setSelectedSessionKey(s.stable_key)
    setPage('messages')
  }

  const openProject = (projectKey: string) => {
    setSelectedProjectKey(projectKey)
    setPage('projects')
  }

  const navItems: Array<{
    id: NavPage
    label: string
    shortLabel: string
    icon: React.ComponentType<{ className?: string }>
    badge?: number
  }> = [
    { id: 'overview', label: 'Overview 总览', shortLabel: '总览', icon: LayoutDashboard },
    { id: 'projects', label: 'Projects 工程', shortLabel: '工程', icon: FolderGit2 },
    { id: 'sessions', label: 'Sessions 会话', shortLabel: '会话', icon: ListTree, badge: data?.overview.online_sessions },
    {
      id: 'inbox',
      label: 'Inbox 待处理',
      shortLabel: '待处理',
      icon: Inbox,
      badge: (data?.overview.waiting_count || 0) + (data?.overview.unread_count || 0),
    },
    {
      id: 'messages',
      label: 'Messages 消息中心',
      shortLabel: '消息中心',
      icon: MessageSquareText,
      badge: data?.overview.unread_count,
    },
    { id: 'usage', label: 'Usage 用量分析', shortLabel: '用量', icon: BarChart3 },
    { id: 'diagnostics', label: 'Diagnostics 诊断', shortLabel: '诊断', icon: Stethoscope },
  ]

  const isMessagesMode = page === 'messages'

  return (
    <div
      className={
        isMessagesMode
          ? 'ccr-shell flex h-[100dvh] w-full flex-col overflow-hidden bg-[#0c1014] text-[#e1e8ed]'
          : 'flex h-screen overflow-hidden bg-[#090d16] text-slate-200'
      }
    >
      {/* 非 Messages 页面保留原有左侧固定导航栏 */}
      {!isMessagesMode && (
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
                  onClick={() => navigateTo(item.id)}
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
      )}

      {/* Messages 专属顶栏（全局导航收为顶栏菜单，把全部视口留给两栏阅读工作台） */}
      {isMessagesMode && (
        <header className="relative flex h-[50px] shrink-0 items-center gap-3 border-b border-[#283139] bg-[#11161b] px-4">
          <button
            type="button"
            onClick={() => navigateTo('overview')}
            className="ccr-mono inline-flex items-center gap-2 text-[17px] font-bold tracking-tight text-[#e1e8ed] hover:text-white"
            title="返回 CCDash 总览"
          >
            <Terminal className="h-5 w-5 text-[#58e1c3]" />
            <span>ccdash</span>
          </button>

          <span className="hidden h-4 w-px bg-[#34404b] md:inline-block" />

          {/* 桌面宽屏横向导航菜单 */}
          <nav className="hidden items-center gap-1 md:flex" aria-label="全局导航">
            {navItems.map((item) => {
              const active = page === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => navigateTo(item.id)}
                  className={`inline-flex items-center gap-1.5 rounded-[5px] px-2.5 py-1 text-[13px] transition ${
                    active
                      ? 'bg-[#162d2e] font-semibold text-[#58e1c3]'
                      : 'text-[#9baab7] hover:bg-[#202c34] hover:text-white'
                  }`}
                >
                  <span>{item.shortLabel}</span>
                  {item.badge !== undefined && item.badge > 0 && (item.id === 'messages' || item.id === 'inbox') && (
                    <span className="ccr-mono rounded bg-[#3a2b1a] px-1 text-[11px] text-[#ffba64]">
                      {item.badge}
                    </span>
                  )}
                </button>
              )
            })}
          </nav>

          {/* 窄屏下拉菜单 */}
          <div className="relative md:hidden">
            <button
              type="button"
              onClick={() => setMobileNavOpen((v) => !v)}
              className="ccr-txtbtn"
              aria-expanded={mobileNavOpen}
            >
              <span>消息中心</span>
              <ChevronDown className="h-3.5 w-3.5" />
            </button>
            {mobileNavOpen && (
              <div className="absolute left-0 top-full z-50 mt-1 w-44 rounded-md border border-[#34424d] bg-[#131b22] p-1 shadow-2xl">
                {navItems.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => navigateTo(item.id)}
                    className={`flex w-full items-center justify-between rounded px-2.5 py-1.5 text-left text-[13px] ${
                      page === item.id
                        ? 'bg-[#162d2e] font-semibold text-[#58e1c3]'
                        : 'text-[#c4d2dd] hover:bg-[#202c34]'
                    }`}
                  >
                    <span>{item.shortLabel}</span>
                    {item.badge !== undefined && item.badge > 0 && (
                      <span className="ccr-mono text-[11px] text-[#ffba64]">{item.badge}</span>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="ml-auto flex items-center gap-2.5">
            <span
              className="hidden items-center gap-1.5 text-[12px] text-[#8495a5] lg:inline-flex"
              title={sseConnected ? 'SSE 实时同步已连接' : 'SSE 连接断开，正在重连'}
            >
              <span
                className={`h-2 w-2 rounded-full ${sseConnected ? 'bg-[#83dc94]' : 'bg-[#ffba64]'}`}
              />
              <span>{sseConnected ? '实时同步' : '重连中'}</span>
            </span>
            <button
              type="button"
              onClick={loadBootstrap}
              className="ccr-txtbtn"
              title="立即同步全部会话"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">同步</span>
            </button>
          </div>
        </header>
      )}

      {/* 右侧主内容区 */}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {!isMessagesMode && (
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
        )}

        <main
          className={
            isMessagesMode
              ? 'flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden'
              : 'flex-1 overflow-y-auto p-4'
          }
        >
          {sseDisconnectedOnce && !sseConnected && (
            <div
              className={
                isMessagesMode
                  ? 'flex shrink-0 items-center justify-between border-b border-[#57442b] bg-[#292117] px-4 py-1.5 text-[12.5px] text-[#ffba64]'
                  : 'mb-3 flex items-center justify-between rounded border border-amber-500/40 bg-amber-950/30 px-4 py-2 text-xs text-amber-200'
              }
            >
              <span>实时流连接已断开，正在自动重连远端后端（当前展示为断线前缓存数据）...</span>
              <button
                type="button"
                onClick={loadBootstrap}
                className="rounded border border-amber-400/50 px-2 py-0.5 text-[11px] hover:bg-amber-500/20"
              >
                手动重试
              </button>
            </div>
          )}
          {error && (
            <div
              className={
                isMessagesMode
                  ? 'shrink-0 border-b border-red-500/40 bg-red-950/30 px-4 py-1.5 text-xs text-red-300'
                  : 'mb-3 rounded border border-red-500/40 bg-red-950/30 px-4 py-2 text-xs text-red-300'
              }
            >
              {error}
            </div>
          )}
          {!data ? (
            <div className="py-20 text-center text-xs text-slate-500">正在同步远端 Claude / Codex / Agy 会话数据...</div>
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
                  onInspectSession={setInspectSession}
                  onRegisterLeaveAck={(fn) => {
                    messagesLeaveAckRef.current = fn
                  }}
                />
              )}
              {page === 'usage' && <UsagePage data={data} projects={data.projects} />}
              {page === 'diagnostics' && <DiagnosticsPage />}
            </>
          )}
        </main>
      </div>

      {/* 会话详情与诊断抽屉（打开不标已读） */}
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
