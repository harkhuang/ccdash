import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowDown,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Folder,
  FolderInput,
  FolderOpen,
  FolderPlus,
  GitBranch,
  History,
  Loader2,
  Menu,
  MessageSquareText,
  PanelLeftClose,
  PanelLeftOpen,
  Pencil,
  Search,
  Send,
  Sparkles,
  Terminal,
  Trash2,
  User,
  Wrench,
  X,
} from 'lucide-react'
import {
  fetchMessages,
  fmtClock,
  fmtRelativeTime,
  fmtTokens,
  sendSessionMessage,
  takeoverSessionApi,
} from '../api'
import { getSessionDisplayName } from '../App'
import type {
  DispatchStatus,
  FolderItem,
  MessageDispatch,
  MessageItem,
  Project,
  RuntimeStatus,
  SendCapability,
  Session,
} from '../types'
import { LiveTerminal } from './LiveTerminal'
import { MarkdownView } from './MarkdownView'
import '../styles/reader.css'

interface Props {
  projects: Project[]
  folders: FolderItem[]
  sessions: Session[]
  selectedSessionKey: string | null
  onSelectSession: (key: string) => void
  onCreateFolder: (name: string, initialSession?: Session) => Promise<FolderItem | null>
  onUpdateFolder: (folderId: string, patch: { name?: string; collapsed?: boolean }) => Promise<void>
  onDeleteFolder: (folderId: string) => Promise<void>
  onRenameSession: (s: Session, customTitle: string) => Promise<void>
  onMoveSession: (s: Session, folderId: string | null) => Promise<void>
  onTrashSession: (s: Session) => Promise<void>
}

interface TurnGroup {
  turnKey: string
  turnIndex: number
  userMsg: MessageItem | null
  assistantMsgs: MessageItem[]
}

