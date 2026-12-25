import React, { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  BarChart3,
  FolderGit2,
  GitBranch,
  Inbox,
  KeyRound,
  LayoutDashboard,
  ListTree,
  MessageSquareText,
  RefreshCw,
  SquareTerminal,
  Stethoscope,
  Terminal,
  X,
} from 'lucide-react'
import {
  UnauthorizedError,
  fetchAuthStatus,
  fetchBootstrap,
  fmtTokens,
  loginAuth,
  takeoverSession,
} from './api'
import type { BootstrapPayload, NavPage, Provider, Session } from './types'
import { DiagnosticsPage } from './components/DiagnosticsPage'
import { InboxPage } from './components/InboxPage'
import { MessagesPage } from './components/MessagesPage'
import { OrchestrationPage } from './components/OrchestrationPage'
import { OverviewPage } from './components/OverviewPage'
import { ProjectsPage } from './components/ProjectsPage'
import { SessionsPage } from './components/SessionsPage'
import { CopyCommandBar, ProviderBadge, StatusBadge } from './components/StatusBadge'
import { OpenTerminalTab, TerminalWorkspace } from './components/TerminalWorkspace'
import { UsagePage } from './components/UsagePage'

export default function App() {
  const [page, setPage] = useState<NavPage>('overview')
  const [data, setData] = useState<BootstrapPayload | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selectedProjectKey, setSelectedProjectKey] = useState<string | null>(null)
  const [selectedSessionKey, setSelectedSessionKey] = useState<string | null>(null)
  const [inspectSession, setInspectSession] = useState<Session | null>(null)
  const [sseConnected, setSseConnected] = useState(false)
  const [takeoverMsg, setTakeoverMsg] = useState<string | null>(null)
  const [takeoverBusy, setTakeoverBusy] = useState(false)

  // 访问鉴权状态（当后端设置了 CCDASH_WEB_TOKEN 时激活）
  const [authRequired, setAuthRequired] = useState(false)
  const [authenticated, setAuthenticated] = useState(true)
  const [tokenInput, setTokenInput] = useState('')
  const [authBusy, setAuthBusy] = useState(false)
  const [authError, setAuthError] = useState<string | null>(null)

  // 全局持久共享终端多标签与底部常驻抽屉状态（跨页面切换保持 WebSocket 不断流）
  const [openTerminalTabs, setOpenTerminalTabs] = useState<OpenTerminalTab[]>([])
  const [activeTerminalSession, setActiveTerminalSession] = useState<string | null>(null)
  const [splitTerminalSession, setSplitTerminalSession] = useState<string | null>(null)
  const [drawerVisible, setDrawerVisible] = useState<boolean>(false)
  const [drawerExpanded, setDrawerExpanded] = useState<boolean>(true)

  const loadBootstrap = useCallback(async () => {
    try {
      const payload = await fetchBootstrap()
      setData(payload)
      setError(null)
      setAuthenticated(true)
    } catch (e) {
      if (e instanceof UnauthorizedError) {
        setAuthRequired(true)
        setAuthenticated(false)
        return
      }
      setError(e instanceof Error ? e.message : '加载失败')
    }
  }, [])

  useEffect(() => {
    fetchAuthStatus()
      .then((st) => {
        setAuthRequired(st.auth_required)
        setAuthenticated(st.authenticated)
        if (st.authenticated) {
          loadBootstrap()
        }
      })
      .catch(() => {
        loadBootstrap()
      })
  }, [loadBootstrap])

  useEffect(() => {
    if (!authenticated) return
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
  }, [authenticated, loadBootstrap])

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!tokenInput.trim() || authBusy) return
    setAuthBusy(true)
    setAuthError(null)
    try {
      await loginAuth(tokenInput.trim())
      setAuthenticated(true)
      setTokenInput('')
      await loadBootstrap()
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : '验证失败')
    } finally {
      setAuthBusy(false)
    }
  }

  const openTerminalTab = useCallback(
    (tab: OpenTerminalTab) => {
      setOpenTerminalTabs((prev) => {
        const exists = prev.some((t) => t.tmuxSession === tab.tmuxSession)
        if (exists) {
          return prev.map((t) => (t.tmuxSession === tab.tmuxSession ? { ...t, ...tab } : t))
        }
        return [...prev, tab]
      })
      setActiveTerminalSession(tab.tmuxSession)
      if (page !== 'terminals') {
        setDrawerVisible(true)
        setDrawerExpanded(true)
      }
    },
    [page]
  )

  const openSessionTerminal = useCallback(
    (s: Session) => {
      const tsess = s.terminal?.tmux_session || s.entry?.tmux_session
      if (!tsess) return
      openTerminalTab({
        tmuxSession: tsess,
        title: `${s.project_name} (${tsess})`,
        provider: s.provider,
        cwd: s.cwd,
        sshAttachCommand: s.entry?.powershell_command,
        localAttachCommand: s.entry?.remote_command,
      })
    },
    [openTerminalTab]
  )

  const openTmuxSessionDirect = useCallback(
    (tmuxSession: string, title?: string, provider: Provider = 'shell', cwd?: string) => {
      openTerminalTab({
        tmuxSession,
        title: title || tmuxSession,
        provider,
        cwd,
      })
    },
    [openTerminalTab]
  )

  const detachTerminalTab = useCallback((tmuxSession: string) => {
    setOpenTerminalTabs((prev) => {
      const next = prev.filter((t) => t.tmuxSession !== tmuxSession)
      setActiveTerminalSession((cur) => (cur === tmuxSession ? next[next.length - 1]?.tmuxSession || null : cur))
      setSplitTerminalSession((cur) => (cur === tmuxSession ? null : cur))
      if (next.length === 0) {
        setDrawerVisible(false)
      }
      return next
    })
  }, [])

  const handleTakeover = async (s: Session) => {
    if (takeoverBusy) return
    if (s.status === 'working') {
      const ok1 = window.confirm(
        `原进程 PID=${s.runtime?.pid ?? '?'} 当前正在工作，接管可能丢失本轮尚未落盘的输出。\n继续进入二次强确认？`
      )
      if (!ok1) return
      const ok2 = window.confirm(
        `【强确认】即将终止外部进程并在托管终端 resume。\n顺序：身份核验 → SIGTERM → 等待→SIGKILL → 复核死亡 → resume；任一步失败中止。\n确认执行？`
      )
      if (!ok2) return
    } else {
      const ok = window.confirm(
        `确认接管 ${s.provider}:${s.session_id.slice(0, 12)}？\n将终止外部进程 PID=${s.runtime?.pid ?? '?'}，再在托管终端原生 resume 并直接打开网页终端。`
      )
      if (!ok) return
    }
    setTakeoverBusy(true)
    setTakeoverMsg(null)
    try {
      const res = await takeoverSession(s.provider, s.session_id, s.status === 'working')
      if (res.ok) {
        setTakeoverMsg(`接管成功：原 PID=${res.killed_pid} 已终止，托管 resume -> ${res.tmux_session}/${res.tmux_pane}`)
        await loadBootstrap()
        if (res.tmux_session) {
          setInspectSession(null)
          openTmuxSessionDirect(res.tmux_session, `${s.project_name} (${res.tmux_session})`, s.provider, s.cwd)
        }
      } else {
        setTakeoverMsg(`接管失败：${res.reason}`)
      }
    } catch (e) {
      setTakeoverMsg(e instanceof Error ? e.message : '接管请求失败')
    } finally {
      setTakeoverBusy(false)
    }
  }

  const openMessages = (s: Session) => {
    setSelectedSessionKey(s.stable_key)
    setPage('messages')
  }

  const openProject = (projectKey: string) => {
    setSelectedProjectKey(projectKey)
    setPage('projects')
  }

  const jumpableOnlineCount = data ? data.sessions.filter((s) => s.is_online && s.can_jump).length : 0

  const navItems: Array<{ id: NavPage; label: string; icon: React.ComponentType<{ className?: string }>; badge?: number }> = [
    { id: 'overview', label: 'Overview 总览', icon: LayoutDashboard },
    {
      id: 'terminals',
      label: 'Terminals 共享终端',
      icon: SquareTerminal,
      badge: openTerminalTabs.length || jumpableOnlineCount || undefined,
    },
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
    { id: 'orchestration', label: 'Orchestration 总控调度', icon: GitBranch },
    { id: 'diagnostics', label: 'Diagnostics 诊断', icon: Stethoscope },
  ]

  if (authRequired && !authenticated) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#090d16] p-4 text-slate-200">
        <form
          onSubmit={handleAuthSubmit}
          className="w-full max-w-sm space-y-4 rounded-xl border border-slate-800 bg-[#0d1421] p-6 text-xs shadow-2xl"
        >
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-emerald-500 font-mono text-xs font-extrabold text-slate-950">
              CC
            </div>
            <div>
              <div className="text-sm font-bold text-white">CCDash 共享终端安全门禁</div>
              <div className="text-[11px] text-slate-400">当前主机已开启 CCDASH_WEB_TOKEN 访问鉴权</div>
            </div>
          </div>
          <div>
            <label className="mb-1.5 flex items-center gap-1.5 font-semibold text-slate-300">
              <KeyRound className="h-3.5 w-3.5 text-emerald-400" />
              <span>请输入访问口令</span>
            </label>
            <input
              type="password"
              autoFocus
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder="CCDASH_WEB_TOKEN"
              className="w-full rounded border border-slate-700 bg-[#090d16] px-3 py-2 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
            />
          </div>
          {authError && (
            <div className="rounded border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-rose-300">{authError}</div>
          )}
          <button
            type="submit"
            disabled={authBusy || !tokenInput.trim()}
            className="w-full rounded bg-emerald-500 py-2 font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
          >
            {authBusy ? '验证中...' : '解锁进入工作台'}
          </button>
        </form>
      </div>
    )
  }

  const showWorkspaceInPage = page === 'terminals'
  const showWorkspaceInDrawer = page !== 'terminals' && drawerVisible
  const keepWorkspaceHiddenAlive = page !== 'terminals' && !drawerVisible && openTerminalTabs.length > 0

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
            <div className="text-[10px] text-slate-500">AI &amp; 共享终端总控工作台</div>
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
                        : item.id === 'terminals'
                          ? 'bg-emerald-500/20 text-emerald-300'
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
          <div className="flex items-center gap-2">
            {page !== 'terminals' && openTerminalTabs.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  setDrawerVisible((v) => !v)
                  setDrawerExpanded(true)
                }}
                className="inline-flex items-center gap-1.5 rounded border border-emerald-500/50 bg-emerald-500/15 px-2.5 py-1 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/25"
              >
                <SquareTerminal className="h-3.5 w-3.5" />
                {drawerVisible ? `隐藏终端抽屉 (${openTerminalTabs.length})` : `展开共享终端 (${openTerminalTabs.length})`}
              </button>
            )}
            {page !== 'terminals' && openTerminalTabs.length === 0 && (
              <button
                type="button"
                onClick={() => setPage('terminals')}
                className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-xs text-emerald-300 hover:bg-emerald-500/20"
              >
                <Terminal className="h-3.5 w-3.5" /> 共享终端工作台
              </button>
            )}
            <button
              type="button"
              onClick={loadBootstrap}
              className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-xs text-slate-300 hover:border-cyan-500/50 hover:text-white"
            >
              <RefreshCw className="h-3.5 w-3.5" /> 立即同步
            </button>
          </div>
        </header>

        {/* 非终端专页的主内容视图 */}
        <main className={showWorkspaceInPage ? 'hidden' : 'min-h-0 flex-1 overflow-y-auto p-4'}>
          {error && (
            <div className="mb-3 rounded border border-red-500/40 bg-red-950/30 px-4 py-2 text-xs text-red-300">
              {error}
            </div>
          )}
          {!data ? (
            <div className="py-20 text-center text-xs text-slate-500">正在同步远端 Claude / Codex / 共享终端数据...</div>
          ) : (
            <>
              {page === 'overview' && (
                <OverviewPage
                  data={data}
                  onOpenMessages={openMessages}
                  onOpenTerminal={openSessionTerminal}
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
                  onOpenTerminal={openSessionTerminal}
                  onInspectSession={setInspectSession}
                />
              )}
              {page === 'sessions' && (
                <SessionsPage
                  sessions={data.sessions}
                  onOpenMessages={openMessages}
                  onOpenTerminal={openSessionTerminal}
                  onInspectSession={setInspectSession}
                />
              )}
              {page === 'inbox' && (
                <InboxPage
                  sessions={data.sessions}
                  onOpenMessages={openMessages}
                  onOpenTerminal={openSessionTerminal}
                  onRefresh={loadBootstrap}
                />
              )}
              {page === 'messages' && (
                <MessagesPage
                  projects={data.projects}
                  sessions={data.sessions}
                  selectedSessionKey={selectedSessionKey}
                  onSelectSession={setSelectedSessionKey}
                  onOpenTerminal={openSessionTerminal}
                  onOpenTmuxSession={openTmuxSessionDirect}
                  onReadUpdated={loadBootstrap}
                />
              )}
              {page === 'usage' && <UsagePage data={data} projects={data.projects} />}
              {page === 'orchestration' && <OrchestrationPage onOpenTmuxSession={openTmuxSessionDirect} />}
              {page === 'diagnostics' && <DiagnosticsPage />}
            </>
          )}
        </main>

        {/* 单一持久化的共享终端实例宿主：在专页与底部抽屉间切换绝不销毁 xterm / WebSocket */}
        {(showWorkspaceInPage || showWorkspaceInDrawer || keepWorkspaceHiddenAlive) && (
          <div
            className={
              showWorkspaceInPage
                ? 'min-h-0 flex-1 overflow-hidden p-4'
                : showWorkspaceInDrawer
                  ? drawerExpanded
                    ? 'h-[44vh] min-h-[260px] shrink-0 border-t-2 border-emerald-500/40 shadow-2xl'
                    : 'shrink-0 border-t border-slate-800'
                  : 'hidden'
            }
          >
            <TerminalWorkspace
              mode={showWorkspaceInPage ? 'page' : 'drawer'}
              projects={data?.projects || []}
              openTabs={openTerminalTabs}
              activeTabSession={activeTerminalSession}
              splitTabSession={splitTerminalSession}
              drawerExpanded={drawerExpanded}
              onSelectTab={setActiveTerminalSession}
              onSetSplitTab={setSplitTerminalSession}
              onOpenTerminal={openTerminalTab}
              onDetachTab={detachTerminalTab}
              onToggleDrawerExpand={() => setDrawerExpanded((v) => !v)}
              onCloseDrawer={() => setDrawerVisible(false)}
              onSwitchToFullPage={() => setPage('terminals')}
              onRefreshGlobal={loadBootstrap}
            />
          </div>
        )}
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
                label={inspectSession.can_jump ? 'SSH / PowerShell 同屏进入命令' : '只读会话说明'}
                note={inspectSession.entry.note}
              />
              {takeoverMsg && (
                <div className="rounded border border-cyan-500/40 bg-cyan-950/30 px-3 py-2 text-xs text-cyan-200">{takeoverMsg}</div>
              )}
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

            <div className="mt-3 flex flex-wrap justify-end gap-2 border-t border-slate-800 pt-3">
              {inspectSession.can_jump && (
                <button
                  type="button"
                  onClick={() => {
                    const target = inspectSession
                    setInspectSession(null)
                    openSessionTerminal(target)
                  }}
                  className="inline-flex items-center gap-1 rounded bg-emerald-500 px-3 py-1.5 font-bold text-slate-950 hover:bg-emerald-400"
                >
                  <Terminal className="h-3.5 w-3.5" /> 进入共享终端
                </button>
              )}
              {inspectSession.can_takeover && (
                <button
                  type="button"
                  disabled={takeoverBusy}
                  onClick={() => handleTakeover(inspectSession)}
                  className="rounded bg-amber-500 px-3 py-1.5 font-semibold text-slate-950 hover:bg-amber-400 disabled:opacity-50"
                >
                  {takeoverBusy ? '接管中...' : '接管并打开网页终端'}
                </button>
              )}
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
