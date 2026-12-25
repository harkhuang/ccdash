import React from 'react'
import { MessageSquareText, Terminal } from 'lucide-react'
import type { RuntimeStatus, Session } from '../types'

const STATUS_CFG: Record<RuntimeStatus, { label: string; cls: string; dot: string }> = {
  working: {
    label: '工作',
    cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
    dot: 'bg-emerald-400 animate-pulse',
  },
  waiting: {
    label: '等待',
    cls: 'bg-amber-400/15 text-amber-200 border-amber-400/40',
    dot: 'bg-amber-300 animate-pulse',
  },
  idle: {
    label: '空闲',
    cls: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
    dot: 'bg-sky-400',
  },
  closed: {
    label: '关闭',
    cls: 'bg-slate-700/40 text-slate-400 border-slate-700/60',
    dot: 'bg-slate-500',
  },
  unknown: {
    label: '未知',
    cls: 'bg-purple-500/15 text-purple-300 border-purple-500/35',
    dot: 'bg-purple-400',
  },
}

export const StatusBadge: React.FC<{ status: RuntimeStatus; reason?: string; onClick?: () => void }> = ({
  status,
  reason,
  onClick,
}) => {
  const cfg = STATUS_CFG[status] ?? STATUS_CFG.unknown
  return (
    <button
      type="button"
      title={reason || cfg.label}
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-xs font-medium transition hover:brightness-125 ${cfg.cls}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${cfg.dot}`} />
      {cfg.label}
    </button>
  )
}

export const UnreadBadge: React.FC<{ unread: boolean; onClick?: () => void }> = ({ unread, onClick }) => {
  if (!unread) {
    return (
      <span className="inline-flex items-center rounded border border-slate-800 bg-slate-900/60 px-2 py-0.5 text-[11px] text-slate-500">
        已读
      </span>
    )
  }
  return (
    <button
      type="button"
      onClick={onClick}
      className="inline-flex items-center gap-1 rounded border border-orange-500/50 bg-orange-500/20 px-2 py-0.5 text-[11px] font-semibold text-orange-200 transition hover:bg-orange-500/30"
    >
      <span className="h-1.5 w-1.5 rounded-full bg-orange-400" />
      未读
    </button>
  )
}

export const ActionCapabilityButton: React.FC<{
  session: Session
  onOpenMessages?: () => void
  compact?: boolean
}> = ({ session, onOpenMessages, compact = false }) => {
  if (session.is_online && session.can_jump) {
    return (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation()
          onOpenMessages?.()
        }}
        title="点击打开与本地 Terminal 完全同步的原生 Claude 终端"
        className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2 py-0.5 text-xs font-bold text-slate-950 transition hover:bg-emerald-400"
      >
        <Terminal className="h-3 w-3" />
        {compact ? '同步终端' : '打开同步终端'}
      </button>
    )
  }

  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation()
        onOpenMessages?.()
      }}
      title={session.jump_reason}
      className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-0.5 text-xs text-slate-300 transition hover:bg-slate-700"
    >
      <MessageSquareText className="h-3 w-3 text-slate-400" />
      {session.is_online ? '未共享·只读' : '历史记录'}
    </button>
  )
}