type SessionScopeFilter = 'all' | 'online' | 'unread'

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
  folders,
  sessions,
  selectedSessionKey,
  onSelectSession,
  onCreateFolder,
  onUpdateFolder,
  onDeleteFolder,
  onRenameSession,
  onMoveSession,
  onTrashSession,
}) => {
  // 筛选状态：全部 / 在线 / 未读 + 搜索 + 工程
  const [search, setSearch] = useState('')
  const [scopeFilter, setScopeFilter] = useState<SessionScopeFilter>('all')
  const [projectFilter, setProjectFilter] = useState<string>('ALL')
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [railCollapsed, setRailCollapsed] = useState(false)
  const [viewMode, setViewMode] = useState<'terminal' | 'reader'>('terminal')
  const [takenOverKeys, setTakenOverKeys] = useState<Record<string, boolean>>({})
  const [takingOverKey, setTakingOverKey] = useState<string | null>(null)

  // 文件夹与对话命名/拖拽管理状态
  const [creatingFolder, setCreatingFolder] = useState(false)
  const [newFolderName, setNewFolderName] = useState('')
  const [editingFolderId, setEditingFolderId] = useState<string | null>(null)
  const [editingFolderText, setEditingFolderText] = useState('')
  const [confirmDeleteFolderId, setConfirmDeleteFolderId] = useState<string | null>(null)
  const [editingSessionKey, setEditingSessionKey] = useState<string | null>(null)
  const [editingSessionText, setEditingSessionText] = useState('')
  const [editingHeaderTitle, setEditingHeaderTitle] = useState(false)
  const [headerTitleText, setHeaderTitleText] = useState('')
  const [moveMenuKey, setMoveMenuKey] = useState<string | null>(null)
  const [unfiledCollapsed, setUnfiledCollapsed] = useState(false)
  const [draggingSessionKey, setDraggingSessionKey] = useState<string | null>(null)
  const [dragOverTarget, setDragOverTarget] = useState<string | null>(null)

  const newFolderInputRef = useRef<HTMLInputElement | null>(null)
  const editFolderInputRef = useRef<HTMLInputElement | null>(null)
  const editSessionInputRef = useRef<HTMLInputElement | null>(null)
  const headerTitleInputRef = useRef<HTMLInputElement | null>(null)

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

  // 草稿、Toast
  const [draft, setDraft] = useState('')
  const [toastMsg, setToastMsg] = useState('')

  const scrollRef = useRef<HTMLDivElement | null>(null)
  const sidebarScrollRef = useRef<HTMLDivElement | null>(null)
  const writerRef = useRef<HTMLTextAreaElement | null>(null)
  const isAtBottomRef = useRef<boolean>(true)
  const messagesRef = useRef<MessageItem[]>([])
  const msgSigRef = useRef<string>('0')
  const prevCountRef = useRef<number>(0)
  const reqSeqRef = useRef<number>(0)
  const toastTimerRef = useRef<number | null>(null)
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

  const isStandaloneExternal = Boolean(
    activeSession &&
      activeSession.is_online &&
      !activeSession.can_jump &&
      !takenOverKeys[activeSession.stable_key]
  )

  useEffect(() => {
    if (activeSession?.can_jump && takenOverKeys[activeSession.stable_key]) {
      setTakenOverKeys((prev) => {
        const next = { ...prev }
        delete next[activeSession.stable_key]
        return next
      })
    }
  }, [activeSession?.stable_key, activeSession?.can_jump, takenOverKeys])

  // 切换会话时：默认打开 1:1 原生终端；若进程仍在旧独立终端独占运行，先展示文本记录并保留顶栏两个按钮与一键接管入口
  useEffect(() => {
    if (!activeSession) return
    if (activeSession.is_online && !activeSession.can_jump && !takenOverKeys[activeSession.stable_key]) {
      setViewMode('reader')
    } else {
      setViewMode('terminal')
    }
  }, [activeSession?.stable_key])

  const handleTakeoverToShared = useCallback(
    async (targetMode: 'terminal' | 'reader' = 'terminal') => {
      if (!activeSession || takingOverKey) return
      const sKey = activeSession.stable_key
      setTakingOverKey(sKey)
      try {
        await takeoverSessionApi(activeSession.provider, activeSession.session_id)
        setTakenOverKeys((prev) => ({ ...prev, [sKey]: true }))
        setViewMode(targetMode)
        showToast('已无缝接管为多端共享会话，网页与命令行均可实时同步交互')
      } catch (err) {
        showToast(err instanceof Error ? err.message : '接管失败')
      } finally {
        setTakingOverKey(null)
      }
    },
    [activeSession, takingOverKey, showToast]
  )

  const scopeCounts = useMemo(() => {
    let online = 0
    let unread = 0
    const visible = sessions.filter((s) => !s.is_unlinked)
    for (const s of visible) {
      if (s.is_online) online += 1
      if (s.is_unread) unread += 1
    }
    return { all: visible.length, online, unread }
  }, [sessions])

  const filteredSessions = useMemo(() => {
    const q = search.trim().toLowerCase()
    return sessions.filter((s) => {
      if (s.is_unlinked) return false
      if (projectFilter !== 'ALL' && s.project_key !== projectFilter) return false
      const isSelected = s.stable_key === activeSession?.stable_key
      if (scopeFilter === 'online' && !s.is_online) return false
      if (scopeFilter === 'unread' && !s.is_unread && !isSelected) return false
      if (q) {
        const disp = getSessionDisplayName(s)
        const hay = `${disp} ${s.project_name} ${s.git_branch || ''} ${s.title} ${s.latest_summary}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [sessions, projectFilter, scopeFilter, search, activeSession?.stable_key])

  const { folderBuckets, unfiledSessions } = useMemo(() => {
    const validIds = new Set(folders.map((f) => f.folder_id))
    const map = new Map<string, Session[]>()
    for (const f of folders) map.set(f.folder_id, [])
    const unfiled: Session[] = []
    for (const s of filteredSessions) {
      if (s.folder_id && validIds.has(s.folder_id)) {
        map.get(s.folder_id)!.push(s)
      } else {
        unfiled.push(s)
      }
    }
    return { folderBuckets: map, unfiledSessions: unfiled }
  }, [filteredSessions, folders])

  useEffect(() => {
    if (creatingFolder) {
      requestAnimationFrame(() => {
        newFolderInputRef.current?.focus()
        newFolderInputRef.current?.select()
      })
    }
  }, [creatingFolder])

  useEffect(() => {
    if (editingFolderId) {
      requestAnimationFrame(() => {
        editFolderInputRef.current?.focus()
        editFolderInputRef.current?.select()
      })
    }
  }, [editingFolderId])

  useEffect(() => {
    if (editingSessionKey) {
      requestAnimationFrame(() => {
        editSessionInputRef.current?.focus()
        editSessionInputRef.current?.select()
      })
    }
  }, [editingSessionKey])

  useEffect(() => {
    if (editingHeaderTitle) {
      requestAnimationFrame(() => {
        headerTitleInputRef.current?.focus()
        headerTitleInputRef.current?.select()
      })
    }
  }, [editingHeaderTitle])

  useEffect(() => {
    setEditingHeaderTitle(false)
  }, [activeSession?.stable_key])

  useEffect(() => {
    if (!moveMenuKey) return
    const close = () => setMoveMenuKey(null)
    window.addEventListener('click', close)
    return () => window.removeEventListener('click', close)
  }, [moveMenuKey])

  // 同步当前会话的本地草稿（严格按 provider + full_session_id 隔离）
  useEffect(() => {
    if (!activeSession) {
      setDraft('')
      return
    }
    setDraft(readDraft(activeSession.provider, activeSession.session_id))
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

  // 点击对话立即切换并标为已读（由 App.tsx selectSessionByKey 0ms 乐观清除未读）
  const switchToSession = useCallback(
    (targetKey: string) => {
      setDrawerOpen(false)
      onSelectSession(targetKey)
    },
    [onSelectSession]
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

    if (!activeSession || viewMode === 'terminal') {
      setLoading(false)
      if (activeSession) {
        setLiveStatus(activeSession.status)
        setLiveStatusReason(activeSession.status_reason || '')
      }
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
  }, [activeSession?.stable_key, viewMode])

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

  useEffect(() => {
    if (viewMode !== 'reader') return
    const onKey = (e: KeyboardEvent) => {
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
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [viewMode, scrollToBottom, hiddenTurnCount, toggleHistory])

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

  const latestAssistantId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i].role === 'assistant') return `${messages[i].message_id}:${messages[i].ordinal}`
    }
    return null
  }, [messages])

  const findSessionByKey = (key: string | null) =>
    key ? sessions.find((s) => s.stable_key === key) || null : null

  const submitCreateFolder = async () => {
    const name = newFolderName.trim()
    setCreatingFolder(false)
    setNewFolderName('')
    if (!name) return
    await onCreateFolder(name)
  }

  const submitRenameFolder = async (folderId: string) => {
    const clean = editingFolderText.trim()
    setEditingFolderId(null)
    if (!clean) return
    await onUpdateFolder(folderId, { name: clean })
  }

  const submitRenameSession = async (s: Session) => {
    const clean = editingSessionText.trim()
    setEditingSessionKey(null)
    await onRenameSession(s, clean)
  }

  const submitHeaderRename = async () => {
    setEditingHeaderTitle(false)
    if (!activeSession) return
    await onRenameSession(activeSession, headerTitleText.trim())
  }

  const handleDropToFolder = async (e: React.DragEvent, targetFolderId: string | null) => {
    e.preventDefault()
    e.stopPropagation()
    const key = e.dataTransfer.getData('text/ccdash-session-key') || draggingSessionKey
    setDragOverTarget(null)
    setDraggingSessionKey(null)
    const sess = findSessionByKey(key)
    if (!sess) return
    await onMoveSession(sess, targetFolderId)
  }

  const handleDropToNewFolder = async (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    const key = e.dataTransfer.getData('text/ccdash-session-key') || draggingSessionKey
    setDragOverTarget(null)
    setDraggingSessionKey(null)
    const sess = findSessionByKey(key)
    if (!sess) return
    const created = await onCreateFolder(`${sess.project_name} 分组`, sess)
    if (created) {
      setEditingFolderId(created.folder_id)
      setEditingFolderText(created.name)
    }
  }

  const renderRailSessionItem = (s: Session, indented = false) => {
    const isActive = activeSession?.stable_key === s.stable_key
    const st = STATUS_META[s.status] ?? STATUS_META.unknown
    const showStatusTag = st.prominent || s.status === 'idle' || s.status === 'closed'
    const isEditing = editingSessionKey === s.stable_key
    const isDragging = draggingSessionKey === s.stable_key
    const dispName = getSessionDisplayName(s)

    return (
      <div
        key={s.stable_key}
        data-session-key={s.stable_key}
        draggable={!isEditing}
        onDragStart={(e) => {
          if (isEditing) {
            e.preventDefault()
            return
          }
          setDraggingSessionKey(s.stable_key)
          e.dataTransfer.effectAllowed = 'move'
          e.dataTransfer.setData('text/ccdash-session-key', s.stable_key)
        }}
        onDragEnd={() => {
          setDraggingSessionKey(null)
          setDragOverTarget(null)
        }}
        onClick={() => {
          if (!isEditing) switchToSession(s.stable_key)
        }}
        className={`ccr-session group relative cursor-pointer ${isActive ? 'is-active' : ''} ${
          indented ? '!pl-7' : ''
        } ${isDragging ? 'opacity-45' : ''}`}
      >
        <div className="flex items-center gap-1.5">
          {isEditing ? (
            <div
              className="flex min-w-0 flex-1 items-center gap-1"
              onClick={(e) => e.stopPropagation()}
            >
              <input
                ref={editSessionInputRef}
                value={editingSessionText}
                onChange={(e) => setEditingSessionText(e.target.value)}
                onBlur={() => submitRenameSession(s)}
                onKeyDown={(e) => {
                  if ((e.nativeEvent as KeyboardEvent).isComposing) return
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    submitRenameSession(s)
                  } else if (e.key === 'Escape') {
                    e.preventDefault()
                    setEditingSessionKey(null)
                  }
                }}
                placeholder="输入对话名称..."
                className="min-w-0 flex-1 rounded border border-[#58e1c3] bg-[#080c10] px-1.5 py-0.5 text-[12.5px] text-white focus:outline-none"
              />
              <button
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => submitRenameSession(s)}
                className="rounded p-0.5 text-[#58e1c3] hover:bg-[#1a2c2e]"
              >
                <Check className="h-3.5 w-3.5" />
              </button>
            </div>
          ) : (
            <>
              <strong
                onDoubleClick={(e) => {
                  e.stopPropagation()
                  setEditingSessionKey(s.stable_key)
                  setEditingSessionText(s.custom_title || dispName)
                }}
                title="双击重命名对话；按住拖拽可移入文件夹"
                className="ccr-proj-name min-w-0 flex-1 truncate text-[13.5px] font-semibold text-[#e5edf3]"
              >
                {dispName}
              </strong>

              <div
                className="flex shrink-0 items-center gap-0.5 opacity-0 transition group-hover:opacity-100"
                onClick={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  onClick={() => {
                    setEditingSessionKey(s.stable_key)
                    setEditingSessionText(s.custom_title || dispName)
                  }}
                  className="rounded p-1 text-[#8fa1b0] hover:bg-[#1f2c36] hover:text-white"
                  title="重命名对话"
                >
                  <Pencil className="h-3 w-3" />
                </button>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    setMoveMenuKey((cur) => (cur === s.stable_key ? null : s.stable_key))
                  }}
                  className="rounded p-1 text-[#8fa1b0] hover:bg-[#1f2c36] hover:text-white"
                  title="移动到文件夹"
                >
                  <FolderInput className="h-3 w-3" />
                </button>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    onTrashSession(s)
                  }}
                  className="rounded p-1 text-[#8fa1b0] hover:bg-rose-950/60 hover:text-rose-300"
                  title="移入回收站"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </div>
            </>
          )}
        </div>

        {/* 快捷移动到文件夹浮层 */}
        {moveMenuKey === s.stable_key && (
          <div
            onClick={(e) => e.stopPropagation()}
            className="absolute right-2 top-8 z-30 w-44 rounded-md border border-[#34424d] bg-[#131b22] p-1 text-[12px] shadow-2xl"
          >
            {folders.map((f) => (
              <button
                key={f.folder_id}
                type="button"
                onClick={() => {
                  setMoveMenuKey(null)
                  onMoveSession(s, f.folder_id)
                }}
                className={`flex w-full items-center gap-1.5 rounded px-2 py-1 text-left hover:bg-[#202c34] ${
                  s.folder_id === f.folder_id ? 'text-[#58e1c3]' : 'text-[#d4e0ea]'
                }`}
              >
                <Folder className="h-3 w-3 shrink-0 text-amber-400" />
                <span className="truncate">{f.name}</span>
              </button>
            ))}
            <button
              type="button"
              onClick={async () => {
                setMoveMenuKey(null)
                const created = await onCreateFolder(`${s.project_name} 分组`, s)
                if (created) {
                  setEditingFolderId(created.folder_id)
                  setEditingFolderText(created.name)
                }
              }}
              className="flex w-full items-center gap-1.5 rounded px-2 py-1 text-left text-[#58e1c3] hover:bg-[#202c34]"
            >
              <FolderPlus className="h-3 w-3 shrink-0" />
              <span>新建文件夹并移入</span>
            </button>
            {s.folder_id && (
              <button
                type="button"
                onClick={() => {
                  setMoveMenuKey(null)
                  onMoveSession(s, null)
                }}
                className="mt-0.5 flex w-full items-center gap-1.5 border-t border-[#283139] px-2 py-1 text-left text-[#9baab7] hover:bg-[#202c34] hover:text-white"
              >
                <X className="h-3 w-3 shrink-0" />
                <span>移出文件夹</span>
              </button>
            )}
          </div>
        )}

        <div className="mt-1 flex items-center gap-1.5 text-[11.5px] text-[#7f909f]">
          {s.is_unread && <span className="ccr-tag ccr-tag-unread">新回复</span>}
          {showStatusTag && <span className={`ccr-tag ${st.cls}`}>{st.label}</span>}
          <span className="ccr-mono truncate text-[11px]">{s.project_name}</span>
          <time className="ccr-mono ml-auto shrink-0 text-[11px]">
            {fmtRelativeTime(s.last_activity_ms)}
          </time>
        </div>

        <p className="mt-1 truncate text-[12px] leading-snug text-[#94a6b5]">
          {s.latest_summary || s.title}
        </p>
      </div>
    )
  }

  const renderSessionRail = (inDrawer: boolean) => (
    <div className="flex h-full min-h-0 flex-col bg-[#10151a]">
      <div className="space-y-2 border-b border-[#283139] px-3 py-2.5">
        <div className="flex items-center gap-1.5">
          <b className="text-[13px] font-semibold text-[#dce6ee]">对话分组</b>
          <span className="ccr-mono text-[12px] text-[#7d8f9f]">{filteredSessions.length}</span>
          <button
            type="button"
            onClick={() => {
              setCreatingFolder(true)
              setNewFolderName('新建文件夹')
            }}
            className="ml-auto inline-flex items-center gap-1 rounded border border-[#2d4843] bg-[#132926] px-2 py-0.5 text-[11.5px] font-medium text-[#58e1c3] transition hover:bg-[#193834]"
            title="新建文件夹分组"
          >
            <FolderPlus className="h-3.5 w-3.5" />
            <span>新建文件夹</span>
          </button>
          {inDrawer && (
            <button
              type="button"
              onClick={() => setDrawerOpen(false)}
              aria-label="关闭会话列表"
              className="rounded p-1 text-[#9baab7] hover:bg-[#202c34] hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>

        {creatingFolder && (
          <div className="flex items-center gap-1 rounded border border-[#58e1c3]/60 bg-[#0b1216] p-1.5">
            <input
              ref={newFolderInputRef}
              value={newFolderName}
              onChange={(e) => setNewFolderName(e.target.value)}
              onKeyDown={(e) => {
                if ((e.nativeEvent as KeyboardEvent).isComposing) return
                if (e.key === 'Enter') {
                  e.preventDefault()
                  submitCreateFolder()
                } else if (e.key === 'Escape') {
                  e.preventDefault()
                  setCreatingFolder(false)
                  setNewFolderName('')
                }
              }}
              placeholder="文件夹名称..."
              className="min-w-0 flex-1 bg-transparent px-1.5 py-0.5 text-[12px] text-white focus:outline-none"
            />
            <button
              type="button"
              onClick={submitCreateFolder}
              className="rounded bg-[#58e1c3] px-2 py-0.5 text-[11px] font-bold text-[#071312]"
            >
              创建
            </button>
            <button
              type="button"
              onClick={() => {
                setCreatingFolder(false)
                setNewFolderName('')
              }}
              className="rounded p-0.5 text-[#8495a5] hover:text-white"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* 三档简洁筛选：全部 / 在线 / 未读 */}
        <div className="grid grid-cols-3 gap-1 text-[11.5px]" role="group" aria-label="会话范围筛选">
          {(
            [
              { id: 'all', label: '全部', count: scopeCounts.all, activeCls: 'border-[#58e1c3] bg-[#14302f] text-[#58e1c3]' },
              { id: 'online', label: '在线', count: scopeCounts.online, activeCls: 'border-[#60a5fa] bg-[#142538] text-[#93c5fd]' },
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
            placeholder="搜索对话名或内容..."
            aria-label="搜索会话"
            className="w-full rounded-[5px] border border-[#2c3842] bg-[#0b1015] py-1.5 pl-8 pr-2.5 text-[12.5px] text-[#e1e8ed] placeholder-[#738494] focus:border-[#58e1c3] focus:outline-none"
          />
        </div>

        <div className="flex items-center gap-1.5">
          <select
            value={projectFilter}
            onChange={(e) => setProjectFilter(e.target.value)}
            aria-label="按工程筛选"
            className="min-w-0 flex-1 truncate rounded-[5px] border border-[#2c3842] bg-[#0b1015] px-2 py-1 text-[12px] text-[#c7d4df] focus:border-[#58e1c3] focus:outline-none"
          >
            <option value="ALL">全部工程 ({projects.length})</option>
            {projects.map((p) => (
              <option key={p.project_key} value={p.project_key}>
                {p.name} ({p.total_sessions})
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* 文件夹树 + 未分组对话列表 */}
      <div ref={inDrawer ? undefined : sidebarScrollRef} className="flex-1 overflow-y-auto">
        {/* 拖拽对话时浮现的新建文件夹投放框 */}
        {draggingSessionKey && (
          <div
            onDragOver={(e) => {
              e.preventDefault()
              e.dataTransfer.dropEffect = 'move'
              if (dragOverTarget !== '__new__') setDragOverTarget('__new__')
            }}
            onDragLeave={(e) => {
              if (e.currentTarget.contains(e.relatedTarget as Node | null)) return
              if (dragOverTarget === '__new__') setDragOverTarget(null)
            }}
            onDrop={handleDropToNewFolder}
            className={`mx-2.5 my-2 flex items-center justify-center gap-1.5 rounded border border-dashed py-2 text-[12px] transition ${
              dragOverTarget === '__new__'
                ? 'border-[#58e1c3] bg-[#14302f] text-[#58e1c3]'
                : 'border-[#33414d] bg-[#0c1116] text-[#8fa1b0]'
            }`}
          >
            <FolderPlus className="h-3.5 w-3.5" />
            <span>拖到此处新建文件夹</span>
          </div>
        )}

        {/* 各个文件夹节点 */}
        {folders.map((folder) => {
          const items = folderBuckets.get(folder.folder_id) || []
          const isOver = dragOverTarget === folder.folder_id
          const isEditingFolder = editingFolderId === folder.folder_id
          const isCollapsed = folder.collapsed && !search.trim()
          const hasUnread = items.some((s) => s.is_unread)
          const hasOnline = items.some((s) => s.is_online)

          return (
            <div
              key={folder.folder_id}
              onDragOver={(e) => {
                e.preventDefault()
                e.dataTransfer.dropEffect = 'move'
                if (dragOverTarget !== folder.folder_id) setDragOverTarget(folder.folder_id)
              }}
              onDragLeave={(e) => {
                if (e.currentTarget.contains(e.relatedTarget as Node | null)) return
                if (dragOverTarget === folder.folder_id) setDragOverTarget(null)
              }}
              onDrop={(e) => handleDropToFolder(e, folder.folder_id)}
              className={`border-b border-[#222b33] transition ${
                isOver ? 'bg-[#132c29] ring-1 ring-inset ring-[#58e1c3]' : ''
              }`}
            >
              <div
                onClick={() => {
                  if (!isEditingFolder) {
                    onUpdateFolder(folder.folder_id, { collapsed: !folder.collapsed })
                  }
                }}
                className="group flex cursor-pointer items-center gap-1.5 bg-[#131a21] px-3 py-2 hover:bg-[#18212a]"
              >
                {isCollapsed ? (
                  <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[#8495a5]" />
                ) : (
                  <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[#8495a5]" />
                )}
                {isCollapsed && !isOver ? (
                  <Folder className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                ) : (
                  <FolderOpen className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                )}

                {isEditingFolder ? (
                  <div
                    className="flex min-w-0 flex-1 items-center gap-1"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <input
                      ref={editFolderInputRef}
                      value={editingFolderText}
                      onChange={(e) => setEditingFolderText(e.target.value)}
                      onBlur={() => submitRenameFolder(folder.folder_id)}
                      onKeyDown={(e) => {
                        if ((e.nativeEvent as KeyboardEvent).isComposing) return
                        if (e.key === 'Enter') {
                          e.preventDefault()
                          submitRenameFolder(folder.folder_id)
                        } else if (e.key === 'Escape') {
                          e.preventDefault()
                          setEditingFolderId(null)
                        }
                      }}
                      className="min-w-0 flex-1 rounded border border-[#58e1c3] bg-[#090d11] px-1.5 py-0.5 text-[12px] text-white focus:outline-none"
                    />
                  </div>
                ) : (
                  <span
                    onDoubleClick={(e) => {
                      e.stopPropagation()
                      setEditingFolderId(folder.folder_id)
                      setEditingFolderText(folder.name)
                    }}
                    title="双击重命名文件夹"
                    className="min-w-0 flex-1 truncate text-[12.5px] font-semibold text-[#e1e9f0]"
                  >
                    {folder.name}
                  </span>
                )}

                {hasOnline && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-400" title="内有在线对话" />}
                {hasUnread && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-orange-400" title="内有新回复" />}
                <span className="ccr-mono text-[11px] text-[#7f909f]">{items.length}</span>

                {!isEditingFolder && (
                  <div
                    className="flex items-center gap-0.5 opacity-0 transition group-hover:opacity-100"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <button
                      type="button"
                      onClick={() => {
                        setEditingFolderId(folder.folder_id)
                        setEditingFolderText(folder.name)
                      }}
                      className="rounded p-0.5 text-[#8495a5] hover:text-white"
                      title="重命名文件夹"
                    >
                      <Pencil className="h-3 w-3" />
                    </button>
                    {confirmDeleteFolderId === folder.folder_id ? (
                      <button
                        type="button"
                        onClick={() => {
                          setConfirmDeleteFolderId(null)
                          onDeleteFolder(folder.folder_id)
                        }}
                        className="rounded bg-rose-500/30 px-1.5 py-0.5 text-[10.5px] text-rose-200"
                      >
                        确认?
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteFolderId(folder.folder_id)}
                        className="rounded p-0.5 text-[#8495a5] hover:text-rose-300"
                        title="删除文件夹"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                )}
              </div>

              {!isCollapsed && (
                <div>
                  {items.length === 0 ? (
                    <div className="px-6 py-2.5 text-[11.5px] text-[#6d7f8e]">
                      拖拽对话到此文件夹
                    </div>
                  ) : (
                    items.map((s) => renderRailSessionItem(s, true))
                  )}
                </div>
              )}
            </div>
          )
        })}

        {/* 未分组区域 */}
        <div
          onDragOver={(e) => {
            e.preventDefault()
            e.dataTransfer.dropEffect = 'move'
            if (dragOverTarget !== '__unfiled__') setDragOverTarget('__unfiled__')
          }}
          onDragLeave={(e) => {
            if (e.currentTarget.contains(e.relatedTarget as Node | null)) return
            if (dragOverTarget === '__unfiled__') setDragOverTarget(null)
          }}
          onDrop={(e) => handleDropToFolder(e, null)}
          className={dragOverTarget === '__unfiled__' ? 'bg-[#112230] ring-1 ring-inset ring-sky-400' : ''}
        >
          {folders.length > 0 && (
            <div
              onClick={() => setUnfiledCollapsed((v) => !v)}
              className="flex cursor-pointer items-center gap-1.5 border-b border-[#222b33] bg-[#0d1217] px-3 py-1.5 text-[11.5px] text-[#8fa1b0]"
            >
              {unfiledCollapsed ? (
                <ChevronRight className="h-3.5 w-3.5" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5" />
              )}
              <span className="font-medium">未分组对话</span>
              <span className="ccr-mono ml-auto text-[11px]">{unfiledSessions.length}</span>
            </div>
          )}

          {!unfiledCollapsed &&
            (filteredSessions.length === 0 ? (
              <div className="px-4 py-10 text-center text-[13px] text-[#8495a5]">
                没有符合条件的对话
                {(search || scopeFilter !== 'all' || projectFilter !== 'ALL') && (
                  <div className="mt-2">
                    <button
                      type="button"
                      onClick={() => {
                        setSearch('')
                        setScopeFilter('all')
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
              unfiledSessions.slice(0, 150).map((s) => renderRailSessionItem(s, false))
            ))}
        </div>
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
      {/* 桌面端可收起会话列表侧栏（最左侧全局导航栏始终在 App.tsx 固定保留） */}
      {!railCollapsed && (
        <aside className="ccr-aside ccr-aside-desktop" aria-label="会话列表">
          {renderSessionRail(false)}
        </aside>
      )}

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

      {/* 右栏：原生同步终端 / 对话阅读主工作区 */}
      <section className="ccr-detail" data-testid="messages-reading-pane" aria-label="Claude 会话主工作区">
        {activeSession ? (
          <>
            {/* 紧凑单行顶栏：把最大视口空间留给原生 Claude 终端 */}
            <header className="flex flex-wrap items-center gap-2 border-b border-[#252f38] bg-[#10161c] px-3.5 py-2">
              <button
                type="button"
                onClick={() => setDrawerOpen(true)}
                className="ccr-txtbtn ccr-mobile-only"
                aria-label="打开会话列表"
              >
                <Menu className="h-3.5 w-3.5" /> 列表
              </button>

              <button
                type="button"
                onClick={() => setRailCollapsed((v) => !v)}
                className="hidden rounded p-1 text-[#8fa1b0] hover:bg-[#1c2630] hover:text-white md:inline-flex"
                title={railCollapsed ? '展开会话切换栏' : '收起会话切换栏，放大终端宽度'}
              >
                {railCollapsed ? (
                  <PanelLeftOpen className="h-4 w-4" />
                ) : (
                  <PanelLeftClose className="h-4 w-4" />
                )}
              </button>

              {editingHeaderTitle ? (
                <div className="flex items-center gap-1.5">
                  <input
                    ref={headerTitleInputRef}
                    value={headerTitleText}
                    onChange={(e) => setHeaderTitleText(e.target.value)}
                    onBlur={submitHeaderRename}
                    onKeyDown={(e) => {
                      if ((e.nativeEvent as KeyboardEvent).isComposing) return
                      if (e.key === 'Enter') {
                        e.preventDefault()
                        submitHeaderRename()
                      } else if (e.key === 'Escape') {
                        e.preventDefault()
                        setEditingHeaderTitle(false)
                      }
                    }}
                    placeholder="输入此对话的名称..."
                    className="w-60 rounded border border-[#58e1c3] bg-[#080d12] px-2 py-0.5 text-[14px] font-semibold text-white focus:outline-none"
                  />
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setHeaderTitleText(
                      activeSession.custom_title || getSessionDisplayName(activeSession)
                    )
                    setEditingHeaderTitle(true)
                  }}
                  title="点击重命名当前对话"
                  className="group inline-flex min-w-0 max-w-[340px] items-center gap-1.5 rounded px-1.5 py-0.5 text-left transition hover:bg-[#1a242e]"
                >
                  <h1 className="truncate text-[14.5px] font-semibold tracking-tight text-[#eef4f8]">
                    {getSessionDisplayName(activeSession)}
                  </h1>
                  <Pencil className="h-3 w-3 shrink-0 text-[#6e8294] opacity-70 group-hover:text-[#58e1c3] group-hover:opacity-100" />
                </button>
              )}

              {activeSession.folder_id && (() => {
                const fld = folders.find((f) => f.folder_id === activeSession.folder_id)
                return fld ? (
                  <span className="hidden items-center gap-1 rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-300 sm:inline-flex">
                    <Folder className="h-3 w-3" />
                    {fld.name}
                  </span>
                ) : null
              })()}

              <span className="ccr-mono hidden items-center gap-1 truncate text-[12px] text-[#8ba0b0] md:inline-flex">
                <span>{activeSession.project_name}</span>
                {activeSession.git_branch && (
                  <>
                    <span>·</span>
                    <GitBranch className="h-3 w-3 shrink-0" />
                    <span className="truncate">{activeSession.git_branch}</span>
                  </>
                )}
              </span>

              <span className={`ccr-tag ${activeStatusMeta.cls}`}>
                {activeStatusMeta.label}
              </span>

              <span className="ccr-mono hidden text-[12px] text-[#7c90a0] lg:inline">
                {fmtTokens(activeSession.usage.total_tokens)}
              </span>

              <div className="ml-auto flex flex-wrap items-center gap-1.5">
                <div className="inline-flex overflow-hidden rounded-md border border-[#2d3a46] bg-[#0b1015] text-[12px]">
                  <button
                    type="button"
                    data-testid="tab-live-terminal"
                    onClick={() => setViewMode('terminal')}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 font-medium transition ${
                      viewMode === 'terminal'
                        ? 'bg-emerald-500/20 text-emerald-300'
                        : 'text-[#8fa1b0] hover:text-white'
                    }`}
                  >
                    <Terminal className="h-3.5 w-3.5" />
                    <span>对话终端</span>
                  </button>
                  <button
                    type="button"
                    data-testid="tab-reader"
                    onClick={() => setViewMode('reader')}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 font-medium transition ${
                      viewMode === 'reader'
                        ? 'bg-[#193033] text-[#58e1c3]'
                        : 'text-[#8fa1b0] hover:text-white'
                    }`}
                  >
                    <MessageSquareText className="h-3.5 w-3.5" />
                    <span>文本记录</span>
                  </button>
                </div>
              </div>
            </header>

            {viewMode === 'terminal' ? (
              isStandaloneExternal ? (
                <div className="flex min-h-0 flex-1 items-center justify-center bg-[#0b0f14] p-6">
                  <div className="max-w-md rounded-xl border border-slate-800 bg-[#10161f] p-6 text-center shadow-xl">
                    <div className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
                      <Terminal className="h-5 w-5" />
                    </div>
                    <h2 className="text-[15px] font-semibold text-white">
                      该对话正在旧独立终端窗口中运行
                    </h2>
                    <p className="mt-2 text-[13px] leading-relaxed text-slate-400">
                      此会话是在安装 CCDash 之前启动的独立进程，尚未接入多端共享通道。点击下方按钮即可结束旧窗口独立进程，并在原目录自动恢复为 1:1 双向同步原生终端（完整保留上下文）。
                    </p>
                    <div className="mt-5 flex items-center justify-center gap-2.5">
                      <button
                        type="button"
                        disabled={takingOverKey === activeSession.stable_key}
                        onClick={() => handleTakeoverToShared('terminal')}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-[13px] font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
                      >
                        {takingOverKey === activeSession.stable_key ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Terminal className="h-4 w-4" />
                        )}
                        <span>
                          {takingOverKey === activeSession.stable_key
                            ? '正在接管会话…'
                            : '一键接管并打开对话终端'}
                        </span>
                      </button>
                      <button
                        type="button"
                        onClick={() => setViewMode('reader')}
                        className="rounded-lg border border-slate-700 px-3.5 py-2 text-[13px] text-slate-300 transition hover:bg-slate-800"
                      >
                        仅看文本记录
                      </button>
                    </div>
                  </div>
                </div>
              ) : (
                <LiveTerminal
                  key={activeSession.stable_key}
                  session={activeSession}
                  onFallbackToReader={() => setViewMode('reader')}
                />
              )
            ) : (
              <>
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
                          const isLatestAssistant = compositeId === latestAssistantId
                          const showRealWaitingGate = isLatestAssistant && liveStatus === 'waiting'
                          return (
                            <article
                              key={compositeId}
                              data-assistant-article="true"
                              data-msg-id={msg.message_id}
                              data-msg-ordinal={msg.ordinal}
                              className="ccr-msg assistant"
                            >
                              <div className="ccr-author">
                                <Sparkles className="h-4 w-4 shrink-0" />
                                <span>Claude</span>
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
                              </div>
                            </article>
                          )
                        })}
                      </React.Fragment>
                    ))}

                    {liveStatus === 'working' && (
                      <p className="mt-2 pl-6 text-[13.5px] text-[#83dc94]">
                        Claude 正在工作中…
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
                      ? `向 ${activeSession.project_name} 发送消息… Enter 发送，Shift+Enter 换行`
                      : `输入消息内容…`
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
                  <div className="flex items-center gap-1.5">
                    {isStandaloneExternal && (
                      <button
                        type="button"
                        disabled={takingOverKey === activeSession.stable_key}
                        onClick={() => handleTakeoverToShared('terminal')}
                        className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2.5 py-1.5 text-[12.5px] font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
                        title="结束旧独立终端进程并转为网页与终端双向同步"
                      >
                        {takingOverKey === activeSession.stable_key ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Terminal className="h-3.5 w-3.5" />
                        )}
                        <span>一键接管交互</span>
                      </button>
                    )}
                    <button
                      type="button"
                      data-testid="copy-draft-btn"
                      disabled={!draft.trim()}
                      onClick={handleCopyDraft}
                      className="ccr-primary"
                    >
                      <Copy className="h-3.5 w-3.5" /> 复制指令
                    </button>
                  </div>
                )}
              </div>

              {canSendNow && (
                <div className="mt-1 flex items-center justify-end text-[11.5px] text-[#8495a5]">
                  <span className="ccr-mono">Enter 发送 · Shift+Enter 换行</span>
                </div>
              )}
            </div>
              </>
            )}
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
    </div>
  )
}
