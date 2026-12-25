import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowDown,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  Copy,
  GitBranch,
  History,
  Info,
  Loader2,
  Menu,
  Plus,
  Search,
  Send,
  Sparkles,
  Terminal,
  User,
  Wrench,
  X,
} from 'lucide-react'
import {
  fetchMessages,
  fmtClock,
  fmtRelativeTime,
  fmtTokens,
  markSessionRead,
  sendSessionMessage,
} from '../api'
import type {
  DispatchStatus,
  MessageDispatch,
  MessageItem,
  Project,
  Provider,
  RuntimeStatus,
  SendCapability,
  Session,
} from '../types'
import { MarkdownView } from './MarkdownView'
import { SkillExtractModal, type SkillExtractRequest } from './SkillExtractModal'
import '../styles/reader.css'

interface Props {
  projects: Project[]
  sessions: Session[]
  selectedSessionKey: string | null
  onSelectSession: (key: string) => void
  onReadUpdated: () => void
  onInspectSession: (session: Session) => void
  /** 注册“离开 Messages 回到其他页面时确认实际已读末尾”的回调 */
  onRegisterLeaveAck?: (fn: (() => Promise<void>) | null) => void
}

interface TurnGroup {
  turnKey: string
  turnIndex: number
  userMsg: MessageItem | null
  assistantMsgs: MessageItem[]
}

type SessionScopeFilter = 'all' | 'online' | 'replyable' | 'unread'

const QUICK_PROMPTS: Array<{ label: string; text: string }> = [
  { label: '继续', text: '继续执行下一步，完成后汇报结果。' },
  { label: '检查风险', text: '检查风险，先给出分析，不要修改。' },
  { label: '总结结果', text: '简要总结当前结果和待确认事项。' },
  { label: '暂不合并', text: '暂不合并，等待我确认。' },
]

const DRAFT_STORAGE_PREFIX = 'ccdash:draft:'
const INITIAL_VISIBLE_TURNS = 2

const DISPATCH_STEPS: Array<{ key: DispatchStatus; label: string }> = [
  { key: 'submitting', label: '提交中' },
  { key: 'delivered', label: '已投递' },
  { key: 'confirmed_received', label: '已确认接收' },
  { key: 'working', label: '工作中' },
  { key: 'completed', label: '已完成' },
]

function dispatchStepIndex(status: DispatchStatus): number {
  const idx = DISPATCH_STEPS.findIndex((s) => s.key === status)
  return idx
}

function dispatchLabel(status: DispatchStatus): string {
  switch (status) {
    case 'submitting':
      return '提交中'
    case 'delivered':
      return '已投递'
    case 'confirmed_received':
      return '已确认接收'
    case 'working':
      return '工作中'
    case 'completed':
      return '已完成'
    case 'timeout_unknown':
      return '接收状态未知'
    case 'failed':
      return '发送失败'
    default:
      return status
  }
}

function genClientRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

function draftKey(provider: string, sessionId: string): string {
  return `${DRAFT_STORAGE_PREFIX}${provider}:${sessionId}`
}

function readDraft(provider: string, sessionId: string): string {
  try {
    return window.localStorage.getItem(draftKey(provider, sessionId)) || ''
  } catch {
    return ''
  }
}

function writeDraft(provider: string, sessionId: string, text: string): void {
  try {
    const k = draftKey(provider, sessionId)
    if (text) {
      window.localStorage.setItem(k, text)
    } else {
      window.localStorage.removeItem(k)
    }
  } catch {
    // ignore
  }
}

function dedupeMessages(items: MessageItem[]): MessageItem[] {
  const seen = new Map<string, MessageItem>()
  const order: string[] = []
  for (const m of items) {
    const k = `${m.role}:${m.message_id}:${m.ordinal}`
    if (!seen.has(k)) {
      order.push(k)
    }
    seen.set(k, m)
  }
  return order.map((k) => seen.get(k)!).sort((a, b) => a.ordinal - b.ordinal)
}

function messagesSignature(items: MessageItem[]): string {
  if (items.length === 0) return '0'
  const first = items[0]
  const last = items[items.length - 1]
  return `${items.length}:${first.message_id}:${first.ordinal}:${last.message_id}:${last.ordinal}:${last.text.length}:${last.is_complete ? 1 : 0}:${last.tool_calls?.length || 0}`
}

function groupIntoTurns(messages: MessageItem[]): TurnGroup[] {
  const turns: TurnGroup[] = []
  let current: TurnGroup | null = null
  for (const m of messages) {
    if (m.role === 'user') {
      current = {
        turnKey: `u:${m.message_id}:${m.ordinal}`,
        turnIndex: turns.length + 1,
        userMsg: m,
        assistantMsgs: [],
      }
      turns.push(current)
    } else if (m.role === 'assistant') {
      if (!current) {
        current = {
          turnKey: `a:${m.message_id}:${m.ordinal}`,
          turnIndex: turns.length + 1,
          userMsg: null,
          assistantMsgs: [m],
        }
        turns.push(current)
      } else {
        current.assistantMsgs.push(m)
      }
    }
  }
  return turns
}

async function copyTextSafe(text: string): Promise<boolean> {
  if (!text.trim()) return false
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      const ok = document.execCommand('copy')
      ta.remove()
      return ok
    } catch {
      return false
    }
  }
}

const STATUS_META: Record<RuntimeStatus, { label: string; cls: string; prominent: boolean }> = {
  working: { label: '工作', cls: 'ccr-tag-working', prominent: true },
  waiting: { label: '等待', cls: 'ccr-tag-waiting', prominent: true },
  idle: { label: '空闲', cls: 'ccr-tag-idle', prominent: false },
  closed: { label: '关闭', cls: 'ccr-tag-closed', prominent: false },
  unknown: { label: '未知', cls: 'ccr-tag-unknown', prominent: true },
}

