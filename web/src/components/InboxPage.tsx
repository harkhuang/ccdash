import React from 'react'
import { CheckCheck } from 'lucide-react'
import { fmtRelativeTime, markSessionRead } from '../api'
import type { Session } from '../types'
import { ActionCapabilityButton, ProviderBadge, StatusBadge, UnreadBadge } from './StatusBadge'

interface Props {
  sessions: Session[]
  onOpenMessages: (s: Session) => void
  onOpenTerminal: (s: Session) => void
  onRefresh: () => void
}

export const InboxPage: React.FC<Props> = ({ sessions, onOpenMessages, onOpenTerminal, onRefresh }) => {
  const waiting = sessions.filter((s) => s.status === 'waiting')
  const unread = sessions.filter((s) => s.is_unread && s.status !== 'waiting')
  const unlinked = sessions.filter((s) => s.is_unlinked)

  const handleMarkRead = async (s: Session) => {
    await markSessionRead(s.provider, s.session_id, {
      message_id: s.latest_completed_msg_id,
      timestamp_ms: s.latest_completed_msg_ts_ms,
      ordinal: s.latest_completed_msg_ordinal,
      source: 'web:inbox_manual',
    })
    onRefresh()
  }

  const renderGroup = (title: string, items: Session[], emptyText: string, accent: string) => (
    <div className="rounded-lg border border-slate-800 bg-[#0f1623]">
      <div className={`border-b border-slate-800 px-4 py-2.5 text-xs font-semibold uppercase tracking-wider ${accent}`}>
        {title} ({items.length})
      </div>
      {items.length === 0 ? (
        <div className="px-4 py-6 text-xs text-slate-500">{emptyText}</div>
      ) : (
        <div className="divide-y divide-slate-800/60">
          {items.map((s) => (
            <div key={s.stable_key} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs hover:bg-slate-800/30">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge status={s.status} reason={s.status_reason} />
                  <UnreadBadge unread={s.is_unread} onClick={() => onOpenMessages(s)} />
                  <ProviderBadge provider={s.provider} />
                  <span className="font-semibold text-slate-100">{s.project_name}</span>
                  <span className="font-mono text-[11px] text-slate-500">{fmtRelativeTime(s.last_activity_ms)}</span>
                </div>
                <div
                  onClick={() => onOpenMessages(s)}
                  className="cursor-pointer truncate text-slate-200 hover:text-cyan-300"
                >
                  {s.what_happened_while_away || s.latest_summary || s.title}
                </div>
                {s.needs_attention_reason && (
                  <div className="text-[11px] text-amber-300/80">原因：{s.needs_attention_reason}</div>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <ActionCapabilityButton
                  session={s}
                  onOpenTerminal={onOpenTerminal}
                  onOpenMessages={() => onOpenMessages(s)}
                />
                {s.is_unread && (
                  <button
                    type="button"
                    onClick={() => handleMarkRead(s)}
                    className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-300 hover:border-emerald-500/50 hover:text-emerald-300"
                  >
                    <CheckCheck className="h-3.5 w-3.5" /> 标为已读
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )

  return (
    <div className="space-y-4">
      {renderGroup('需要人工确认 / 等待介入', waiting, '当前无等待确认的 AI 会话', 'text-amber-300')}
      {renderGroup('未读回复（AI 已完成，等待查收）', unread, '太棒了，所有已完成回复均已阅读', 'text-orange-300')}
      {unlinked.length > 0 &&
        renderGroup('待关联在线进程（禁止猜测匹配）', unlinked, '', 'text-purple-300')}
    </div>
  )
}
