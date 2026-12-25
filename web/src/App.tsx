import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  Activity,
  BarChart3,
  ListTree,
  RefreshCw,
  Terminal,
} from 'lucide-react'
import { fetchBootstrap, fmtTokens } from './api'
import type { BootstrapPayload, NavPage, Session } from './types'
import { MessagesPage } from './components/MessagesPage'
import { SessionsPage } from './components/SessionsPage'
import { UsagePage } from './components/UsagePage'

export default function App() {
  const [page, setPage] = useState<NavPage>('sessions')
  const [data, setData] = useState<BootstrapPayload | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selectedSessionKey, setSelectedSessionKey] = useState<string | null>(null)
  const [sseConnected, setSseConnected] = useState(false)
  const [sseDisconnectedOnce, setSseDisconnectedOnce] = useState(false)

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
      if (page === 'messages' && nextPage !== 'messages' && messagesLeaveAckRef.current) {
        await messagesLeaveAckRef.current()
      }
      setPage(nextPage)
    },
    [page]
  )

  const openSession = (s: Session) => {
    setSelectedSessionKey(s.stable_key)
    setPage('messages')
  }

  const navItems: Array<{
    id: NavPage
    label: string
    icon: React.ComponentType<{ className?: string }>
    badge?: number
  }> = [
    {
      id: 'sessions',
      label: '会话总览',
      icon: ListTree,
      badge: data?.overview.online_sessions,
    },
    {
      id: 'messages',
      label: '同步终端 / 对话',
      icon: Terminal,
      badge: data?.overview.unread_count,
    },
    {
      id: 'usage',
      label: 'Token 统计',
      icon: BarChart3,
    },
  ]

  const isWorkspacePage = page === 'messages'

  return (
    <div className="flex h-[100dvh] w-full overflow-hidden bg-[#090d16] text-slate-200">
      {/* 全局最左侧固定导航栏：任何页面、任何点击下永久保持固定，绝不消失 */}
      <aside
        data-testid="global-left-nav"
        className="flex w-48 shrink-0 flex-col border-r border-slate-800/90 bg-[#0b101b] lg:w-52"
      >
        <button
          type="button"
          onClick={() => navigateTo('sessions')}
          className="flex items-center gap-2.5 border-b border-slate-800/80 px-4 py-3.5 text-left transition hover:bg-slate-800/30"
        >
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-emerald-500 font-mono text-xs font-extrabold text-slate-950">
            CC
          </div>
          <div className="min-w-0">
            <div className="truncate text-sm font-bold tracking-tight text-white">CCDash</div>
            <div className="truncate text-[10px] text-slate-400">Claude 原生多端同步</div>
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
                onClick={() => navigateTo(item.id)}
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
              title="立即刷新会话与统计"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </div>
          {data && (
            <div className="font-mono text-[10px] text-slate-400">
              今日 {fmtTokens(data.overview.today_tokens)} · 在线 {data.overview.online_sessions}
            </div>
          )}
          <div className="truncate font-mono text-[10px] text-slate-600">
            {data?.host || 'local'} · v{data?.version || '2.0.0'}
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
                  Claude 在线 {data.overview.online_sessions} · 今日 {fmtTokens(data.overview.today_tokens)} tokens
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
              : 'flex-1 overflow-y-auto p-4'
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
            <div className="py-20 text-center text-xs text-slate-500">正在同步 Claude Code 会话数据...</div>
          ) : (
            <>
              {page === 'sessions' && <SessionsPage sessions={data.sessions} onOpenMessages={openSession} />}
              {page === 'messages' && (
                <MessagesPage
                  projects={data.projects}
                  sessions={data.sessions}
                  selectedSessionKey={selectedSessionKey}
                  onSelectSession={setSelectedSessionKey}
                  onReadUpdated={loadBootstrap}
                  onRegisterLeaveAck={(fn) => {
                    messagesLeaveAckRef.current = fn
                  }}
                />
              )}
              {page === 'usage' && <UsagePage data={data} projects={data.projects} />}
            </>
          )}
        </main>
      </div>
    </div>
  )
}
