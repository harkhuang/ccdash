import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowRight,
  Check,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderInput,
  FolderOpen,
  FolderPlus,
  GripVertical,
  Pencil,
  RotateCcw,
  Search,
  Trash2,
  X,
} from 'lucide-react'
import { fmtRelativeTime, fmtTokens } from '../api'
import { getSessionDisplayName } from '../App'
import type { FolderItem, Session } from '../types'
import { StatusBadge, UnreadBadge } from './StatusBadge'

interface Props {
  sessions: Session[]
  trashedSessions: Session[]
  folders: FolderItem[]
  onOpenMessages: (s: Session) => void
  onCreateFolder: (name: string, initialSession?: Session) => Promise<FolderItem | null>
  onUpdateFolder: (folderId: string, patch: { name?: string; collapsed?: boolean }) => Promise<void>
  onDeleteFolder: (folderId: string) => Promise<void>
  onRenameSession: (s: Session, customTitle: string) => Promise<void>
  onMoveSession: (s: Session, folderId: string | null) => Promise<void>
  onTrashSession: (s: Session) => Promise<void>
  onRestoreSession: (s: Session) => Promise<void>
  onDeleteSessionPermanently: (s: Session) => Promise<void>
  onEmptyTrash: () => Promise<void>
}

export const SessionsPage: React.FC<Props> = ({
  sessions,
  trashedSessions,
  folders,
  onOpenMessages,
  onCreateFolder,
  onUpdateFolder,
  onDeleteFolder,
  onRenameSession,
  onMoveSession,
  onTrashSession,
  onRestoreSession,
  onDeleteSessionPermanently,
  onEmptyTrash,
}) => {
  const [query, setQuery] = useState('')
  const [onlyOnline, setOnlyOnline] = useState(false)
  const [onlyUnread, setOnlyUnread] = useState(false)
  const [sortBy, setSortBy] = useState<'default' | 'tokens' | 'recent'>('default')
  const [showTrash, setShowTrash] = useState(false)
  const [confirmPurgeKey, setConfirmPurgeKey] = useState<string | null>(null)
  const [confirmEmptyTrash, setConfirmEmptyTrash] = useState(false)

  // 新建与重命名状态
  const [creatingFolder, setCreatingFolder] = useState(false)
  const [newFolderName, setNewFolderName] = useState('')
  const [editingFolderId, setEditingFolderId] = useState<string | null>(null)
  const [editingFolderText, setEditingFolderText] = useState('')
  const [confirmDeleteFolderId, setConfirmDeleteFolderId] = useState<string | null>(null)

  const [editingSessionKey, setEditingSessionKey] = useState<string | null>(null)
  const [editingSessionText, setEditingSessionText] = useState('')
  const [moveMenuKey, setMoveMenuKey] = useState<string | null>(null)
  const [unfiledCollapsed, setUnfiledCollapsed] = useState(false)

  // 原生拖拽状态
  const [draggingSessionKey, setDraggingSessionKey] = useState<string | null>(null)
  const [dragOverTarget, setDragOverTarget] = useState<string | null>(null) // folder_id | '__unfiled__' | '__new__'

  const newFolderInputRef = useRef<HTMLInputElement | null>(null)
  const editFolderInputRef = useRef<HTMLInputElement | null>(null)
  const editSessionInputRef = useRef<HTMLInputElement | null>(null)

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
    if (!moveMenuKey) return
    const close = () => setMoveMenuKey(null)
    window.addEventListener('click', close)
    return () => window.removeEventListener('click', close)
  }, [moveMenuKey])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = sessions.filter((s) => {
      if (s.is_unlinked) return false
      if (onlyOnline && !s.is_online) return false
      if (onlyUnread && !s.is_unread) return false
      if (q) {
        const name = getSessionDisplayName(s)
        const hay = `${name} ${s.project_name} ${s.cwd} ${s.title} ${s.latest_summary} ${s.git_branch || ''} ${s.model || ''}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    if (sortBy === 'tokens') {
      return [...list].sort((a, b) => (b.usage.total_tokens || 0) - (a.usage.total_tokens || 0))
    }
    if (sortBy === 'recent') {
      return [...list].sort((a, b) => b.last_activity_ms - a.last_activity_ms)
    }
    return list
  }, [sessions, query, onlyOnline, onlyUnread, sortBy])

  const { folderBuckets, unfiledSessions } = useMemo(() => {
    const validIds = new Set(folders.map((f) => f.folder_id))
    const map = new Map<string, Session[]>()
    for (const f of folders) map.set(f.folder_id, [])
    const unfiled: Session[] = []
    for (const s of filtered) {
      if (s.folder_id && validIds.has(s.folder_id)) {
        map.get(s.folder_id)!.push(s)
      } else {
        unfiled.push(s)
      }
    }
    return { folderBuckets: map, unfiledSessions: unfiled }
  }, [filtered, folders])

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
    const defaultName = `${sess.project_name} 分组`
    const created = await onCreateFolder(defaultName, sess)
    if (created) {
      setEditingFolderId(created.folder_id)
      setEditingFolderText(created.name)
    }
  }

  const renderSessionRow = (s: Session) => {
    const isEditing = editingSessionKey === s.stable_key
    const isDragging = draggingSessionKey === s.stable_key
    const dispName = getSessionDisplayName(s)

    return (
      <div
        key={s.stable_key}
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
          if (!isEditing) onOpenMessages(s)
        }}
        className={`group flex items-center gap-3 px-3.5 py-2.5 text-xs transition ${
          isDragging
            ? 'opacity-45'
            : 'cursor-pointer hover:bg-slate-800/45'
        }`}
      >
        {/* 拖拽手柄 */}
        <span
          className="cursor-grab text-slate-600 transition group-hover:text-slate-400 active:cursor-grabbing"
          title="按住拖拽到任意文件夹分组"
          onClick={(e) => e.stopPropagation()}
        >
          <GripVertical className="h-3.5 w-3.5" />
        </span>

        {/* 状态与未读（点击行立刻标为已读并打开） */}
        <div className="flex w-28 shrink-0 items-center gap-1.5">
          <StatusBadge status={s.status} />
          {s.is_unread && <UnreadBadge unread={s.is_unread} onClick={() => onOpenMessages(s)} />}
        </div>

        {/* 对话名称（支持双击或点铅笔原地重命名）+ 摘要 */}
        <div className="min-w-0 flex-1">
          {isEditing ? (
            <div
              className="flex items-center gap-1.5"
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
                placeholder="输入对话名称（留空恢复默认）..."
                className="w-full max-w-md rounded border border-emerald-500 bg-[#080c14] px-2 py-1 text-xs font-medium text-white focus:outline-none"
              />
              <button
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => submitRenameSession(s)}
                className="rounded bg-emerald-500/20 p-1 text-emerald-300 hover:bg-emerald-500/30"
                title="保存名称"
              >
                <Check className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => setEditingSessionKey(null)}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
                title="取消"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          ) : (
            <div className="flex items-center gap-2">
              <span
                onDoubleClick={(e) => {
                  e.stopPropagation()
                  setEditingSessionKey(s.stable_key)
                  setEditingSessionText(s.custom_title || dispName)
                }}
                title="双击可重命名此对话"
                className="truncate text-[13px] font-semibold text-slate-100 group-hover:text-emerald-200"
              >
                {dispName}
              </span>
              <span className="shrink-0 rounded bg-slate-800/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                {s.project_name}
                {s.git_branch ? ` · ${s.git_branch}` : ''}
              </span>
            </div>
          )}
          <div className="mt-0.5 truncate text-[11.5px] text-slate-400">
            {s.latest_summary || s.title}
          </div>
        </div>

        {/* 快捷操作：重命名 & 移入文件夹菜单 */}
        {!isEditing && (
          <div
            className="relative flex shrink-0 items-center gap-1 opacity-0 transition group-hover:opacity-100"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              onClick={() => {
                setEditingSessionKey(s.stable_key)
                setEditingSessionText(s.custom_title || dispName)
              }}
              className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
              title="重命名对话"
            >
              <Pencil className="h-3.5 w-3.5" />
            </button>

            <div className="relative">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation()
                  setMoveMenuKey((cur) => (cur === s.stable_key ? null : s.stable_key))
                }}
                className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
                title="移动到文件夹"
              >
                <FolderInput className="h-3.5 w-3.5" />
              </button>

              {moveMenuKey === s.stable_key && (
                <div
                  onClick={(e) => e.stopPropagation()}
                  className="absolute right-0 top-full z-30 mt-1 w-48 rounded-lg border border-slate-700 bg-[#111826] p-1 text-xs shadow-2xl"
                >
                  <div className="px-2 py-1 text-[10.5px] font-medium text-slate-500">
                    移动到文件夹
                  </div>
                  {folders.map((f) => (
                    <button
                      key={f.folder_id}
                      type="button"
                      onClick={() => {
                        setMoveMenuKey(null)
                        onMoveSession(s, f.folder_id)
                      }}
                      className={`flex w-full items-center gap-2 rounded px-2 py-1.5 text-left hover:bg-slate-800 ${
                        s.folder_id === f.folder_id ? 'text-emerald-300' : 'text-slate-200'
                      }`}
                    >
                      <Folder className="h-3.5 w-3.5 shrink-0 text-amber-400/90" />
                      <span className="truncate">{f.name}</span>
                      {s.folder_id === f.folder_id && <Check className="ml-auto h-3 w-3 shrink-0" />}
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
                    className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-emerald-300 hover:bg-slate-800"
                  >
                    <FolderPlus className="h-3.5 w-3.5 shrink-0" />
                    <span>新建文件夹并移入</span>
                  </button>
                  {s.folder_id && (
                    <button
                      type="button"
                      onClick={() => {
                        setMoveMenuKey(null)
                        onMoveSession(s, null)
                      }}
                      className="mt-0.5 flex w-full items-center gap-2 border-t border-slate-800 px-2 py-1.5 text-left text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                    >
                      <X className="h-3.5 w-3.5 shrink-0" />
                      <span>移出文件夹</span>
                    </button>
                  )}
                </div>
              )}
            </div>

            <button
              type="button"
              onClick={() => onTrashSession(s)}
              className="rounded p-1.5 text-slate-400 hover:bg-rose-950/60 hover:text-rose-300"
              title="移入回收站（可随时恢复）"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Token 与时间 */}
        <div className="hidden w-24 shrink-0 text-right font-mono sm:block">
          <div className="text-slate-200">{fmtTokens(s.usage.total_tokens)}</div>
          <div className="text-[10px] text-slate-500">{s.usage.requests} 轮</div>
        </div>

        <div className="hidden w-20 shrink-0 text-right font-mono text-slate-500 md:block">
          {fmtRelativeTime(s.last_activity_ms)}
        </div>

        <div className="shrink-0">
          <span className="inline-flex items-center gap-1 rounded-md bg-emerald-500/15 px-2.5 py-1 text-xs font-medium text-emerald-300 transition group-hover:bg-emerald-500 group-hover:text-slate-950">
            打开
            <ArrowRight className="h-3 w-3" />
          </span>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-3.5">
      {/* 顶部控制栏：搜索 + 新建文件夹 + 筛选 */}
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-[#0f1623] p-3 text-xs">
        <button
          type="button"
          onClick={() => {
            setCreatingFolder(true)
            setNewFolderName('新建文件夹')
          }}
          className="inline-flex items-center gap-1.5 rounded-md bg-emerald-500 px-3 py-1.5 text-xs font-bold text-slate-950 transition hover:bg-emerald-400"
        >
          <FolderPlus className="h-3.5 w-3.5" />
          新建文件夹
        </button>

        <div className="relative min-w-[200px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索对话名称、工程、分支或内容..."
            className="w-full rounded border border-slate-700 bg-[#0b101b] py-1.5 pl-8 pr-3 text-xs text-slate-200 placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
          />
        </div>

        <button
          type="button"
          onClick={() => setOnlyOnline((v) => !v)}
          className={`rounded border px-2.5 py-1.5 ${
            onlyOnline
              ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-300'
              : 'border-slate-700 bg-[#0b101b] text-slate-400 hover:text-slate-200'
          }`}
        >
          仅在线
        </button>
        <button
          type="button"
          onClick={() => setOnlyUnread((v) => !v)}
          className={`rounded border px-2.5 py-1.5 ${
            onlyUnread
              ? 'border-orange-500/50 bg-orange-500/15 text-orange-300'
              : 'border-slate-700 bg-[#0b101b] text-slate-400 hover:text-slate-200'
          }`}
        >
          仅未读
        </button>
        <select
          value={sortBy}
          onChange={(e) => setSortBy(e.target.value as 'default' | 'tokens' | 'recent')}
          className="rounded border border-slate-700 bg-[#0b101b] px-2.5 py-1.5 text-slate-200"
        >
          <option value="default">排序: 活跃优先</option>
          <option value="recent">排序: 最近时间</option>
          <option value="tokens">排序: 流量消耗</option>
        </select>

        <button
          type="button"
          onClick={() => {
            setShowTrash((v) => !v)
            setConfirmPurgeKey(null)
            setConfirmEmptyTrash(false)
          }}
          className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 font-medium transition ${
            showTrash
              ? 'border-rose-500/60 bg-rose-500/15 text-rose-200'
              : 'border-slate-700 bg-[#0b101b] text-slate-400 hover:text-slate-200'
          }`}
        >
          <Trash2 className="h-3.5 w-3.5" />
          <span>回收站</span>
          {trashedSessions.length > 0 && (
            <span className="rounded-full bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
              {trashedSessions.length}
            </span>
          )}
        </button>

        <span className="font-mono text-slate-500">
          {showTrash
            ? `回收站 ${trashedSessions.length} 个`
            : `${folders.length > 0 ? `${folders.length} 个文件夹 · ` : ''}共 ${filtered.length} 个对话`}
        </span>
      </div>

      {/* 回收站视图：支持一键恢复 / 原地二次确认彻底删除 / 清空回收站 */}
      {showTrash ? (
        <div className="overflow-hidden rounded-lg border border-slate-800 bg-[#0f1623]">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-[#121927] px-4 py-3 text-xs">
            <div className="flex items-center gap-2 text-slate-200">
              <Trash2 className="h-4 w-4 text-rose-400" />
              <span className="font-semibold">回收站</span>
              <span className="text-[11px] text-slate-400">
                可随时恢复到原文件夹；彻底删除将同步清理原对话日志（保留历史流量账单）
              </span>
            </div>

            <div className="flex items-center gap-2">
              {trashedSessions.length > 0 &&
                (confirmEmptyTrash ? (
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => {
                        setConfirmEmptyTrash(false)
                        onEmptyTrash()
                      }}
                      className="rounded bg-rose-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-rose-500"
                    >
                      确认清空全部 {trashedSessions.length} 个
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmEmptyTrash(false)}
                      className="rounded border border-slate-700 px-2 py-1 text-slate-300 hover:text-white"
                    >
                      取消
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => setConfirmEmptyTrash(true)}
                    className="rounded border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 text-rose-300 hover:bg-rose-500/20"
                  >
                    清空回收站
                  </button>
                ))}
              <button
                type="button"
                onClick={() => setShowTrash(false)}
                className="rounded border border-slate-700 px-2.5 py-1 text-slate-300 hover:bg-slate-800 hover:text-white"
              >
                返回列表
              </button>
            </div>
          </div>

          <div className="divide-y divide-slate-800/60">
            {trashedSessions.length === 0 ? (
              <div className="px-4 py-12 text-center text-xs text-slate-500">回收站是空的</div>
            ) : (
              trashedSessions.map((s) => {
                const dispName = getSessionDisplayName(s)
                const isConfirming = confirmPurgeKey === s.stable_key
                return (
                  <div
                    key={s.stable_key}
                    className="flex items-center gap-3 px-4 py-3 text-xs hover:bg-slate-800/30"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span className="truncate font-semibold text-slate-200">{dispName}</span>
                        <span className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                          {s.project_name}
                        </span>
                      </div>
                      <div className="mt-0.5 truncate text-[11px] text-slate-500">
                        {s.latest_summary || s.title}
                      </div>
                    </div>

                    <div className="hidden shrink-0 text-right font-mono text-[11px] text-slate-500 sm:block">
                      <div>{fmtTokens(s.usage.total_tokens)}</div>
                      <div>{fmtRelativeTime(s.trashed_at_ms || s.last_activity_ms)}</div>
                    </div>

                    <div className="flex shrink-0 items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => onRestoreSession(s)}
                        className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 font-medium text-emerald-300 hover:bg-emerald-500/25"
                      >
                        <RotateCcw className="h-3 w-3" />
                        恢复
                      </button>

                      {isConfirming ? (
                        <>
                          <button
                            type="button"
                            onClick={() => {
                              setConfirmPurgeKey(null)
                              onDeleteSessionPermanently(s)
                            }}
                            className="rounded bg-rose-600 px-2.5 py-1 font-semibold text-white hover:bg-rose-500"
                          >
                            确认彻底删除
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmPurgeKey(null)}
                            className="rounded px-2 py-1 text-slate-400 hover:text-white"
                          >
                            取消
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setConfirmPurgeKey(s.stable_key)}
                          className="inline-flex items-center gap-1 rounded border border-rose-500/35 bg-rose-500/10 px-2.5 py-1 text-rose-300 hover:bg-rose-500/20"
                        >
                          <Trash2 className="h-3 w-3" />
                          彻底删除
                        </button>
                      )}
                    </div>
                  </div>
                )
              })
            )}
          </div>
        </div>
      ) : (
        <>

      {/* 内联新建文件夹输入条 */}
      {creatingFolder && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-500/60 bg-[#0f1c24] px-3.5 py-2.5 text-xs">
          <FolderPlus className="h-4 w-4 shrink-0 text-emerald-400" />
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
            placeholder="输入文件夹名称，回车创建..."
            className="min-w-0 flex-1 rounded border border-slate-700 bg-[#080d15] px-2.5 py-1 text-xs text-white focus:border-emerald-400 focus:outline-none"
          />
          <button
            type="button"
            onClick={submitCreateFolder}
            className="rounded bg-emerald-500 px-3 py-1 font-semibold text-slate-950 hover:bg-emerald-400"
          >
            创建
          </button>
          <button
            type="button"
            onClick={() => {
              setCreatingFolder(false)
              setNewFolderName('')
            }}
            className="rounded px-2 py-1 text-slate-400 hover:bg-slate-800 hover:text-white"
          >
            取消
          </button>
        </div>
      )}

      {/* 拖拽对话时浮现的“拖到此处新建文件夹”快捷投放区 */}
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
          className={`flex items-center justify-center gap-2 rounded-lg border-2 border-dashed py-3 text-xs font-medium transition ${
            dragOverTarget === '__new__'
              ? 'border-emerald-400 bg-emerald-500/15 text-emerald-200'
              : 'border-slate-700 bg-[#0d1420]/70 text-slate-400'
          }`}
        >
          <FolderPlus className="h-4 w-4 text-emerald-400" />
          <span>松开鼠标：自动新建文件夹并放入此对话</span>
        </div>
      )}

      {/* 文件夹分组列表 */}
      {folders.map((folder) => {
        const items = folderBuckets.get(folder.folder_id) || []
        const isOver = dragOverTarget === folder.folder_id
        const isEditingFolder = editingFolderId === folder.folder_id
        const folderTokens = items.reduce((sum, s) => sum + (s.usage.total_tokens || 0), 0)
        const onlineInFolder = items.filter((s) => s.is_online).length
        const unreadInFolder = items.filter((s) => s.is_unread).length
        const isCollapsed = folder.collapsed && !query.trim()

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
            className={`overflow-hidden rounded-lg border transition ${
              isOver
                ? 'border-emerald-400 bg-emerald-500/10 ring-2 ring-emerald-400/40'
                : 'border-slate-800 bg-[#0f1623]'
            }`}
          >
            {/* 文件夹头部 */}
            <div
              onClick={() => {
                if (!isEditingFolder) {
                  onUpdateFolder(folder.folder_id, { collapsed: !folder.collapsed })
                }
              }}
              className="group flex cursor-pointer items-center gap-2.5 border-b border-slate-800/80 bg-[#111927] px-3.5 py-2.5"
            >
              {isCollapsed ? (
                <ChevronRight className="h-4 w-4 shrink-0 text-slate-400" />
              ) : (
                <ChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
              )}
              {isCollapsed && !isOver ? (
                <Folder className="h-4 w-4 shrink-0 text-amber-400" />
              ) : (
                <FolderOpen className="h-4 w-4 shrink-0 text-amber-400" />
              )}

              {isEditingFolder ? (
                <div
                  className="flex items-center gap-1.5"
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
                    className="w-56 rounded border border-emerald-500 bg-[#080c14] px-2 py-0.5 text-xs font-semibold text-white focus:outline-none"
                  />
                  <button
                    type="button"
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => submitRenameFolder(folder.folder_id)}
                    className="rounded bg-emerald-500/20 p-1 text-emerald-300"
                  >
                    <Check className="h-3.5 w-3.5" />
                  </button>
                </div>
              ) : (
                <span
                  onDoubleClick={(e) => {
                    e.stopPropagation()
                    setEditingFolderId(folder.folder_id)
                    setEditingFolderText(folder.name)
                  }}
                  title="双击重命名文件夹"
                  className="text-xs font-bold text-slate-100"
                >
                  {folder.name}
                </span>
              )}

              <span className="rounded-full bg-slate-800 px-2 py-0.5 font-mono text-[10.5px] text-slate-300">
                {items.length}
              </span>
              {onlineInFolder > 0 && (
                <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10.5px] text-emerald-300">
                  {onlineInFolder} 在线
                </span>
              )}
              {unreadInFolder > 0 && (
                <span className="rounded bg-orange-500/20 px-1.5 py-0.5 text-[10.5px] font-semibold text-orange-300">
                  {unreadInFolder} 新回复
                </span>
              )}

              <div className="ml-auto flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
                <span className="hidden font-mono text-[11px] text-slate-400 sm:inline">
                  组流量 {fmtTokens(folderTokens)}
                </span>
                <button
                  type="button"
                  onClick={() => {
                    setEditingFolderId(folder.folder_id)
                    setEditingFolderText(folder.name)
                  }}
                  className="rounded p-1 text-slate-400 opacity-0 transition hover:bg-slate-800 hover:text-white group-hover:opacity-100"
                  title="重命名文件夹"
                >
                  <Pencil className="h-3.5 w-3.5" />
                </button>
                {confirmDeleteFolderId === folder.folder_id ? (
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => {
                        setConfirmDeleteFolderId(null)
                        onDeleteFolder(folder.folder_id)
                      }}
                      className="rounded bg-rose-500/25 px-2 py-0.5 text-[11px] font-semibold text-rose-200 hover:bg-rose-500/40"
                    >
                      确认删除
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmDeleteFolderId(null)}
                      className="rounded px-1.5 py-0.5 text-[11px] text-slate-400 hover:text-white"
                    >
                      取消
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => setConfirmDeleteFolderId(folder.folder_id)}
                    className="rounded p-1 text-slate-400 opacity-0 transition hover:bg-rose-950/60 hover:text-rose-300 group-hover:opacity-100"
                    title="删除文件夹（内部对话会保留在未分组中）"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            </div>

            {/* 文件夹内的对话行 */}
            {!isCollapsed && (
              <div className="divide-y divide-slate-800/60">
                {items.length === 0 ? (
                  <div className="px-4 py-5 text-center text-xs text-slate-500">
                    将下方对话按住拖拽到此文件夹即可归组管理
                  </div>
                ) : (
                  items.map((s) => renderSessionRow(s))
                )}
              </div>
            )}
          </div>
        )
      })}

      {/* 未分组对话区块 */}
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
        className={`overflow-hidden rounded-lg border transition ${
          dragOverTarget === '__unfiled__'
            ? 'border-sky-400 bg-sky-500/10 ring-2 ring-sky-400/30'
            : 'border-slate-800 bg-[#0f1623]'
        }`}
      >
        {folders.length > 0 && (
          <div
            onClick={() => setUnfiledCollapsed((v) => !v)}
            className="flex cursor-pointer items-center gap-2 border-b border-slate-800/80 bg-[#0c121d] px-3.5 py-2 text-xs text-slate-300"
          >
            {unfiledCollapsed ? (
              <ChevronRight className="h-4 w-4 text-slate-500" />
            ) : (
              <ChevronDown className="h-4 w-4 text-slate-500" />
            )}
            <span className="font-semibold">未分组对话</span>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 font-mono text-[10.5px] text-slate-400">
              {unfiledSessions.length}
            </span>
            {draggingSessionKey && (
              <span className="ml-auto text-[11px] text-sky-300">拖到此处可移出文件夹</span>
            )}
          </div>
        )}

        {!unfiledCollapsed && (
          <div className="divide-y divide-slate-800/60">
            {unfiledSessions.length === 0 ? (
              <div className="px-4 py-8 text-center text-xs text-slate-500">
                {filtered.length === 0 ? '没有匹配的对话' : '全部对话均已归入文件夹'}
              </div>
            ) : (
              unfiledSessions.slice(0, 150).map((s) => renderSessionRow(s))
            )}
          </div>
        )}
      </div>
        </>
      )}
    </div>
  )
}