const ReaderToolSummary: React.FC<{ tools: MessageItem['tool_calls'] }> = ({ tools }) => {
  const [open, setOpen] = useState(false)
  if (!tools || tools.length === 0) return null
  const uniqueNames = Array.from(new Set(tools.map((t) => t.name))).slice(0, 4)
  return (
    <div className="ccr-tools">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1.5 rounded px-2 py-1 text-[12.5px] text-[#8495a5] transition hover:bg-[#172028] hover:text-[#c7d6e2]"
      >
        {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
        <Wrench className="h-3.5 w-3.5 text-[#6d8091]" />
        <span>
          工具过程 {tools.length} 次（{uniqueNames.join(' · ')}
          {tools.length > uniqueNames.length ? '…' : ''}）
        </span>
      </button>
      {open && (
        <div className="mt-1.5 space-y-1 border-l border-[#283139] pl-3 font-mono text-[12px] text-[#9baab7]">
          {tools.map((t, idx) => (
            <div key={idx} className="break-all leading-relaxed">
              <span className="text-[#79d2bf]">{t.name}</span>
              {t.summary ? <span className="ml-2 text-[#8495a5]">{t.summary}</span> : null}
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
  onReadUpdated,
  onInspectSession,
  onRegisterLeaveAck,
}) => {
  // 筛选状态：全部 / 在线 / 可回复 / 未读 + 搜索 + 提供方 + 工程
  const [search, setSearch] = useState('')
  const [scopeFilter, setScopeFilter] = useState<SessionScopeFilter>('all')
  const [providerFilter, setProviderFilter] = useState<'all' | Provider>('all')
  const [projectFilter, setProjectFilter] = useState<string>('ALL')
  const [drawerOpen, setDrawerOpen] = useState(false)

  // 阅读流状态
  const [messages, setMessages] = useState<MessageItem[]>([])
  const [hasMoreRemote, setHasMoreRemote] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [showHistory, setShowHistory] = useState(false)
  const [liveStatus, setLiveStatus] = useState<RuntimeStatus>('closed')
  const [liveStatusReason, setLiveStatusReason] = useState<string>('')
  const [loading, setLoading] = useState(false)
  const [streamDisconnected, setStreamDisconnected] = useState(false)
  const [newBelowCount, setNewBelowCount] = useState(0)

  // 双向通信能力与真实回执状态（严格按当前会话隔离）
  const [liveSendCap, setLiveSendCap] = useState<SendCapability | null>(null)
  const [dispatches, setDispatches] = useState<MessageDispatch[]>([])
  const [submittingKeys, setSubmittingKeys] = useState<Record<string, boolean>>({})
  const [localErrorBySession, setLocalErrorBySession] = useState<Record<string, string>>({})

  // 终端菜单、草稿、提炼弹窗、Toast
  const [terminalMenuOpen, setTerminalMenuOpen] = useState(false)
  const [draft, setDraft] = useState('')
  const [extractReq, setExtractReq] = useState<SkillExtractRequest | null>(null)
  const [toastMsg, setToastMsg] = useState('')

  const scrollRef = useRef<HTMLDivElement | null>(null)
  const sidebarScrollRef = useRef<HTMLDivElement | null>(null)
  const writerRef = useRef<HTMLTextAreaElement | null>(null)
  const terminalMenuRef = useRef<HTMLDivElement | null>(null)
  const isAtBottomRef = useRef<boolean>(true)
  const messagesRef = useRef<MessageItem[]>([])
  const msgSigRef = useRef<string>('0')
  const prevCountRef = useRef<number>(0)
  const reqSeqRef = useRef<number>(0)
  const toastTimerRef = useRef<number | null>(null)
  const selectionPendingRef = useRef<{ noteKey: string; text: string } | null>(null)
  const isComposingRef = useRef<boolean>(false)

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg)
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current)
    toastTimerRef.current = window.setTimeout(() => setToastMsg(''), 3000)
  }, [])

  const activeSession = useMemo(() => {
    if (selectedSessionKey) {
      const hit = sessions.find((s) => s.stable_key === selectedSessionKey)
      if (hit) return hit
    }
    return sessions[0] || null
  }, [sessions, selectedSessionKey])

  const activeSessionRef = useRef<Session | null>(activeSession)
  useEffect(() => {
    activeSessionRef.current = activeSession
  }, [activeSession])

  const scopeCounts = useMemo(() => {
    let online = 0
    let replyable = 0
    let unread = 0
    for (const s of sessions) {
      if (s.is_online) online += 1
      if (s.send_capability?.can_send) replyable += 1
      if (s.is_unread) unread += 1
    }
    return { all: sessions.length, online, replyable, unread }
  }, [sessions])

  const filteredSessions = useMemo(() => {
    const q = search.trim().toLowerCase()
    return sessions.filter((s) => {
      if (providerFilter !== 'all' && s.provider !== providerFilter) return false
      if (projectFilter !== 'ALL' && s.project_key !== projectFilter) return false
      const isSelected = s.stable_key === activeSession?.stable_key
      if (scopeFilter === 'online' && !s.is_online) return false
      if (scopeFilter === 'replyable' && !s.send_capability?.can_send) return false
      if (scopeFilter === 'unread' && !s.is_unread && !isSelected) return false
      if (q) {
        const hay = `${s.project_name} ${s.provider} ${s.session_id} ${s.git_branch || ''} ${s.title} ${s.latest_summary}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [sessions, providerFilter, projectFilter, scopeFilter, search, activeSession?.stable_key])

  const nextUnreadSession = useMemo(() => {
    if (sessions.length === 0) return null
    const idx = activeSession ? sessions.findIndex((s) => s.stable_key === activeSession.stable_key) : -1
    const ordered = idx >= 0 ? [...sessions.slice(idx + 1), ...sessions.slice(0, idx)] : sessions
    return ordered.find((s) => s.is_unread) || null
  }, [sessions, activeSession])

  // 关闭点击外部的终端下拉菜单
  useEffect(() => {
    if (!terminalMenuOpen) return
    const onDocClick = (e: MouseEvent) => {
      if (terminalMenuRef.current && !terminalMenuRef.current.contains(e.target as Node)) {
        setTerminalMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', onDocClick)
    return () => document.removeEventListener('mousedown', onDocClick)
  }, [terminalMenuOpen])

  // 同步当前会话的本地草稿（严格按 provider + full_session_id 隔离）
  useEffect(() => {
    if (!activeSession) {
      setDraft('')
      return
    }
    setDraft(readDraft(activeSession.provider, activeSession.session_id))
    setTerminalMenuOpen(false)
  }, [activeSession?.provider, activeSession?.session_id])

  // 自适应草稿输入框高度
  useEffect(() => {
    const ta = writerRef.current
    if (!ta) return
    ta.style.height = '28px'
    if (draft) {
      ta.style.height = `${Math.min(116, Math.max(28, ta.scrollHeight))}px`
    }
  }, [draft, activeSession?.stable_key])

  /**
   * 仅计算当前滚动视野内“底边完整展示”的最后一条已完成助手回复（10/11 已读竞态保护）。
   */
  const findLastFullyVisibleCompleted = useCallback((): MessageItem | null => {
    const el = scrollRef.current
    const curMsgs = messagesRef.current
    if (!el || curMsgs.length === 0) return null
    const containerRect = el.getBoundingClientRect()
    const nodes = el.querySelectorAll<HTMLElement>('[data-msg-ordinal]')
    let maxOrd = -1
    nodes.forEach((node) => {
      const r = node.getBoundingClientRect()
      if (r.bottom <= containerRect.bottom + 8 && r.bottom >= containerRect.top) {
        const ord = Number(node.dataset.msgOrdinal || '-1')
        if (ord > maxOrd) maxOrd = ord
      }
    })
    if (maxOrd < 0) return null
    const visibleCompleted = curMsgs.filter(
      (m) => m.role === 'assistant' && m.is_complete && m.ordinal <= maxOrd
    )
    return visibleCompleted.length > 0 ? visibleCompleted[visibleCompleted.length - 1] : null
  }, [])

  const acknowledgeVisibleOnLeave = useCallback(async () => {
    const sess = activeSessionRef.current
    const curMsgs = messagesRef.current
    if (!sess || !sess.is_unread || curMsgs.length === 0) return

    const target = isAtBottomRef.current
      ? [...curMsgs].reverse().find((m) => m.role === 'assistant' && m.is_complete) ?? null
      : findLastFullyVisibleCompleted()

    if (!target) return
    const prevOrd = sess.read_state?.read_ordinal ?? 0
    if (target.ordinal <= prevOrd && sess.read_state?.read_message_id === target.message_id) {
      return
    }
    try {
      await markSessionRead(sess.provider, sess.session_id, {
        message_id: target.message_id,
        timestamp_ms: target.timestamp_ms,
        ordinal: target.ordinal,
        source: isAtBottomRef.current ? 'web:messages_leave_bottom' : 'web:messages_leave_visible',
      })
      onReadUpdated()
    } catch {
      // ignore network error on leave
    }
  }, [findLastFullyVisibleCompleted, onReadUpdated])

  useEffect(() => {
    onRegisterLeaveAck?.(acknowledgeVisibleOnLeave)
    return () => onRegisterLeaveAck?.(null)
  }, [onRegisterLeaveAck, acknowledgeVisibleOnLeave])

  const switchToSession = useCallback(
    async (targetKey: string) => {
      if (targetKey === activeSessionRef.current?.stable_key) {
        setDrawerOpen(false)
        return
      }
      await acknowledgeVisibleOnLeave()
      setDrawerOpen(false)
      onSelectSession(targetKey)
    },
    [acknowledgeVisibleOnLeave, onSelectSession]
  )

  // 切换会话：立即清空旧正文与旧回执防残影 + 加载消息 + 建立 500ms SSE（同步消息、发送能力与真实回执）
  useEffect(() => {
    const mySeq = ++reqSeqRef.current
    setMessages([])
    messagesRef.current = []
    msgSigRef.current = '0'
    prevCountRef.current = 0
    setDispatches([])
    setLiveSendCap(activeSession?.send_capability ?? null)
    setHasMoreRemote(false)
    setShowHistory(false)
    setNewBelowCount(0)
    setStreamDisconnected(false)
    isAtBottomRef.current = true

    if (!activeSession) {
      setLoading(false)
      return
    }

    let cancelled = false
    let hadDisconnect = false
    setLoading(true)
    setLiveStatus(activeSession.status)
    setLiveStatusReason(activeSession.status_reason || '')

    const loadLatest = (scrollEnd: boolean) =>
      fetchMessages(activeSession.provider, activeSession.session_id, 250)
        .then((res) => {
          if (cancelled || reqSeqRef.current !== mySeq) return
          const cleaned = dedupeMessages(res.messages || [])
          messagesRef.current = cleaned
          msgSigRef.current = messagesSignature(cleaned)
          prevCountRef.current = cleaned.length
          setMessages(cleaned)
          setHasMoreRemote(Boolean(res.meta?.has_more))
          if (res.meta?.status) setLiveStatus(res.meta.status as RuntimeStatus)
          if (res.meta?.status_reason !== undefined) setLiveStatusReason(res.meta.status_reason)
          if (res.dispatches) setDispatches(res.dispatches)
          if (res.send_capability !== undefined) setLiveSendCap(res.send_capability)
          setLoading(false)
          if (scrollEnd) {
            requestAnimationFrame(() => {
              if (scrollRef.current) {
                scrollRef.current.scrollTop = scrollRef.current.scrollHeight
                isAtBottomRef.current = true
              }
            })
          }
        })
        .catch(() => {
          if (!cancelled && reqSeqRef.current === mySeq) setLoading(false)
        })

    loadLatest(true)

    const es = new EventSource(
      `/api/stream?provider=${encodeURIComponent(activeSession.provider)}&session_id=${encodeURIComponent(activeSession.session_id)}`
    )

    es.onopen = () => {
      if (cancelled || reqSeqRef.current !== mySeq) return
      setStreamDisconnected(false)
      if (hadDisconnect) {
        hadDisconnect = false
        loadLatest(isAtBottomRef.current)
      }
    }

    es.onerror = () => {
      if (cancelled || reqSeqRef.current !== mySeq) return
      hadDisconnect = true
      setStreamDisconnected(true)
    }

    es.onmessage = (ev) => {
      if (cancelled || reqSeqRef.current !== mySeq) return
      try {
        const payload = JSON.parse(ev.data)
        if (payload.type !== 'messages') return
        // 严防串会话：严格核对 provider 与完整 session_id
        if (payload.provider !== activeSession.provider || payload.session_id !== activeSession.session_id) {
          return
        }
        if (payload.meta?.status) setLiveStatus(payload.meta.status as RuntimeStatus)
        if (payload.meta?.status_reason !== undefined) setLiveStatusReason(payload.meta.status_reason)
        if (Array.isArray(payload.dispatches)) setDispatches(payload.dispatches)
        if (payload.send_capability !== undefined) setLiveSendCap(payload.send_capability)

        const incoming = dedupeMessages(payload.messages || [])
        const minIncomingOrd = incoming.length > 0 ? incoming[0].ordinal : Infinity
        const olderKept = messagesRef.current.filter((m) => m.ordinal < minIncomingOrd)
        const merged = dedupeMessages([...olderKept, ...incoming])

        const nextSig = messagesSignature(merged)
        if (nextSig === msgSigRef.current) return

        const delta = Math.max(0, merged.length - prevCountRef.current)
        msgSigRef.current = nextSig
        messagesRef.current = merged
        prevCountRef.current = merged.length
        setMessages(merged)

        if (delta > 0) {
          if (isAtBottomRef.current) {
            requestAnimationFrame(() => {
              if (scrollRef.current) {
                scrollRef.current.scrollTop = scrollRef.current.scrollHeight
              }
            })
          } else {
            setNewBelowCount((c) => c + delta)
          }
        }
      } catch {
        // ignore malformed sse packet
      }
    }

    return () => {
      cancelled = true
      es.close()
    }
  }, [activeSession?.stable_key])

  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    isAtBottomRef.current = true
    setNewBelowCount(0)
  }, [])

  const handleScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight
    const atBottom = dist < 44
    isAtBottomRef.current = atBottom
    if (atBottom) setNewBelowCount(0)
  }

  const turns = useMemo(() => groupIntoTurns(messages), [messages])
  const hiddenTurnCount = Math.max(0, turns.length - INITIAL_VISIBLE_TURNS)
  const visibleTurns = showHistory || hiddenTurnCount === 0 ? turns : turns.slice(-INITIAL_VISIBLE_TURNS)

  const toggleHistory = useCallback(() => {
    const el = scrollRef.current
    const oldTop = el?.scrollTop ?? 0
    const oldHeight = el?.scrollHeight ?? 0
    const expanding = !showHistory
    setShowHistory(expanding)
    requestAnimationFrame(() => {
      const now = scrollRef.current
      if (!now) return
      if (expanding) {
        now.scrollTop = Math.max(0, now.scrollHeight - oldHeight + oldTop)
      } else {
        now.scrollTop = now.scrollHeight
        isAtBottomRef.current = true
      }
    })
  }, [showHistory])

  const handleLoadOlderRemote = async () => {
    if (!activeSession || loadingMore || messages.length === 0) return
    const earliestOrd = messages[0].ordinal
    const el = scrollRef.current
    const oldTop = el?.scrollTop ?? 0
    const oldHeight = el?.scrollHeight ?? 0
    setLoadingMore(true)
    try {
      const res = await fetchMessages(activeSession.provider, activeSession.session_id, 150, earliestOrd)
      const merged = dedupeMessages([...(res.messages || []), ...messagesRef.current])
      messagesRef.current = merged
      msgSigRef.current = messagesSignature(merged)
      prevCountRef.current = merged.length
      setMessages(merged)
      setHasMoreRemote(Boolean(res.meta?.has_more))
      setShowHistory(true)
      requestAnimationFrame(() => {
        const now = scrollRef.current
        if (now) {
          now.scrollTop = Math.max(0, now.scrollHeight - oldHeight + oldTop)
        }
      })
    } catch {
      showToast('加载更早历史失败')
    } finally {
      setLoadingMore(false)
    }
  }

  const handleConfirmRead = useCallback(async () => {
    if (!activeSession) return
    const target = isAtBottomRef.current
      ? [...messagesRef.current].reverse().find((m) => m.role === 'assistant' && m.is_complete) ?? null
      : findLastFullyVisibleCompleted()

    if (!target) {
      showToast('当前视野内尚无完整展示的完成回复')
      return
    }
    await markSessionRead(activeSession.provider, activeSession.session_id, {
      message_id: target.message_id,
      timestamp_ms: target.timestamp_ms,
      ordinal: target.ordinal,
      source: isAtBottomRef.current ? 'web:messages_confirm_bottom' : 'web:messages_confirm_visible',
    })
    showToast(
      isAtBottomRef.current
        ? `${activeSession.project_name} 已确认读至最新完成回复`
        : `已仅确认至当前视野第 #${target.ordinal} 条，下方新回复仍保持未读`
    )
    onReadUpdated()
  }, [activeSession, findLastFullyVisibleCompleted, onReadUpdated, showToast])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (extractReq) return
      const tag = (e.target as HTMLElement | null)?.tagName
      const typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
      if (e.key === 'End' && !typing) {
        e.preventDefault()
        scrollToBottom()
        return
      }
      if (typing || e.ctrlKey || e.metaKey || e.altKey) return
      const k = e.key.toLowerCase()
      if (k === 'h' && hiddenTurnCount > 0) {
        e.preventDefault()
        toggleHistory()
      } else if (k === 'r') {
        e.preventDefault()
        writerRef.current?.focus()
      } else if (k === 'm') {
        e.preventDefault()
        handleConfirmRead()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [extractReq, scrollToBottom, hiddenTurnCount, toggleHistory, handleConfirmRead])

  // 本地草稿变更与快捷填充（快捷指令只填充输入框，绝不自动提交）
  const handleDraftChange = (value: string) => {
    setDraft(value)
    if (activeSession) {
      writeDraft(activeSession.provider, activeSession.session_id, value)
      setLocalErrorBySession((prev) => {
        if (!prev[activeSession.stable_key]) return prev
        const next = { ...prev }
        delete next[activeSession.stable_key]
        return next
      })
    }
  }

  const handleQuickPrompt = (snippet: string) => {
    const next = (draft ? `${draft}\n${snippet}` : snippet).slice(0, 8000)
    handleDraftChange(next)
    writerRef.current?.focus()
  }

  const handleCopyDraft = async () => {
    if (!draft.trim()) return
    const ok = await copyTextSafe(draft)
    showToast(ok ? '指令已复制到剪贴板，可粘贴到原终端执行' : '复制失败，请手动 Ctrl+C')
  }

  const effectiveSendCap: SendCapability | null = liveSendCap ?? activeSession?.send_capability ?? null
  const activeKey = activeSession?.stable_key || ''
  const isSubmittingCurrent = Boolean(activeKey && submittingKeys[activeKey])
  const latestDispatch: MessageDispatch | null = useMemo(() => {
    if (!activeSession || dispatches.length === 0) return null
    const hit = dispatches.find(
      (d) => d.provider === activeSession.provider && d.session_id === activeSession.session_id
    )
    return hit || null
  }, [dispatches, activeSession])

  const hasInflightDispatch =
    latestDispatch !== null && (latestDispatch.status === 'submitting' || latestDispatch.status === 'delivered')
  const canSendNow = Boolean(effectiveSendCap?.can_send && !streamDisconnected && !hasInflightDispatch)
  const localSendError = activeKey ? localErrorBySession[activeKey] || '' : ''

  // 向经完整核验的原始托管会话安全发送指令（绝不伪造消息、绝不自动重发、防重复提交）
  const handleSendMessage = async () => {
    const sess = activeSessionRef.current
    if (!sess) return
    const textToSend = draft
    if (!textToSend.trim()) return
    if (!canSendNow || isSubmittingCurrent) return

    const sKey = sess.stable_key
    const reqId = genClientRequestId()
    setSubmittingKeys((prev) => ({ ...prev, [sKey]: true }))
    setLocalErrorBySession((prev) => {
      const next = { ...prev }
      delete next[sKey]
      return next
    })

    // 仅在状态栏显示“提交中”，绝不向对话流伪造消息
    const optimisticBar: MessageDispatch = {
      dispatch_id: `pending-${reqId.slice(0, 8)}`,
      client_request_id: reqId,
      provider: sess.provider,
      session_id: sess.session_id,
      text_preview: textToSend.trim().replace(/\n/g, ' ').slice(0, 96),
      text_hash: '',
      status: 'submitting',
      status_detail: '正在校验身份链与终端状态并投递…',
      target_socket: sess.terminal.tmux_socket,
      target_pane: sess.terminal.tmux_pane,
      target_pid: sess.runtime?.pid ?? null,
      confirmed_user_msg_id: null,
      confirmed_user_ordinal: 0,
      completed_asst_msg_id: null,
      created_at_ms: Date.now(),
      delivered_at_ms: 0,
      confirmed_at_ms: 0,
      updated_at_ms: Date.now(),
    }
    setDispatches((prev) => [optimisticBar, ...prev.filter((d) => d.dispatch_id !== optimisticBar.dispatch_id)])

    try {
      const res = await sendSessionMessage(sess.provider, sess.session_id, {
        text: textToSend,
        client_request_id: reqId,
      })

      if (res.send_capability && activeSessionRef.current?.stable_key === sKey) {
        setLiveSendCap(res.send_capability)
      }

      if (res.ok && res.dispatch) {
        // 仅在后端确认投递成功时清空该会话草稿（若已切走会话也只清原会话存储）
        writeDraft(sess.provider, sess.session_id, '')
        if (activeSessionRef.current?.stable_key === sKey) {
          setDraft('')
          setDispatches((prev) => [
            res.dispatch!,
            ...prev.filter(
              (d) =>
                d.dispatch_id !== optimisticBar.dispatch_id &&
                d.dispatch_id !== res.dispatch!.dispatch_id
            ),
          ])
          showToast('已投递到原终端，等待原始会话确认接收…')
        }
      } else {
        const errText = res.detail || `发送被拒绝 (${res.code || res.httpStatus})`
        setLocalErrorBySession((prev) => ({ ...prev, [sKey]: errText }))
        if (activeSessionRef.current?.stable_key === sKey) {
          setDispatches((prev) => {
            const withoutPending = prev.filter((d) => d.dispatch_id !== optimisticBar.dispatch_id)
            return res.dispatch ? [res.dispatch, ...withoutPending] : withoutPending
          })
          showToast(errText)
        }
      }
    } catch {
      const errText = '网络断开或请求异常：未确认是否投递成功，已保留草稿，请到原终端核对（系统不会自动重发）'
      setLocalErrorBySession((prev) => ({ ...prev, [sKey]: errText }))
      if (activeSessionRef.current?.stable_key === sKey) {
        setDispatches((prev) => prev.filter((d) => d.dispatch_id !== optimisticBar.dispatch_id))
        showToast('网络异常，请核对原终端状态')
      }
    } finally {
      setSubmittingKeys((prev) => {
        const next = { ...prev }
        delete next[sKey]
        return next
      })
    }
  }

  // 在 pointerdown 捕获选区（点击按钮前浏览器尚未清空 selection）
  const captureSelectionForMessage = (
    e: React.PointerEvent<HTMLButtonElement>,
    noteKey: string
  ) => {
    selectionPendingRef.current = null
    const article = e.currentTarget.closest<HTMLElement>('[data-assistant-article]')
    const answerArea = article?.querySelector<HTMLElement>('.ccr-answer')
    const sel = window.getSelection()
    if (
      answerArea &&
      sel &&
      sel.rangeCount > 0 &&
      sel.anchorNode &&
      sel.focusNode &&
      answerArea.contains(sel.anchorNode) &&
      answerArea.contains(sel.focusNode)
    ) {
      const selectedText = sel.toString().trim()
      if (selectedText) {
        selectionPendingRef.current = { noteKey, text: selectedText }
      }
    }
  }

  const openSkillExtractForMessage = (turn: TurnGroup, msg: MessageItem) => {
    if (!activeSession) return
    const noteKey = `${activeSession.provider}:${activeSession.session_id}:${msg.message_id}`
    const pending = selectionPendingRef.current
    const selectedExcerpt = pending && pending.noteKey === noteKey ? pending.text : null
    selectionPendingRef.current = null

    const provLabel =
      activeSession.provider === 'claude' ? 'Claude' : activeSession.provider === 'codex' ? 'Codex' : 'Agy'
    setExtractReq({
      noteKey,
      provider: activeSession.provider,
      sessionId: activeSession.session_id,
      messageId: msg.message_id,
      defaultSource: `${activeSession.project_name} · ${provLabel} · ${msg.message_id}`,
      defaultAsk: turn.userMsg?.text || '',
      defaultEvidence: msg.text || '',
      selectedExcerpt,
      isManualBlank: false,
    })
  }

  const openBlankSkillExtract = () => {
    const prov = activeSession?.provider || 'manual'
    const sid = activeSession?.session_id || 'personal'
    setExtractReq({
      noteKey: `manual:${prov}:${sid}`,
      provider: prov,
      sessionId: sid,
      messageId: null,
      defaultSource: '',
      defaultAsk: '',
      defaultEvidence: '',
      selectedExcerpt: null,
      isManualBlank: true,
    })
  }

  const latestAssistantId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i].role === 'assistant') return `${messages[i].message_id}:${messages[i].ordinal}`
    }
    return null
  }, [messages])

  const renderSessionRail = (inDrawer: boolean) => (
    <div className="flex h-full min-h-0 flex-col bg-[#10151a]">
      {/* 左栏顶部：标题 + 全部/在线/可回复/未读筛选 + 搜索 + 提供方/工程筛选 */}
      <div className="space-y-2 border-b border-[#283139] px-3.5 py-3">
        <div className="flex items-center gap-2">
          <b className="ccr-mono text-[14px] tracking-wider text-[#58e1c3]">SESSIONS</b>
          <span className="ccr-mono text-[12.5px] text-[#8495a5]">{filteredSessions.length}</span>
          {inDrawer && (
            <button
              type="button"
              onClick={() => setDrawerOpen(false)}
              aria-label="关闭会话列表"
              className="ml-auto rounded p-1 text-[#9baab7] hover:bg-[#202c34] hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>

        {/* 四档筛选：全部 / 在线 / 可回复 / 未读 */}
        <div className="grid grid-cols-4 gap-1 text-[11.5px]" role="group" aria-label="会话范围筛选">
          {(
            [
              { id: 'all', label: '全部', count: scopeCounts.all, activeCls: 'border-[#58e1c3] bg-[#14302f] text-[#58e1c3]' },
              { id: 'online', label: '在线', count: scopeCounts.online, activeCls: 'border-[#60a5fa] bg-[#142538] text-[#93c5fd]' },
              { id: 'replyable', label: '可回复', count: scopeCounts.replyable, activeCls: 'border-[#22c55e] bg-[#12301f] text-[#6ee7a0]' },
              { id: 'unread', label: '未读', count: scopeCounts.unread, activeCls: 'border-[#ffba64] bg-[#ffba64] text-[#241809]' },
            ] as const
          ).map((tab) => {
            const active = scopeFilter === tab.id
            return (
              <button
                key={tab.id}
                type="button"
                data-scope-filter={tab.id}
                aria-pressed={active}
                onClick={() => setScopeFilter(tab.id)}
                className={`rounded border px-1.5 py-1 text-center font-medium transition ${
                  active
                    ? tab.activeCls
                    : 'border-[#283139] bg-[#0b1015] text-[#94a4b2] hover:border-[#3c4b57] hover:text-white'
                }`}
              >
                <span>{tab.label}</span>
                {tab.id !== 'all' && <span className="ccr-mono ml-0.5 text-[10.5px] opacity-85">{tab.count}</span>}
              </button>
            )
          })}
        </div>

        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#788a99]" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索工程 / SID / 摘要..."
            aria-label="搜索会话"
            className="w-full rounded-[5px] border border-[#2c3842] bg-[#0b1015] py-1.5 pl-8 pr-2.5 text-[13px] text-[#e1e8ed] placeholder-[#738494] focus:border-[#58e1c3] focus:outline-none"
          />
        </div>

        <div className="flex items-center gap-1.5">
          <div className="inline-flex shrink-0 overflow-hidden rounded-[5px] border border-[#2c3842] bg-[#0b1015] text-[12px]">
            {(['all', 'claude', 'codex', 'agy'] as const).map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => setProviderFilter(p)}
                className={`px-2 py-1 transition ${
                  providerFilter === p
                    ? 'bg-[#193033] font-semibold text-[#58e1c3]'
                    : 'text-[#8c9da9] hover:text-white'
                }`}
              >
                {p === 'all' ? '全部' : p === 'claude' ? 'Claude' : p === 'codex' ? 'Codex' : 'Agy'}
              </button>
            ))}
          </div>

          <select
            value={projectFilter}
            onChange={(e) => setProjectFilter(e.target.value)}
            aria-label="按工程筛选"
            className="min-w-0 flex-1 truncate rounded-[5px] border border-[#2c3842] bg-[#0b1015] px-2 py-1 text-[12px] text-[#c7d4df] focus:border-[#58e1c3] focus:outline-none"
          >
            <option value="ALL">全部工程 ({projects.length})</option>
            {projects.map((p) => (
              <option key={p.project_key} value={p.project_key}>
                {p.name}
                {p.unread_count > 0 ? ` (未读${p.unread_count})` : ` (${p.total_sessions})`}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* 会话列表 */}
      <div ref={inDrawer ? undefined : sidebarScrollRef} className="flex-1 overflow-y-auto">
        {filteredSessions.length === 0 ? (
          <div className="px-4 py-10 text-center text-[13px] text-[#8495a5]">
            没有符合条件的会话
            {(search || scopeFilter !== 'all' || providerFilter !== 'all' || projectFilter !== 'ALL') && (
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => {
                    setSearch('')
                    setScopeFilter('all')
                    setProviderFilter('all')
                    setProjectFilter('ALL')
                  }}
                  className="ccr-txtbtn"
                >
                  重置筛选
                </button>
              </div>
            )}
          </div>
        ) : (
          filteredSessions.slice(0, 150).map((s) => {
            const isActive = activeSession?.stable_key === s.stable_key
            const st = STATUS_META[s.status] ?? STATUS_META.unknown
            const showStatusTag = st.prominent || s.status === 'idle' || s.status === 'closed'
            const isReplyable = Boolean(s.send_capability?.can_send)
            return (
              <button
                key={s.stable_key}
                type="button"
                data-session-key={s.stable_key}
                aria-current={isActive ? 'true' : undefined}
                onClick={() => switchToSession(s.stable_key)}
                className={`ccr-session ${isActive ? 'is-active' : ''}`}
              >
                <div className="flex items-center gap-1.5">
                  <strong className="ccr-proj-name ccr-mono min-w-0 truncate text-[14.5px] font-semibold text-[#e1e8ed]">
                    {s.project_name}
                  </strong>
                  <span
                    className={`ccr-provider ${
                      s.provider === 'claude'
                        ? 'ccr-provider-claude'
                        : s.provider === 'codex'
                        ? 'ccr-provider-codex'
                        : 'ccr-provider-agy'
                    }`}
                  >
                    {s.provider === 'claude' ? 'Claude' : s.provider === 'codex' ? 'Codex' : 'Agy'}
                  </span>
                  <time className="ccr-mono ml-auto shrink-0 text-[12px] text-[#7f909f]">
                    {fmtRelativeTime(s.last_activity_ms)}
                  </time>
                </div>

                {/* 独立状态维度：未读/已读、运行状态、是否可安全回复 */}
                <div className="mt-1.5 flex items-center gap-1.5">
                  {s.is_unread ? (
                    <span className="ccr-tag ccr-tag-unread">未读</span>
                  ) : (
                    <span className="ccr-tag ccr-tag-read">已读</span>
                  )}
                  {showStatusTag && <span className={`ccr-tag ${st.cls}`}>{st.label}</span>}
                  {isReplyable ? (
                    <span className="ccr-tag ccr-tag-replyable ml-auto">可回复</span>
                  ) : !s.can_jump ? (
                    <span className="ml-auto text-[11px] text-[#6d7f8e]">只读</span>
                  ) : null}
                </div>

                <p className="mt-1.5 truncate text-[13px] leading-snug text-[#a5b5c2]">
                  {s.latest_summary || s.title}
                </p>
              </button>
            )
          })
        )}
      </div>
    </div>
  )

  const activeStatusMeta = activeSession
    ? STATUS_META[liveStatus] ?? STATUS_META.unknown
    : STATUS_META.closed

  // 渲染发送回执状态条（仅当前会话，绝不串会话）
  const renderDispatchBar = () => {
    if (localSendError) {
      return (
        <div className="ccr-dispatch-bar is-error" data-testid="dispatch-status-bar" role="status">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          <span className="font-semibold">发送失败</span>
          <span className="min-w-0 flex-1 break-words">{localSendError}</span>
          <button
            type="button"
            onClick={() =>
              setLocalErrorBySession((prev) => {
                const next = { ...prev }
                delete next[activeKey]
                return next
              })
            }
            className="ml-auto rounded px-1.5 py-0.5 text-[11.5px] opacity-80 hover:opacity-100"
          >
            关闭
          </button>
        </div>
      )
    }

    if (!latestDispatch) return null

    const st = latestDispatch.status
    const stepIdx = dispatchStepIndex(st)
    const barCls =
      st === 'timeout_unknown'
        ? 'is-warn'
        : st === 'failed'
        ? 'is-error'
        : st === 'completed' || st === 'confirmed_received'
        ? 'is-ok'
        : ''

    return (
      <div className={`ccr-dispatch-bar ${barCls}`} data-testid="dispatch-status-bar" data-dispatch-status={st} role="status">
        {(st === 'submitting' || st === 'delivered' || st === 'working') && (
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-[#58e1c3]" />
        )}
        {st === 'timeout_unknown' && <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-[#ffba64]" />}
        {st === 'failed' && <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-[#fca5a5]" />}
        {(st === 'confirmed_received' || st === 'completed') && (
          <Check className="h-3.5 w-3.5 shrink-0 text-[#6ee7a0]" />
        )}

        <span className="font-semibold">{dispatchLabel(st)}</span>

        {/* 5 阶段进度指示（正常流转时显示） */}
        {stepIdx >= 0 && (
          <div className="hidden items-center gap-1 text-[11.5px] sm:flex">
            {DISPATCH_STEPS.map((step, idx) => (
              <React.Fragment key={step.key}>
                {idx > 0 && <span className="text-[#4a5a66]">→</span>}
                <span
                  className={
                    idx === stepIdx
                      ? 'font-semibold text-[#58e1c3]'
                      : idx < stepIdx
                      ? 'text-[#83dc94]'
                      : 'text-[#5b6b78]'
                  }
                >
                  {step.label}
                </span>
              </React.Fragment>
            ))}
          </div>
        )}

        <span className="min-w-0 flex-1 truncate text-[12px] opacity-90" title={latestDispatch.status_detail}>
          · {latestDispatch.status_detail}
        </span>
      </div>
    )
  }

  return (
    <div className="ccr-workspace" data-testid="messages-reader-workspace">
      {/* 桌面端固定左栏 */}
      <aside className="ccr-aside ccr-aside-desktop" aria-label="会话列表">
        {renderSessionRail(false)}
      </aside>

      {/* 窄屏滑出抽屉 */}
      {drawerOpen && (
        <div
          className="fixed inset-0 z-40 flex bg-[#04090c]/75"
          onClick={() => setDrawerOpen(false)}
        >
          <div
            className="h-full w-[min(310px,86vw)] border-r border-[#283139] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            {renderSessionRail(true)}
          </div>
        </div>
      )}

      {/* 右栏：阅读主工作区 */}
      <section className="ccr-detail" data-testid="messages-reading-pane" aria-label="对话阅读区">
        {activeSession ? (
          <>
            {/* 头部：严格两行 */}
            <header className="ccr-topic">
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setDrawerOpen(true)}
                  className="ccr-txtbtn ccr-mobile-only"
                  aria-label="打开会话列表"
                >
                  <Menu className="h-3.5 w-3.5" /> 列表
                </button>

                <h1 className="ccr-mono min-w-0 truncate text-[19px] font-semibold tracking-tight text-[#eef4f8]">
                  {activeSession.project_name}
                </h1>

                <span
                  className={`ccr-provider ${
                    activeSession.provider === 'claude'
                      ? 'ccr-provider-claude'
                      : activeSession.provider === 'codex'
                      ? 'ccr-provider-codex'
                      : 'ccr-provider-agy'
                  }`}
                >
                  {activeSession.provider === 'claude'
                    ? 'Claude'
                    : activeSession.provider === 'codex'
                    ? 'Codex'
                    : 'Agy'}
                </span>

                <button
                  type="button"
                  onClick={() => onInspectSession(activeSession)}
                  title={`${liveStatusReason || activeSession.status_reason}（点击查看会话诊断，不会标为已读）`}
                  className={`ccr-tag ${activeStatusMeta.cls} cursor-pointer transition hover:brightness-125`}
                >
                  {activeStatusMeta.label}
                </button>

                {activeSession.is_unread ? (
                  <span className="ccr-tag ccr-tag-unread">未读</span>
                ) : (
                  <span className="ccr-tag ccr-tag-read">已读</span>
                )}

                {effectiveSendCap?.can_send && (
                  <span className="ccr-tag ccr-tag-replyable">可回复</span>
                )}

                <div className="ml-auto flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    disabled={!nextUnreadSession}
                    onClick={() => nextUnreadSession && switchToSession(nextUnreadSession.stable_key)}
                    className="ccr-txtbtn"
                    title={nextUnreadSession ? `跳到下一未读：${nextUnreadSession.project_name}` : '暂无其他未读会话'}
                  >
                    下一未读
                  </button>

                  <button
                    type="button"
                    onClick={handleConfirmRead}
                    className="ccr-txtbtn"
                    title="按当前视野底边可见位置确认已读 (M)"
                  >
                    <CheckCheck className="h-3.5 w-3.5" />
                    <span className="ccr-hide-sm">确认已读</span>
                  </button>

                  {/* 终端菜单：收起 SSH / tmux 复制命令与只读原因 */}
                  <div className="relative" ref={terminalMenuRef}>
                    <button
                      type="button"
                      onClick={() => setTerminalMenuOpen((v) => !v)}
                      aria-expanded={terminalMenuOpen}
                      className="ccr-txtbtn"
                    >
                      <Terminal className="h-3.5 w-3.5 text-[#58e1c3]" />
                      <span>终端</span>
                      <ChevronDown className="h-3 w-3 opacity-75" />
                    </button>

                    {terminalMenuOpen && (
                      <div className="absolute right-0 top-full z-30 mt-1.5 w-[min(420px,90vw)] rounded-lg border border-[#34424d] bg-[#131b22] p-3.5 text-[13px] shadow-2xl">
                        <div className="flex items-center justify-between gap-2 pb-2">
                          <span className="font-semibold text-[#e1e8ed]">
                            {activeSession.can_jump ? '进入原始终端（共享 tmux）' : '只读会话说明'}
                          </span>
                          <span
                            className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                              activeSession.can_jump
                                ? 'bg-[#183725] text-[#83dc94]'
                                : 'bg-[#232d35] text-[#9baab7]'
                            }`}
                          >
                            {activeSession.can_jump ? '可直达' : '只读'}
                          </span>
                        </div>

                        {!activeSession.can_jump && (
                          <div className="mb-2.5 rounded border border-[#3a454f] bg-[#0e141a] px-2.5 py-2 text-[12.5px] leading-relaxed text-[#b9c7d3]">
                            <div className="font-medium text-[#ffba64]">只读原因</div>
                            <div className="mt-0.5">{activeSession.jump_reason || activeSession.entry.note}</div>
                          </div>
                        )}

                        <div className="space-y-2">
                          <div className="rounded border border-[#283139] bg-[#0b1014] p-2">
                            <div className="mb-1 text-[11.5px] text-[#8495a5]">
                              {activeSession.can_jump ? 'PowerShell 直达命令' : '打开远程看板 (PowerShell)'}
                            </div>
                            <code className="ccr-mono block overflow-x-auto whitespace-nowrap text-[12px] text-[#58e1c3]">
                              {activeSession.entry.powershell_command}
                            </code>
                            <button
                              type="button"
                              onClick={async () => {
                                const ok = await copyTextSafe(activeSession.entry.powershell_command)
                                showToast(ok ? '已复制 PowerShell 命令（不会触发已读）' : '复制失败')
                                setTerminalMenuOpen(false)
                              }}
                              className="ccr-txtbtn mt-2 w-full"
                            >
                              <Copy className="h-3.5 w-3.5" />
                              {activeSession.can_jump ? '复制 PowerShell 进入命令' : '复制打开看板命令'}
                            </button>
                          </div>

                          {activeSession.entry.remote_command && (
                            <div className="rounded border border-[#283139] bg-[#0b1014] p-2">
                              <div className="mb-1 text-[11.5px] text-[#8495a5]">
                                {activeSession.can_jump ? '远端主机 tmux 命令' : '远端新建可共享会话命令'}
                              </div>
                              <code className="ccr-mono block overflow-x-auto whitespace-nowrap text-[12px] text-[#b9d7f5]">
                                {activeSession.entry.remote_command}
                              </code>
                              <button
                                type="button"
                                onClick={async () => {
                                  const ok = await copyTextSafe(activeSession.entry.remote_command)
                                  showToast(ok ? '已复制远端命令（不会触发已读）' : '复制失败')
                                  setTerminalMenuOpen(false)
                                }}
                                className="ccr-txtbtn mt-2 w-full"
                              >
                                <Copy className="h-3.5 w-3.5" /> 复制远端命令
                              </button>
                            </div>
                          )}
                        </div>

                        <div className="mt-2.5 flex items-center justify-between border-t border-[#283139] pt-2 text-[12px] text-[#8495a5]">
                          <span>{activeSession.can_jump ? '进入后按 F12 返回共享 DASH' : '仅复制命令，不接管原进程'}</span>
                          <button
                            type="button"
                            onClick={() => {
                              setTerminalMenuOpen(false)
                              onInspectSession(activeSession)
                            }}
                            className="inline-flex items-center gap-1 text-[#58e1c3] hover:underline"
                          >
                            <Info className="h-3.5 w-3.5" /> 查看诊断
                          </button>
                        </div>
                      </div>
                    )}
                  </div>

                  <button
                    type="button"
                    onClick={openBlankSkillExtract}
                    className="ccr-txtbtn ccr-hide-sm"
                    title="打开空白 Skill 提炼弹窗，粘贴自定义问答"
                  >
                    <Plus className="h-3.5 w-3.5" /> 粘贴问答
                  </button>
                </div>
              </div>

              {/* 第 2 行：Git 分支、短 ID、上下文与用量、只读快捷查因 */}
              <div className="ccr-mono mt-1.5 flex flex-wrap items-center gap-x-3.5 gap-y-1 text-[13px] text-[#9baab7]">
                <span className="inline-flex min-w-0 items-center gap-1 truncate">
                  <GitBranch className="h-3.5 w-3.5 shrink-0 text-[#7d8f9e]" />
                  <span className="truncate">{activeSession.git_branch || '无分支'}</span>
                </span>
                <span title={`完整 Session ID: ${activeSession.session_id}`}>
                  SID {activeSession.session_id.slice(0, 8)}
                </span>
                {activeSession.usage.context_tokens !== null && (
                  <span>上下文 {fmtTokens(activeSession.usage.context_tokens)}</span>
                )}
                <span className="ccr-hide-sm">
                  {fmtTokens(activeSession.usage.total_tokens)} tokens
                </span>
                {!activeSession.can_jump && (
                  <button
                    type="button"
                    onClick={() => setTerminalMenuOpen(true)}
                    className="text-[12.5px] text-[#9baab7] underline decoration-[#485764] underline-offset-2 hover:text-white"
                    title={activeSession.jump_reason}
                  >
                    只读 · 查看原因
                  </button>
                )}
                {streamDisconnected && (
                  <span className="text-[12px] text-[#ffba64]">· 实时流重连中…</span>
                )}
              </div>
            </header>

            {/* 对话阅读流 */}
            <div
              ref={scrollRef}
              onScroll={handleScroll}
              className="ccr-conversation"
              data-testid="messages-scroll-container"
            >
              <div className="ccr-stream">
                {loading && messages.length === 0 ? (
                  <div className="py-16 text-center text-[14px] text-[#8495a5]">
                    正在加载会话对话记录...
                  </div>
                ) : turns.length === 0 ? (
                  <div className="mx-auto my-12 max-w-md rounded-md border border-[#283139] bg-[#10151a] px-6 py-8 text-center">
                    <div className="text-[15px] font-medium text-[#dce5ec]">暂无可展示对话记录</div>
                    <p className="mt-2 text-[13.5px] leading-relaxed text-[#8c9da9]">
                      {activeSession.read_reason || '该会话刚启动或尚未产生可见问答（零 Token 记录）。'}
                    </p>
                  </div>
                ) : (
                  <>
                    {(hiddenTurnCount > 0 || hasMoreRemote) && (
                      <div className="ccr-history">
                        {showHistory && hasMoreRemote && (
                          <button
                            type="button"
                            disabled={loadingMore}
                            onClick={handleLoadOlderRemote}
                            className="inline-flex items-center gap-1.5 rounded px-2.5 py-1 text-[13px] text-[#58e1c3] hover:bg-[#17282b]"
                          >
                            <History className="h-3.5 w-3.5" />
                            {loadingMore ? '正在加载更早历史...' : '加载更早历史消息'}
                          </button>
                        )}
                        {hiddenTurnCount > 0 && (
                          <button
                            type="button"
                            onClick={toggleHistory}
                            className="inline-flex items-center gap-1.5 rounded px-2.5 py-1 text-[13px] text-[#9baab7] hover:bg-[#1a242c] hover:text-white"
                          >
                            <History className="h-3.5 w-3.5" />
                            {showHistory
                              ? '收起历史对话'
                              : `查看历史对话（还有 ${hiddenTurnCount} 轮）`}
                          </button>
                        )}
                      </div>
                    )}

                    {visibleTurns.map((turn) => (
                      <React.Fragment key={turn.turnKey}>
                        {turn.userMsg && (
                          <article
                            className="ccr-msg user"
                            data-msg-id={turn.userMsg.message_id}
                            data-msg-ordinal={turn.userMsg.ordinal}
                          >
                            <div className="ccr-author">
                              <User className="h-4 w-4 shrink-0" />
                              <span>你</span>
                              <time className="ml-auto text-[12.5px] font-normal text-[#8495a5]">
                                {fmtClock(turn.userMsg.timestamp_ms)}
                              </time>
                            </div>
                            <div className="ccr-bubble">{turn.userMsg.text}</div>
                          </article>
                        )}

                        {turn.assistantMsgs.map((msg) => {
                          const compositeId = `${msg.message_id}:${msg.ordinal}`
                          const noteKey = `${activeSession.provider}:${activeSession.session_id}:${msg.message_id}`
                          const isLatestAssistant = compositeId === latestAssistantId
                          const showRealWaitingGate = isLatestAssistant && liveStatus === 'waiting'
                          return (
                            <article
                              key={compositeId}
                              data-assistant-article="true"
                              data-msg-id={msg.message_id}
                              data-msg-ordinal={msg.ordinal}
                              className={`ccr-msg assistant ${
                                activeSession.provider === 'codex'
                                  ? 'is-codex'
                                  : activeSession.provider === 'agy'
                                  ? 'is-agy'
                                  : ''
                              }`}
                            >
                              <div className="ccr-author">
                                <Sparkles className="h-4 w-4 shrink-0" />
                                <span>
                                  {activeSession.provider === 'claude'
                                    ? 'Claude'
                                    : activeSession.provider === 'codex'
                                    ? 'Codex'
                                    : 'Agy'}
                                </span>
                                {msg.model && (
                                  <span className="text-[12px] font-normal text-[#778896]">
                                    {msg.model}
                                  </span>
                                )}
                                <time className="ml-auto text-[12.5px] font-normal text-[#8495a5]">
                                  {fmtClock(msg.timestamp_ms)}
                                </time>
                              </div>

                              <div className="ccr-answer">
                                <MarkdownView text={msg.text} variant="reader" />
                              </div>

                              <ReaderToolSummary tools={msg.tool_calls} />

                              {showRealWaitingGate && (
                                <div className="ccr-gate" role="status">
                                  <strong>
                                    <AlertTriangle className="mr-1 inline h-4 w-4 align-[-2px]" />
                                    待你确认
                                  </strong>
                                  <span>
                                    {liveStatusReason ||
                                      activeSession.status_reason ||
                                      '当前会话正在等待你在原终端确认或审批。'}
                                  </span>
                                </div>
                              )}

                              <div className="ccr-msg-end">
                                <span>{msg.is_complete ? '本轮已完成' : '回复生成中…'}</span>
                                <button
                                  type="button"
                                  data-extract-btn="true"
                                  onPointerDown={(e) => captureSelectionForMessage(e, noteKey)}
                                  onClick={() => openSkillExtractForMessage(turn, msg)}
                                  className="ccr-reader-act"
                                >
                                  <Sparkles className="h-3.5 w-3.5" /> 提炼 Skill
                                </button>
                              </div>
                            </article>
                          )
                        })}
                      </React.Fragment>
                    ))}

                    {liveStatus === 'working' && (
                      <p className="mt-2 pl-6 text-[13.5px] text-[#83dc94]">
                        {activeSession.provider === 'claude'
                          ? 'Claude'
                          : activeSession.provider === 'codex'
                          ? 'Codex'
                          : 'Agy'}{' '}
                        正在工作中…
                      </p>
                    )}
                  </>
                )}
              </div>
            </div>

            {newBelowCount > 0 && (
              <div className="ccr-newbar" role="status">
                <span>有 {newBelowCount} 条新消息，返回仍保留未读</span>
                <button type="button" onClick={scrollToBottom}>
                  <ArrowDown className="mr-1 inline h-3.5 w-3.5" />
                  查看新回复 (End)
                </button>
              </div>
            )}

            {/* 底部区域：真实回执状态条 + 快捷指令（仅填充）+ 安全发送 / 复制降级 */}
            <div className="ccr-write">
              {renderDispatchBar()}

              <div className="ccr-quick">
                <span className="ccr-hide-sm shrink-0 text-[12px] text-[#7f909f]">快捷指令</span>
                {QUICK_PROMPTS.map((qp) => (
                  <button
                    key={qp.label}
                    type="button"
                    data-quick-prompt={qp.label}
                    onClick={() => handleQuickPrompt(qp.text)}
                  >
                    {qp.label}
                  </button>
                ))}
              </div>

              <div className="ccr-writer">
                <span
                  className={`ccr-mono shrink-0 text-[14px] font-bold ${
                    canSendNow ? 'text-[#22c55e]' : 'text-[#58e1c3]'
                  }`}
                >
                  &gt;
                </span>
                <textarea
                  ref={writerRef}
                  rows={1}
                  maxLength={8000}
                  value={draft}
                  onChange={(e) => handleDraftChange(e.target.value)}
                  onCompositionStart={() => {
                    isComposingRef.current = true
                  }}
                  onCompositionEnd={() => {
                    window.setTimeout(() => {
                      isComposingRef.current = false
                    }, 0)
                  }}
                  onKeyDown={(e) => {
                    const nativeEv = e.nativeEvent as KeyboardEvent
                    const imeActive =
                      isComposingRef.current || nativeEv.isComposing || e.keyCode === 229
                    if (imeActive) return

                    if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
                      if (canSendNow) {
                        e.preventDefault()
                        handleSendMessage()
                      }
                      return
                    }
                    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                      e.preventDefault()
                      if (canSendNow) {
                        handleSendMessage()
                      } else {
                        handleCopyDraft()
                      }
                    }
                  }}
                  aria-label="输入会话指令"
                  placeholder={
                    canSendNow
                      ? `向 ${activeSession.project_name} (${activeSession.provider}) 原终端发送指令… Enter 发送，Shift+Enter 换行`
                      : `给 ${activeSession.project_name} 起草本地指令（当前不可直接发送，可复制后在原终端粘贴）…`
                  }
                />
                {draft && (
                  <button
                    type="button"
                    onClick={() => handleDraftChange('')}
                    aria-label="清空草稿"
                    className="rounded p-1 text-[#8495a5] hover:bg-[#1f2a33] hover:text-white"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}

                {canSendNow ? (
                  <>
                    <button
                      type="button"
                      disabled={!draft.trim()}
                      onClick={handleCopyDraft}
                      className="ccr-txtbtn"
                      title="仅复制到剪贴板，不发送"
                    >
                      <Copy className="h-3.5 w-3.5" />
                      <span className="ccr-hide-sm">复制</span>
                    </button>
                    <button
                      type="button"
                      data-testid="send-message-btn"
                      disabled={!draft.trim() || isSubmittingCurrent}
                      onClick={handleSendMessage}
                      className="ccr-send-btn"
                    >
                      {isSubmittingCurrent ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Send className="h-3.5 w-3.5" />
                      )}
                      {isSubmittingCurrent ? '提交中' : '发送'}
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    data-testid="copy-draft-btn"
                    disabled={!draft.trim()}
                    onClick={handleCopyDraft}
                    className="ccr-primary"
                  >
                    <Copy className="h-3.5 w-3.5" /> 复制指令
                  </button>
                )}
              </div>

              <div
                className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[12px]"
                data-testid="send-capability-note"
              >
                {canSendNow ? (
                  <>
                    <span className="truncate text-[#83dc94]">
                      已核验原托管终端 ({activeSession.terminal.tmux_pane}) · 可直接发送，通过原始日志确认接收
                    </span>
                    <span className="ccr-hide-sm ccr-mono shrink-0 text-[#8495a5]">
                      Enter 发送 · Shift+Enter 换行
                    </span>
                  </>
                ) : (
                  <>
                    <span className="min-w-0 flex-1 truncate text-[#ffba64]" title={effectiveSendCap?.reason}>
                      不可直接发送：
                      {streamDisconnected
                        ? '实时流已断开，网络恢复前禁止发送（已保留草稿与复制能力）'
                        : hasInflightDispatch
                        ? '上一条指令正在等待原始会话确认接收，请稍候'
                        : effectiveSendCap?.reason || '未确认可安全输入，降级为复制指令'}
                    </span>
                    <span className="ccr-hide-sm ccr-mono shrink-0 text-[#8495a5]">
                      Ctrl + Enter 复制
                    </span>
                  </>
                )}
              </div>
            </div>
          </>
        ) : (
          <div className="flex flex-1 items-center justify-center text-[14px] text-[#8495a5]">
            请从左侧选择一个会话开始阅读
          </div>
        )}

        {toastMsg && (
          <div
            role="status"
            className="pointer-events-none fixed bottom-14 left-1/2 z-50 max-w-[92vw] -translate-x-1/2 rounded-md border border-[#397369] bg-[#1a3332] px-4 py-2 text-[13.5px] text-[#c4ffef] shadow-xl"
          >
            <Check className="mr-1.5 inline h-3.5 w-3.5 text-[#58e1c3]" />
            {toastMsg}
          </div>
        )}
      </section>

      <SkillExtractModal request={extractReq} onClose={() => setExtractReq(null)} />
    </div>
  )
}
