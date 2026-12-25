import React, { useState } from 'react'
import { Check, Copy, Terminal } from 'lucide-react'
import type { Provider, RuntimeStatus, Session } from '../types'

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
    return <span className="inline-flex items-center rounded border border-slate-800 bg-slate-900/60 px-2 py-0.5 text-[11px] text-slate-500">已读</span>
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

const PROVIDER_STYLE: Record<Provider, { label: string; cls: string }> = {
  claude: { label: 'Claude', cls: 'border-cyan-500/30 bg-cyan-500/10 text-cyan-300' },
  codex: { label: 'Codex', cls: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300' },
  agy: { label: 'Agy', cls: 'border-violet-500/35 bg-violet-500/15 text-violet-300' },
}

export const ProviderBadge: React.FC<{ provider: Provider }> = ({ provider }) => {
  const cfg = PROVIDER_STYLE[provider] ?? PROVIDER_STYLE.agy
  return (
    <span
      className={`inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[11px] font-medium ${cfg.cls}`}
    >
      {cfg.label}
    </span>
  )
}

export const ActionCapabilityButton: React.FC<{
  session: Session
  onOpenMessages?: () => void
  compact?: boolean
}> = ({ session, onOpenMessages, compact = false }) => {
  const [copied, setCopied] = useState(false)

  const handleCopy = async (e: React.MouseEvent) => {
    e.stopPropagation()
    try {
      await navigator.clipboard.writeText(session.entry.powershell_command)
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch {
      window.prompt('复制 PowerShell 进入命令:', session.entry.powershell_command)
    }
  }

  if (session.can_jump) {
    return (
      <button
        type="button"
        onClick={handleCopy}
        title={`点击复制 PowerShell 原终端进入命令:\n${session.entry.powershell_command}`}
        className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2 py-0.5 text-xs font-bold text-slate-950 transition hover:bg-emerald-400"
      >
        {copied ? <Check className="h-3 w-3" /> : <Terminal className="h-3 w-3" />}
        {copied ? '已复制命令' : compact ? '[进入]' : '[进入 · 复制命令]'}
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
      [只读]
    </button>
  )
}

export const CopyCommandBar: React.FC<{ command: string; label?: string; note?: string }> = ({
  command,
  label = 'PowerShell 终端命令',
  note,
}) => {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command)
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch {
      window.prompt('复制命令:', command)
    }
  }
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-800 bg-[#0b101b] px-3 py-2 text-xs">
      <div className="min-w-0 flex-1">
        <div className="text-[11px] text-slate-400">{label}{note ? ` · ${note}` : ''}</div>
        <div className="max-w-full overflow-x-auto">
          <code className="block whitespace-nowrap font-mono text-emerald-300">{command}</code>
        </div>
      </div>
      <button
        type="button"
        onClick={copy}
        className="inline-flex shrink-0 items-center gap-1.5 rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 transition hover:border-emerald-500/50 hover:text-emerald-300"
      >
        {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
        {copied ? '已复制' : '复制'}
      </button>
    </div>
  )
}
