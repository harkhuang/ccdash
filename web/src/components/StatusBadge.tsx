import React from 'react'
import type { RuntimeStatus } from '../types'

const STATUS_CFG: Record<RuntimeStatus, { label: string; cls: string; dot: string }> = {
  working: {
    label: '运行中',
    cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
    dot: 'bg-emerald-400 animate-pulse',
  },
  waiting: {
    label: '待确认',
    cls: 'bg-amber-400/15 text-amber-200 border-amber-400/40',
    dot: 'bg-amber-300 animate-pulse',
  },
  idle: {
    label: '在线',
    cls: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
    dot: 'bg-sky-400',
  },
  closed: {
    label: '历史',
    cls: 'bg-slate-700/40 text-slate-400 border-slate-700/60',
    dot: 'bg-slate-500',
  },
  unknown: {
    label: '在线',
    cls: 'bg-slate-700/40 text-slate-300 border-slate-600/50',
    dot: 'bg-slate-400',
  },
}

export const StatusBadge: React.FC<{ status: RuntimeStatus; reason?: string; onClick?: () => void }> = ({
  status,
  onClick,
}) => {
  const cfg = STATUS_CFG[status] ?? STATUS_CFG.unknown
  return (
    <span
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-xs font-medium ${cfg.cls}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${cfg.dot}`} />
      {cfg.label}
    </span>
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
      新回复
    </button>
  )
}
