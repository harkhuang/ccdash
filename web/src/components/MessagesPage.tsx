import React, { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowDown, CheckCheck, ChevronDown, ChevronRight, Search, Terminal, Wrench } from 'lucide-react'
import { fetchMessages, fmtClock, fmtRelativeTime, markSessionRead, takeoverSession } from '../api'
import type { MessageItem, Project, RuntimeStatus, Session } from '../types'
import { MarkdownView } from './MarkdownView'
import { CopyCommandBar, ProviderBadge, StatusBadge, UnreadBadge } from './StatusBadge'

interface Props {
  projects: Project[]
  sessions: Session[]
  selectedSessionKey: string | null
  onSelectSession: (key: string) => void
  onOpenTerminal: (s: Session) => void
  onOpenTmuxSession: (tmuxSession: string, title?: string, provider?: 'claude' | 'codex' | 'shell', cwd?: string) => void
  onReadUpdated: () => void
}

const ToolCollapse: React.FC<{ tools: MessageItem['tool_calls'] }> = ({ tools }) => {
  const [open, setOpen] = useState(false)
  if (!tools || tools.length === 0) return null
  return (
    <div className="mb-2 rounded border border-slate-800 bg-[#0b101b]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-[11px] text-slate-400 hover:text-slate-200"
      >
        {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
        <Wrench className="h-3 w-3 text-slate-500" />
        <span>已折叠 {tools.length} 次工具调用</span>
      </button>
      {open && (
        <div className="space-y-1 border-t border-slate-800/80 px-3 py-2 font-mono text-[11px] text-slate-400">
          {tools.map((t, idx) => (
            <div key={idx} className="truncate">
              <span className="text-cyan-300">{t.name}</span>
              {t.summary ? <span className="ml-2 text-slate-500">{t.summary}</span> : null}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export const MessagesPage: React.FC<Props> = ({
  projects,
  sessions,
  selectedSessionKey,
  onSelectSession,
  onOpenTerminal,
  onOpenTmuxSession,
  onReadUpdated,
}) => {
  const [projectFilter, setProjectFilter] = useState<string>('ALL')
  const [search, setSearch] = useState('')
  const [unreadOnly, setUnreadOnly] = useState(false)

  const [messages, setMessages] = useState<MessageItem[]>([])
  const [liveStatus, setLiveStatus] = useState<RuntimeStatus>('closed')
  const [loading, setLoading] = useState(false)
  const [hasNewBelow, setHasNewBelow] = useState(false)
  const [takeoverBusy, setTakeoverBusy] = useState(false)

  const scrollRef = useRef<HTMLDivElement | null>(null)
  const isAtBottomRef = useRef<boolean>(true)
  const prevCountRef = useRef<number>(0)

  const activeSession = useMemo(() => {
    if (selectedSessionKey) {
      const hit = sessions.find((s) => s.stable_key === selectedSessionKey)
      if (hit) return hit
    }
    return sessions[0] || null
  }, [sessions, selectedSessionKey])

  const filteredSessions = useMemo(() => {
    const q = search.trim().toLowerCase()
    return sessions.filter((s) => {
      if (projectFilter !== 'ALL' && s.project_key !== projectFilter) return false
      if (unreadOnly && !s.is_unread) return false
      if (q) {
        const hay = `${s.project_name} ${s.session_id} ${s.title} ${s.latest_summary}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [sessions, projectFilter, unreadOnly, search])

  // 加载初始消息 + 建立 500ms SSE 实时消息流
  useEffect(() => {
    if (!activeSession) {
      setMessages([])
      return
    }
    let cancelled = false
    setLoading(true)
    setHasNewBelow(false)
    isAtBottomRef.current = true
    prevCountRef.current = 0
    setLiveStatus(activeSession.status)

    fetchMessages(activeSession.provider, activeSession.session_id, 250)
      .then((res) => {
        if (cancelled) return
        setMessages(res.messages)
        if (res.meta?.status) setLiveStatus(res.meta.status as RuntimeStatus)
        prevCountRef.current = res.messages.length
        setLoading(false)
        requestAnimationFrame(() => {
          if (scrollRef.current) {
            scrollRef.current.scrollTop = scrollRef.current.scrollHeight
          }
        })
      })
      .catch(() => {
        if (!cancelled) setLoading(false)
      })

    const es = new EventSource(
      `/api/stream?provider=${encodeURIComponent(activeSession.provider)}&session_id=${encodeURIComponent(activeSession.session_id)}`
    )
    es.onmessage = (ev) => {
      try {
        const payload = JSON.parse(ev.data)
        if (payload.type === 'messages') {
          const nextMsgs: MessageItem[] = payload.messages || []
          if (payload.meta?.status) setLiveStatus(payload.meta.status as RuntimeStatus)
          const grew = nextMsgs.length > prevCountRef.current
          prevCountRef.current = nextMsgs.length
          setMessages(nextMsgs)
          if (grew) {
            if (isAtBottomRef.current) {
              requestAnimationFrame(() => {
                if (scrollRef.current) {
                  scrollRef.current.scrollTop = scrollRef.current.scrollHeight
                }
              })
            } else {
              setHasNewBelow(true)
            }
          }
        }
      } catch {
        // ignore
      }
    }

    return () => {
      cancelled = true
      es.close()
    }
  }, [activeSession?.stable_key])

  const handleScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight
    const atBottom = dist < 48
    isAtBottomRef.current = atBottom
    if (atBottom) setHasNewBelow(false)
  }

  const scrollToBottom = () => {
    const el = scrollRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    isAtBottomRef.current = true
    setHasNewBelow(false)
  }

  const handleTakeover = async () => {
    if (!activeSession || takeoverBusy) return
    const s = activeSession
    if (s.status === 'working') {
      if (!window.confirm(`原进程 PID=${s.runtime?.pid ?? '?'} 当前正在工作，接管可能丢失本轮未落盘输出。继续？`)) return
      if (!window.confirm(`【强确认】将终止外部进程并在托管终端原生 resume。确认执行？`)) return
    } else {
      if (!window.confirm(`确认接管 ${s.provider}:${s.session_id.slice(0, 12)}？将终止外部进程 PID=${s.runtime?.pid ?? '?'} 后托管 resume。`)) return
    }
    setTakeoverBusy(true)
    try {
      const res = await takeoverSession(s.provider, s.session_id, s.status === 'working')
      if (res.ok && res.tmux_session) {
        onReadUpdated()
        onOpenTmuxSession(res.tmux_session, `${s.project_name} (${res.tmux_session})`, s.provider, s.cwd)
      } else {
        window.alert(res.ok ? `接管成功：原 PID=${res.killed_pid} → ${res.tmux_session}` : `接管失败：${res.reason}`)
        onReadUpdated()
      }
    } catch (e) {
      window.alert(e instanceof Error ? e.message : '接管请求失败')
    } finally {
      setTakeoverBusy(false)
    }
  }

  const handleConfirmRead = async () => {
    if (!activeSession) return
    const lastCompleted = [...messages].reverse().find((m) => m.role === 'assistant' && m.is_complete)
    await markSessionRead(activeSession.provider, activeSession.session_id, {
      message_id: lastCompleted?.message_id ?? activeSession.latest_completed_msg_id,
      timestamp_ms: lastCompleted?.timestamp_ms ?? activeSession.latest_completed_msg_ts_ms,
      ordinal: lastCompleted?.ordinal ?? activeSession.latest_completed_msg_ordinal,
      source: 'web:messages_confirm',
    })
    onReadUpdated()
  }

  return (
    <div className="grid h-[calc(100vh-116px)] grid-cols-12 gap-3">
      {/* 左侧：工程导航 */}
      <div className="col-span-2 flex flex-col overflow-hidden rounded-lg border border-slate-800 bg-[#0f1623]">
        <div className="border-b border-slate-800 px-3 py-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          工程导航
        </div>
        <div className="flex-1 overflow-y-auto p-1.5 text-xs">
          <button
            type="button"
            onClick={() => setProjectFilter('ALL')}
            className={`mb-1 flex w-full items-center justify-between rounded px-2.5 py-1.5 text-left ${
              projectFilter === 'ALL' ? 'bg-cyan-500/15 text-cyan-200' : 'text-slate-300 hover:bg-slate-800/50'
            }`}
          >
            <span>全部工程</span>
            <span className="font-mono text-[10px] text-slate-500">{sessions.length}</span>
          </button>
          {projects.map((p) => (
            <button
              key={p.project_key}
              type="button"
              onClick={() => setProjectFilter(p.project_key)}
              className={`mb-0.5 flex w-full items-center justify-between gap-1 rounded px-2.5 py-1.5 text-left ${
                projectFilter === p.project_key
                  ? 'bg-cyan-500/15 text-cyan-200'
                  : 'text-slate-400 hover:bg-slate-800/50 hover:text-slate-200'
              }`}
            >
              <span className="truncate">{p.name}</span>
              <div className="flex shrink-0 items-center gap-1 font-mono text-[10px]">
                {p.unread_count > 0 && <span className="rounded bg-orange-500/20 px-1 text-orange-300">{p.unread_count}</span>}
                <span className="text-slate-500">{p.total_sessions}</span>
              </div>
            </button>
          ))}
        </div>
      </div>

      {/* 中间：会话列表 */}
      <div className="col-span-3 flex flex-col overflow-hidden rounded-lg border border-slate-800 bg-[#0f1623]">
        <div className="space-y-2 border-b border-slate-800 p-2.5">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-2 h-3.5 w-3.5 text-slate-500" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="筛选会话..."
              className="w-full rounded border border-slate-700 bg-[#0b101b] py-1 pl-7 pr-2 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
            />
          </div>
          <div className="flex items-center justify-between text-[11px]">
            <span className="text-slate-500">共 {filteredSessions.length} 条</span>
            <button
              type="button"
              onClick={() => setUnreadOnly((v) => !v)}
              className={`rounded px-2 py-0.5 ${unreadOnly ? 'bg-orange-500/20 text-orange-300' : 'text-slate-400 hover:text-slate-200'}`}
            >
              仅未读
            </button>
          </div>
        </div>

        <div className="flex-1 divide-y divide-slate-800/60 overflow-y-auto">
          {filteredSessions.slice(0, 120).map((s) => {
            const active = activeSession?.stable_key === s.stable_key
            return (
              <button
                key={s.stable_key}
                type="button"
                onClick={() => onSelectSession(s.stable_key)}
                className={`w-full px-3 py-2.5 text-left transition ${
                  active ? 'bg-slate-800/80 border-l-2 border-cyan-400' : 'hover:bg-slate-800/35'
                }`}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5">
                    <ProviderBadge provider={s.provider} />
                    <span className="truncate text-xs font-semibold text-slate-100">{s.project_name}</span>
                  </div>
                  <span className="font-mono text-[10px] text-slate-500">{fmtRelativeTime(s.last_activity_ms)}</span>
                </div>
                <div className="mt-1 flex items-center gap-1.5">
                  <StatusBadge status={s.status} />
                  <UnreadBadge unread={s.is_unread} />
                  {s.can_jump && <span className="rounded bg-emerald-500/20 px-1 text-[10px] text-emerald-300">可直达</span>}
                </div>
                <div className="mt-1 truncate text-[11px] text-slate-400">{s.latest_summary || s.title}</div>
              </button>
            )
          })}
        </div>
      </div>

      {/* 右侧：实时完整对话阅读区 */}
      <div className="relative col-span-7 flex flex-col overflow-hidden rounded-lg border border-slate-800 bg-[#0f1623]">
        {activeSession ? (
          <>
            <div className="space-y-2 border-b border-slate-800 bg-[#0d1421] px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <ProviderBadge provider={activeSession.provider} />
                  <span className="truncate text-sm font-bold text-white">{activeSession.project_name}</span>
                  <StatusBadge status={liveStatus} reason={activeSession.status_reason} />
                  <UnreadBadge unread={activeSession.is_unread} />
                </div>
                <div className="flex items-center gap-2">
                  <span className="font-mono text-[11px] text-slate-500">{activeSession.session_id.slice(0, 12)}</span>
                  {activeSession.can_jump && (
                    <button
                      type="button"
                      onClick={() => onOpenTerminal(activeSession)}
                      className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2.5 py-1 text-xs font-bold text-slate-950 hover:bg-emerald-400"
                    >
                      <Terminal className="h-3.5 w-3.5" /> 进入共享终端
                    </button>
                  )}
                  {activeSession.can_takeover && (
                    <button
                      type="button"
                      disabled={takeoverBusy}
                      onClick={handleTakeover}
                      className="inline-flex items-center gap-1 rounded border border-amber-500/60 bg-amber-500/20 px-2.5 py-1 text-xs text-amber-200 hover:bg-amber-500/30 disabled:opacity-50"
                    >
                      {takeoverBusy ? '接管中...' : '接管并进入终端'}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={handleConfirmRead}
                    className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-200 hover:border-emerald-500/50 hover:text-emerald-300"
                  >
                    <CheckCheck className="h-3.5 w-3.5" /> 确认已读
                  </button>
                </div>
              </div>
              <CopyCommandBar
                command={activeSession.entry.powershell_command}
                label={activeSession.entry.can_jump ? '进入原始终端 (PowerShell)' : '只读会话 · 打开看板'}
                note={activeSession.entry.note}
              />
            </div>

            <div
              ref={scrollRef}
              onScroll={handleScroll}
              className="flex-1 space-y-4 overflow-y-auto px-5 py-4"
            >
              {loading && messages.length === 0 ? (
                <div className="py-12 text-center text-xs text-slate-500">正在加载会话消息...</div>
              ) : messages.length === 0 ? (
                <div className="py-12 text-center text-xs text-slate-500">
                  暂无可展示对话记录（{activeSession.read_reason || '零 Token 会话或日志为空'}）
                </div>
              ) : (
                messages.map((m) => {
                  const isUser = m.role === 'user'
                  return (
                    <div
                      key={`${m.message_id}:${m.ordinal}`}
                      className={`rounded-lg border px-4 py-3 ${
                        isUser
                          ? 'border-cyan-500/25 bg-cyan-950/20'
                          : 'border-slate-800/90 bg-[#0b101b]'
                      }`}
                    >
                      <div className="mb-2 flex items-center justify-between text-[11px]">
                        <span className={`font-semibold ${isUser ? 'text-cyan-300' : 'text-emerald-300'}`}>
                          {isUser ? '用户' : `${activeSession.provider.toUpperCase()} 回复`}
                          {m.model ? <span className="ml-2 font-mono font-normal text-slate-500">{m.model}</span> : null}
                        </span>
                        <span className="font-mono text-slate-500">{fmtClock(m.timestamp_ms)}</span>
                      </div>
                      <ToolCollapse tools={m.tool_calls} />
                      <MarkdownView text={m.text} />
                    </div>
                  )
                })
              )}
            </div>

            {hasNewBelow && (
              <button
                type="button"
                onClick={scrollToBottom}
                className="absolute bottom-4 right-6 inline-flex items-center gap-1.5 rounded-full border border-orange-400/50 bg-orange-600 px-3.5 py-1.5 text-xs font-semibold text-white shadow-lg hover:bg-orange-500"
              >
                <ArrowDown className="h-3.5 w-3.5" /> 有新回复，跳至最新
              </button>
            )}
          </>
        ) : (
          <div className="flex flex-1 items-center justify-center text-xs text-slate-500">
            请从左侧选择一个会话
          </div>
        )}
      </div>
    </div>
  )
}
