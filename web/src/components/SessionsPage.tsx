import React, { useMemo, useState } from 'react'
import { Search } from 'lucide-react'
import { fmtRelativeTime, fmtTokens } from '../api'
import type { Session } from '../types'
import { ActionCapabilityButton, ProviderBadge, StatusBadge, UnreadBadge } from './StatusBadge'

interface Props {
  sessions: Session[]
  onOpenMessages: (s: Session) => void
  onOpenTerminal: (s: Session) => void
  onInspectSession: (s: Session) => void
}

export const SessionsPage: React.FC<Props> = ({ sessions, onOpenMessages, onOpenTerminal, onInspectSession }) => {
  const [query, setQuery] = useState('')
  const [provider, setProvider] = useState<'all' | 'claude' | 'codex' | 'shell'>('all')
  const [onlyOnline, setOnlyOnline] = useState(false)
  const [onlyUnread, setOnlyUnread] = useState(false)
  const [sortBy, setSortBy] = useState<'default' | 'tokens' | 'recent'>('default')

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = sessions.filter((s) => {
      if (provider !== 'all' && s.provider !== provider) return false
      if (onlyOnline && !s.is_online) return false
      if (onlyUnread && !s.is_unread) return false
      if (q) {
        const hay = `${s.project_name} ${s.cwd} ${s.session_id} ${s.title} ${s.latest_summary} ${s.git_branch || ''} ${s.model || ''}`.toLowerCase()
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
  }, [sessions, query, provider, onlyOnline, onlyUnread, sortBy])

  return (
    <div className="space-y-3">
      {/* 筛选栏 */}
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-[#0f1623] p-3 text-xs">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索工程名、路径、完整 SID、分支、摘要..."
            className="w-full rounded border border-slate-700 bg-[#0b101b] py-1.5 pl-8 pr-3 text-xs text-slate-200 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
          />
        </div>
        <div className="flex overflow-hidden rounded border border-slate-700">
          {(['all', 'claude', 'codex', 'shell'] as const).map((p) => (
            <button
              key={p}
              type="button"
              onClick={() => setProvider(p)}
              className={`px-2.5 py-1.5 ${provider === p ? 'bg-cyan-500/20 text-cyan-200' : 'bg-[#0b101b] text-slate-400 hover:text-slate-200'}`}
            >
              {p === 'all' ? '全部类型' : p === 'claude' ? 'Claude' : p === 'codex' ? 'Codex' : 'Shell'}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={() => setOnlyOnline((v) => !v)}
          className={`rounded border px-2.5 py-1.5 ${onlyOnline ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-300' : 'border-slate-700 bg-[#0b101b] text-slate-400'}`}
        >
          仅在线
        </button>
        <button
          type="button"
          onClick={() => setOnlyUnread((v) => !v)}
          className={`rounded border px-2.5 py-1.5 ${onlyUnread ? 'border-orange-500/50 bg-orange-500/15 text-orange-300' : 'border-slate-700 bg-[#0b101b] text-slate-400'}`}
        >
          仅未读
        </button>
        <select
          value={sortBy}
          onChange={(e) => setSortBy(e.target.value as 'default' | 'tokens' | 'recent')}
          className="rounded border border-slate-700 bg-[#0b101b] px-2.5 py-1.5 text-slate-200"
        >
          <option value="default">排序: 优先级</option>
          <option value="recent">排序: 最近活动</option>
          <option value="tokens">排序: Token 消耗</option>
        </select>
        <span className="font-mono text-slate-500">共 {filtered.length} 条</span>
      </div>

      {/* 会话表格 */}
      <div className="overflow-x-auto rounded-lg border border-slate-800 bg-[#0f1623]">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-[#0b101b] text-[11px] text-slate-400">
            <tr>
              <th className="px-3 py-2">状态</th>
              <th className="px-2 py-2">消息</th>
              <th className="px-2 py-2">AI</th>
              <th className="px-2 py-2">工程 / 分支</th>
              <th className="px-2 py-2">操作</th>
              <th className="px-2 py-2">会话 ID / 摘要</th>
              <th className="px-2 py-2 text-right">请求</th>
              <th className="px-2 py-2 text-right">累计 Token</th>
              <th className="px-3 py-2 text-right">最近活动</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {filtered.slice(0, 150).map((s) => (
              <tr key={s.stable_key} className="hover:bg-slate-800/30">
                <td className="whitespace-nowrap px-3 py-2">
                  <StatusBadge status={s.status} reason={s.status_reason} onClick={() => onInspectSession(s)} />
                </td>
                <td className="whitespace-nowrap px-2 py-2">
                  <UnreadBadge unread={s.is_unread} onClick={() => onOpenMessages(s)} />
                </td>
                <td className="whitespace-nowrap px-2 py-2">
                  <ProviderBadge provider={s.provider} />
                </td>
                <td className="whitespace-nowrap px-2 py-2">
                  <div className="font-medium text-slate-100">{s.project_name}</div>
                  <div className="font-mono text-[10px] text-slate-500">{s.git_branch || '-'}</div>
                </td>
                <td className="whitespace-nowrap px-2 py-2">
                  <ActionCapabilityButton
                    session={s}
                    onOpenTerminal={onOpenTerminal}
                    onOpenMessages={() => onOpenMessages(s)}
                    compact
                  />
                </td>
                <td
                  onClick={() => onOpenMessages(s)}
                  className="max-w-[240px] cursor-pointer px-2 py-2 hover:text-cyan-200 xl:max-w-[320px]"
                >
                  <div className="truncate text-slate-200">{s.latest_summary || s.title}</div>
                  <div className="truncate font-mono text-[10px] text-slate-500">
                    {s.session_id} {s.model ? `· ${s.model}` : ''}
                  </div>
                </td>
                <td className="whitespace-nowrap px-2 py-2 text-right font-mono text-slate-400">{s.usage.requests}</td>
                <td className="whitespace-nowrap px-2 py-2 text-right font-mono text-slate-200">
                  {fmtTokens(s.usage.total_tokens)}
                </td>
                <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-slate-500">
                  {fmtRelativeTime(s.last_activity_ms)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
