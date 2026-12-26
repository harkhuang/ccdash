import React, { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  BarChart3,
  FolderTree,
  Lock,
  LogOut,
  RefreshCw,
  Terminal,
} from 'lucide-react'
import {
  AuthRequiredError,
  createFolderApi,
  deleteFolderApi,
  deleteSessionPermanentlyApi,
  emptyTrashApi,
  fetchAuthStatus,
  fetchBootstrap,
  fmtTokens,
  loginWithPassword,
  logoutAuth,
  markSessionRead,
  restoreSessionApi,
  trashSessionApi,
  updateFolderApi,
  updateSessionMetaApi,
} from './api'
import type { BootstrapPayload, FolderItem, NavPage, Session } from './types'
import { MessagesPage } from './components/MessagesPage'
import { SessionsPage } from './components/SessionsPage'
import { UsagePage } from './components/UsagePage'

export function getSessionDisplayName(s: Session): string {
  const custom = (s.custom_title || '').trim()
  if (custom) return custom
  const disp = (s.display_name || '').trim()
  if (disp) return disp
  const title = (s.title || '').trim()
  if (title && !title.startsWith('claude 会话')) return title
  return `${s.project_name} 对话`
}

export default function App() {
  const [authState, setAuthState] = useState<'checking' | 'locked' | 'ready'>('checking')
  const [passwordRequired, setPasswordRequired] = useState(false)
  const [loginPassword, setLoginPassword] = useState('')
  const [loginError, setLoginError] = useState<string | null>(null)
  const [loginBusy, setLoginBusy] = useState(false)

  const [page, setPage] = useState<NavPage>('sessions')
  const [data, setData] = useState<BootstrapPayload | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selectedSessionKey, setSelectedSessionKey] = useState<string | null>(null)
  const [sseConnected, setSseConnected] = useState(false)
  const [sseDisconnectedOnce, setSseDisconnectedOnce] = useState(false)

  useEffect(() => {
    let cancelled = false
    fetchAuthStatus()
      .then((st) => {
        if (cancelled) return
        setPasswordRequired(Boolean(st.password_required))
        setAuthState(st.authenticated ? 'ready' : 'locked')
      })
      .catch(() => {
        if (!cancelled) setAuthState('ready')
      })
    return () => {
      cancelled = true
    }
  }, [])

  const loadBootstrap = useCallback(async () => {
    try {
      const payload = await fetchBootstrap()
      setData({
        ...payload,
        folders: payload.folders ?? [],
      })
      setError(null)
    } catch (e) {
      if (e instanceof AuthRequiredError) {
        setPasswordRequired(true)
        setData(null)
        setAuthState('locked')
        return
      }
      setError(e instanceof Error ? e.message : '加载失败')
    }
  }, [])

  useEffect(() => {
    if (authState !== 'ready') return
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
                  folders: msg.folders ?? prev.folders ?? [],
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
  }, [authState, loadBootstrap])

  const handleLoginSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (loginBusy) return
    setLoginBusy(true)
    setLoginError(null)
    try {
      await loginWithPassword(loginPassword)
      setLoginPassword('')
      setAuthState('ready')
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : '密码错误')
    } finally {
      setLoginBusy(false)
    }
  }

  const handleLogout = async () => {
    try {
      await logoutAuth()
    } catch {
      // ignore
    }
    setData(null)
    setSseConnected(false)
    setSseDisconnectedOnce(false)
    setLoginError(null)
    setAuthState('locked')
  }

  // 点击或打开任意对话框即刻将其标记为已读（0ms 乐观清除未读 + 同步持久化后端）
  const acknowledgeSessionImmediate = useCallback((s: Session) => {
    setData((prev) => {
      if (!prev) return prev
      const target = prev.sessions.find((item) => item.stable_key === s.stable_key)
      if (!target || !target.is_unread) return prev
      const nextSessions = prev.sessions.map((item) =>
        item.stable_key === s.stable_key ? { ...item, is_unread: false, unread_count: 0 } : item
      )
      const nextUnreadTotal = nextSessions.reduce((acc, item) => acc + (item.is_unread ? 1 : 0), 0)
      return {
        ...prev,
        overview: { ...prev.overview, unread_count: nextUnreadTotal },
        sessions: nextSessions,
      }
    })
    if (s.is_unread || s.latest_completed_msg_ts_ms > 0) {
      markSessionRead(s.provider, s.session_id, {
        message_id: s.latest_completed_msg_id,
        timestamp_ms: s.latest_completed_msg_ts_ms,
        ordinal: s.latest_completed_msg_ordinal,
        source: 'web:click_open',
      }).catch(() => {})
    }
  }, [])

  const selectSessionByKey = useCallback(
    (key: string) => {
      setSelectedSessionKey(key)
      const hit = data?.sessions.find((s) => s.stable_key === key)
      if (hit) {
        acknowledgeSessionImmediate(hit)
      }
    },
    [data?.sessions, acknowledgeSessionImmediate]
  )

  const openSession = useCallback(
    (s: Session) => {
      setSelectedSessionKey(s.stable_key)
      acknowledgeSessionImmediate(s)
      setPage('messages')
    },
    [acknowledgeSessionImmediate]
  )

  // 当正停留在对话页面观看当前激活会话，若有新回复进来也自动标为已读
  useEffect(() => {
    if (page !== 'messages' || !data || data.sessions.length === 0) return
    const active =
      (selectedSessionKey && data.sessions.find((s) => s.stable_key === selectedSessionKey)) ||
      data.sessions[0]
    if (active && active.is_unread) {
      acknowledgeSessionImmediate(active)
    }
  }, [page, selectedSessionKey, data, acknowledgeSessionImmediate])

  // ── 文件夹与对话命名乐观管理操作 ───────────────────────────────────────────

  const handleCreateFolder = useCallback(
    async (name: string, initialSession?: Session): Promise<FolderItem | null> => {
      const clean = name.trim() || '新建文件夹'
      try {
        const res = await createFolderApi(clean, initialSession?.session_id)
        setData((prev) => {
          if (!prev) return prev
          const nextSessions = initialSession
            ? prev.sessions.map((s) =>
                s.stable_key === initialSession.stable_key
                  ? { ...s, folder_id: res.folder.folder_id }
                  : s
              )
            : prev.sessions
          return { ...prev, folders: res.folders, sessions: nextSessions }
        })
        return res.folder
      } catch {
        return null
      }
    },
    []
  )

  const handleUpdateFolder = useCallback(
    async (folderId: string, patch: { name?: string; collapsed?: boolean }) => {
      setData((prev) => {
        if (!prev) return prev
        return {
          ...prev,
          folders: (prev.folders || []).map((f) =>
            f.folder_id === folderId
              ? {
                  ...f,
                  ...(patch.name !== undefined ? { name: patch.name.trim() || f.name } : {}),
                  ...(patch.collapsed !== undefined ? { collapsed: patch.collapsed } : {}),
                }
              : f
          ),
        }
      })
      try {
        const res = await updateFolderApi(folderId, patch)
        setData((prev) => (prev ? { ...prev, folders: res.folders } : prev))
      } catch {
        loadBootstrap()
      }
    },
    [loadBootstrap]
  )

  const handleDeleteFolder = useCallback(
    async (folderId: string) => {
      setData((prev) => {
        if (!prev) return prev
        return {
          ...prev,
          folders: (prev.folders || []).filter((f) => f.folder_id !== folderId),
          sessions: prev.sessions.map((s) =>
            s.folder_id === folderId ? { ...s, folder_id: null } : s
          ),
        }
      })
      try {
        const res = await deleteFolderApi(folderId)
        setData((prev) => (prev ? { ...prev, folders: res.folders } : prev))
      } catch {
        loadBootstrap()
      }
    },
    [loadBootstrap]
  )

  const handleRenameSession = useCallback(
    async (s: Session, customTitle: string) => {
      const clean = customTitle.trim()
      setData((prev) => {
        if (!prev) return prev
        return {
          ...prev,
          sessions: prev.sessions.map((item) => {
            if (item.stable_key !== s.stable_key) return item
            const fallback =
              item.title && !item.title.startsWith('claude 会话')
                ? item.title
                : `${item.project_name} 对话`
            return {
              ...item,
              custom_title: clean,
              display_name: clean || fallback,
            }
          }),
        }
      })
      try {
        await updateSessionMetaApi(s.provider, s.session_id, { custom_title: clean })
      } catch {
        loadBootstrap()
      }
    },
    [loadBootstrap]
  )

  const handleMoveSessionToFolder = useCallback(
    async (s: Session, folderId: string | null) => {
      if ((s.folder_id || null) === folderId) return
      setData((prev) => {
        if (!prev) return prev
        return {
          ...prev,
          // 拖入某文件夹时自动展开该文件夹，反馈清晰自然
          folders: folderId
            ? (prev.folders || []).map((f) =>
                f.folder_id === folderId ? { ...f, collapsed: false } : f
              )
            : prev.folders,
          sessions: prev.sessions.map((item) =>
            item.stable_key === s.stable_key ? { ...item, folder_id: folderId } : item
          ),
        }
      })
      try {
        await updateSessionMetaApi(s.provider, s.session_id, { folder_id: folderId })
        if (folderId) {
          updateFolderApi(folderId, { collapsed: false }).catch(() => {})
        }
      } catch {
        loadBootstrap()
      }
    },
    [loadBootstrap]
  )

  const handleTrashSession = useCallback(
    async (s: Session) => {
      const nowMs = Date.now()
      setData((prev) => {
        if (!prev) return prev
        const nextSessions = prev.sessions.map((item) =>
          item.stable_key === s.stable_key
            ? { ...item, is_trashed: true, trashed_at_ms: nowMs, is_unread: false, unread_count: 0 }
            : item
        )
        const nextUnread = nextSessions.filter((x) => !x.is_trashed && x.is_unread).length
        const nextOnline = nextSessions.filter((x) => !x.is_trashed && x.is_online).length
        return {
          ...prev,
          overview: { ...prev.overview, unread_count: nextUnread, online_sessions: nextOnline },
          sessions: nextSessions,
        }
      })
      if (selectedSessionKey === s.stable_key) {
        const nextActive = (data?.sessions || []).find(
          (item) => !item.is_trashed && !item.is_unlinked && item.stable_key !== s.stable_key
        )
        setSelectedSessionKey(nextActive ? nextActive.stable_key : null)
      }
      try {
        await trashSessionApi(s.provider, s.session_id)
      } catch {
        loadBootstrap()
      }
    },
    [data?.sessions, selectedSessionKey, loadBootstrap]
  )

  const handleRestoreSession = useCallback(
    async (s: Session) => {
      setData((prev) => {
        if (!prev) return prev
        return {
          ...prev,
          sessions: prev.sessions.map((item) =>
            item.stable_key === s.stable_key
              ? { ...item, is_trashed: false, trashed_at_ms: 0 }
              : item
          ),
        }
      })
      try {
        await restoreSessionApi(s.provider, s.session_id)
      } catch {
        loadBootstrap()
      }
    },
    [loadBootstrap]
  )

  const handleDeleteSessionPermanently = useCallback(
    async (s: Session) => {
      setData((prev) => {
        if (!prev) return prev
        return {
          ...prev,
          sessions: prev.sessions.filter((item) => item.stable_key !== s.stable_key),
        }
      })
      try {
        await deleteSessionPermanentlyApi(s.provider, s.session_id)
      } catch {
        loadBootstrap()
      }
    },
    [loadBootstrap]
  )

  const handleEmptyTrash = useCallback(async () => {
    setData((prev) => {
      if (!prev) return prev
      return {
        ...prev,
        sessions: prev.sessions.filter((item) => !item.is_trashed),
      }
    })
    try {
      await emptyTrashApi()
    } catch {
      loadBootstrap()
    }
  }, [loadBootstrap])

  const activeSessions = (data?.sessions || []).filter((s) => !s.is_trashed)
  const trashedSessions = (data?.sessions || []).filter((s) => s.is_trashed)

  const navItems: Array<{
    id: NavPage
    label: string
    icon: React.ComponentType<{ className?: string }>
    badge?: number
  }> = [
    {
      id: 'sessions',
      label: '会话管理',
      icon: FolderTree,
      badge: data?.overview.online_sessions,
    },
    {
      id: 'messages',
      label: '对话终端',
      icon: Terminal,
      badge: data?.overview.unread_count,
    },
    {
      id: 'usage',
      label: '流量统计',
      icon: BarChart3,
    },
  ]

  const isWorkspacePage = page === 'messages'

  if (authState === 'checking') {
    return (
      <div className="flex h-[100dvh] w-full items-center justify-center bg-[#090d16] text-xs text-slate-400">
        正在连接 CCDash...
      </div>
    )
  }

  if (authState === 'locked') {
    return (
      <div className="flex h-[100dvh] w-full items-center justify-center bg-[#090d16] px-4 text-slate-200">
        <form
          onSubmit={handleLoginSubmit}
          className="w-full max-w-sm rounded-xl border border-slate-800/90 bg-[#0b101b] p-6 shadow-2xl"
        >
          <div className="mb-5 flex items-center gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-emerald-500 font-mono text-sm font-extrabold text-slate-950">
              CC
            </div>
            <div>
              <h1 className="text-base font-bold tracking-tight text-white">CCDash</h1>
              <p className="text-xs text-slate-400">请输入启动密码以访问工作台</p>
            </div>
          </div>

          <label className="mb-1.5 block text-xs text-slate-400" htmlFor="ccdash-login-pwd">
            访问密码
          </label>
          <div className="relative">
            <Lock className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
            <input
              id="ccdash-login-pwd"
              type="password"
              autoFocus
              autoComplete="current-password"
              value={loginPassword}
              onChange={(e) => setLoginPassword(e.target.value)}
              placeholder="输入访问密码"
              className="w-full rounded-lg border border-slate-700/80 bg-slate-900/90 py-2.5 pl-9 pr-3 text-sm text-white placeholder-slate-500 outline-none transition focus:border-emerald-500 focus:ring-1 focus:ring-emerald-500/40"
            />
          </div>

          {loginError && (
            <div className="mt-2.5 rounded-md border border-red-500/40 bg-red-950/40 px-3 py-1.5 text-xs text-red-300">
              {loginError}
            </div>
          )}

          <button
            type="submit"
            disabled={loginBusy || !loginPassword}
            className="mt-4 w-full rounded-lg bg-emerald-500 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {loginBusy ? '验证中...' : '解锁进入'}
          </button>
        </form>
      </div>
    )
  }

  return (
    <div className="flex h-[100dvh] w-full overflow-hidden bg-[#090d16] text-slate-200">
      {/* 全局最左侧固定导航栏：永久常驻 */}
      <aside
        data-testid="global-left-nav"
        className="flex w-48 shrink-0 flex-col border-r border-slate-800/90 bg-[#0b101b] lg:w-52"
      >
        <button
          type="button"
          onClick={() => setPage('sessions')}
          className="flex items-center gap-2.5 border-b border-slate-800/80 px-4 py-3.5 text-left transition hover:bg-slate-800/30"
        >
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-emerald-500 font-mono text-xs font-extrabold text-slate-950">
            CC
          </div>
          <div className="min-w-0">
            <div className="truncate text-sm font-bold tracking-tight text-white">CCDash</div>
            <div className="truncate text-[10px] text-slate-400">Claude 多端同步工作台</div>
          </div>
        </button>

        <nav className="flex-1 space-y-1 p-2.5 text-xs" aria-label="主导航栏">
          {navItems.map((item) => {
            const Icon = item.icon
            const active = page === item.id
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setPage(item.id)}
                aria-current={active ? 'page' : undefined}
                className={`flex w-full items-center justify-between rounded-md px-3 py-2.5 font-medium transition ${
                  active
                    ? 'bg-emerald-500/15 text-white ring-1 ring-emerald-500/30'
                    : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-100'
                }`}
              >
                <span className="flex items-center gap-2.5 truncate">
                  <Icon className={`h-4 w-4 shrink-0 ${active ? 'text-emerald-400' : 'text-slate-500'}`} />
                  <span className="truncate">{item.label}</span>
                </span>
                {item.badge !== undefined && item.badge > 0 && (
                  <span
                    className={`ml-1 rounded-full px-1.5 py-0.5 font-mono text-[10px] ${
                      item.id === 'messages'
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

        <div className="space-y-2 border-t border-slate-800/80 px-3.5 py-3 text-[11px] text-slate-500">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <span className={`h-2 w-2 rounded-full ${sseConnected ? 'bg-emerald-400' : 'bg-amber-400'}`} />
              <span>{sseConnected ? '实时同步在线' : '重连中...'}</span>
            </span>
            <button
              type="button"
              onClick={loadBootstrap}
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
              title="立即刷新"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </div>
          {data && (
            <div className="font-mono text-[10px] text-slate-400">
              今日 {fmtTokens(data.overview.today_tokens)} · 在线 {data.overview.online_sessions}
            </div>
          )}
          <div className="flex items-center justify-between gap-2">
            <div className="truncate font-mono text-[10px] text-slate-600">
              {data?.host || 'local'} · v{data?.version || '2.0.0'}
            </div>
            {passwordRequired && (
              <button
                type="button"
                onClick={handleLogout}
                className="inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-slate-400 transition hover:bg-slate-800 hover:text-slate-100"
                title="锁定并退出登录"
              >
                <LogOut className="h-3 w-3" />
                <span>退出</span>
              </button>
            )}
          </div>
        </div>
      </aside>

      {/* 右侧主内容区 */}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {!isWorkspacePage && (
          <header className="flex h-11 shrink-0 items-center justify-between border-b border-slate-800/90 bg-[#0d1320] px-5">
            <div className="flex items-center gap-3 text-xs">
              <Activity className="h-4 w-4 text-emerald-400" />
              <span className="font-semibold text-slate-100">
                {navItems.find((n) => n.id === page)?.label}
              </span>
              {data && (
                <span className="hidden font-mono text-[11px] text-slate-400 md:inline">
                  在线 {data.overview.online_sessions} · 今日流量 {fmtTokens(data.overview.today_tokens)}
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={loadBootstrap}
              className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-xs text-slate-300 hover:border-emerald-500/50 hover:text-white"
            >
              <RefreshCw className="h-3.5 w-3.5" /> 刷新
            </button>
          </header>
        )}

        <main
          className={
            isWorkspacePage
              ? 'ccr-shell flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-[#0c1014] text-[#e1e8ed]'
              : 'flex-1 overflow-y-auto p-4 md:p-5'
          }
        >
          {sseDisconnectedOnce && !sseConnected && (
            <div className="flex shrink-0 items-center justify-between border-b border-amber-500/40 bg-amber-950/40 px-4 py-1.5 text-xs text-amber-200">
              <span>实时流连接已断开，正在自动重连后端...</span>
              <button
                type="button"
                onClick={loadBootstrap}
                className="rounded border border-amber-400/50 px-2 py-0.5 text-[11px] hover:bg-amber-500/20"
              >
                重试
              </button>
            </div>
          )}
          {error && (
            <div className="shrink-0 border-b border-red-500/40 bg-red-950/30 px-4 py-1.5 text-xs text-red-300">
              {error}
            </div>
          )}
          {!data ? (
            <div className="py-20 text-center text-xs text-slate-500">正在同步会话数据...</div>
          ) : (
            <>
              {page === 'sessions' && (
                <SessionsPage
                  sessions={activeSessions}
                  trashedSessions={trashedSessions}
                  folders={data.folders || []}
                  onOpenMessages={openSession}
                  onCreateFolder={handleCreateFolder}
                  onUpdateFolder={handleUpdateFolder}
                  onDeleteFolder={handleDeleteFolder}
                  onRenameSession={handleRenameSession}
                  onMoveSession={handleMoveSessionToFolder}
                  onTrashSession={handleTrashSession}
                  onRestoreSession={handleRestoreSession}
                  onDeleteSessionPermanently={handleDeleteSessionPermanently}
                  onEmptyTrash={handleEmptyTrash}
                />
              )}
              {page === 'messages' && (
                <MessagesPage
                  projects={data.projects}
                  folders={data.folders || []}
                  sessions={activeSessions}
                  selectedSessionKey={selectedSessionKey}
                  onSelectSession={selectSessionByKey}
                  onCreateFolder={handleCreateFolder}
                  onUpdateFolder={handleUpdateFolder}
                  onDeleteFolder={handleDeleteFolder}
                  onRenameSession={handleRenameSession}
                  onMoveSession={handleMoveSessionToFolder}
                  onTrashSession={handleTrashSession}
                />
              )}
              {page === 'usage' && (
                <UsagePage
                  data={data}
                  projects={data.projects}
                  folders={data.folders || []}
                  onOpenSession={openSession}
                />
              )}
            </>
          )}
        </main>
      </div>
    </div>
  )
}
