import React, { useMemo, useState } from 'react'
import { ArrowRight, Search } from 'lucide-react'
import { fmtRelativeTime, fmtTokens } from '../api'
import type { Session } from '../types'
import { StatusBadge, UnreadBadge } from './StatusBadge'

interface Props {
  sessions: Session[]
  onOpenMessages: (s: Session) => void
}

export const SessionsPage: React.FC<Props> = ({ sessions, onOpenMessages }) => {
  const [query, setQuery] = useState('')
  const [onlyOnline, setOnlyOnline] = useState(false)
  const [onlyUnread, setOnlyUnread] = useState(false)
  const [sortBy, setSortBy] = useState<'default' | 'tokens' | 'recent'>('default')

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = sessions.filter((s) => {
      if (s.is_unlinked) return false
      if (onlyOnline && !s.is_online) return false
      if (onlyUnread && !s.is_unread) return false
      if (q) {
        const hay = `${s.project_name} ${s.cwd} ${s.title} ${s.latest_summary} ${s.git_branch || ''} ${s.model || ''}`.toLowerCase()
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

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-[#0f1623] p-3 text-xs">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索工程名、分支或对话内容..."
            className="w-full rounded border border-slate-700 bg-[#0b101b] py-1.5 pl-8 pr-3 text-xs text-slate-200 placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
          />
        </div>
        <button
          type="button"
          onClick={() => setOnlyOnline((v) => !v)}
          className={`rounded border px-2.5 py-1.5 ${onlyOnline ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-300' : 'border-slate-700 bg-[#0b101b] text-slate-400 hover:text-slate-200'}`}
        >
          仅在线
        </button>
        <button
          type="button"
          onClick={() => setOnlyUnread((v) => !v)}
          className={`rounded border px-2.5 py-1.5 ${onlyUnread ? 'border-orange-500/50 bg-orange-500/15 text-orange-300' : 'border-slate-700 bg-[#0b101b] text-slate-400 hover:text-slate-200'}`}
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
          <option value="tokens">排序: Token 用量</option>
        </select>
        <span className="font-mono text-slate-500">共 {filtered.length} 个会话</span>
      </div>

      <div className="overflow-x-auto rounded-lg border border-slate-800 bg-[#0f1623]">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-[#0b101b] text-[11px] text-slate-400">
            <tr>
              <th className="px-3 py-2.5">状态</th>
              <th className="px-2 py-2.5">消息</th>
              <th className="px-2 py-2.5">工程 / 分支</th>
              <th className="px-2 py-2.5">最近对话内容</th>
              <th className="px-2 py-2.5 text-right">轮次</th>
              <th className="px-2 py-2.5 text-right">Token 用量</th>
              <th className="px-3 py-2.5 text-right">更新时间</th>
              <th className="px-3 py-2.5 text-right"></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {filtered.slice(0, 150).map((s) => (
              <tr
                key={s.stable_key}
                onClick={() => onOpenMessages(s)}
                className="group cursor-pointer transition hover:bg-slate-800/40"
              >
                <td className="whitespace-nowrap px-3 py-2.5">
                  <StatusBadge status={s.status} />
                </td>
                <td className="whitespace-nowrap px-2 py-2.5">
                  <UnreadBadge unread={s.is_unread} onClick={() => onOpenMessages(s)} />
                </td>
                <td className="whitespace-nowrap px-2 py-2.5">
                  <div className="font-medium text-slate-100">{s.project_name}</div>
                  <div className="font-mono text-[10px] text-slate-500">{s.git_branch || '-'}</div>
                </td>
                <td className="max-w-[320px] px-2 py-2.5 xl:max-w-[440px]">
                  <div className="truncate text-slate-200 group-hover:text-emerald-200">
                    {s.latest_summary || s.title}
                  </div>
                  {s.model && <div className="truncate font-mono text-[10px] text-slate-500">{s.model}</div>}
                </td>
                <td className="whitespace-nowrap px-2 py-2.5 text-right font-mono text-slate-400">
                  {s.usage.requests}
                </td>
                <td className="whitespace-nowrap px-2 py-2.5 text-right font-mono text-slate-200">
                  {fmtTokens(s.usage.total_tokens)}
                </td>
                <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono text-slate-500">
                  {fmtRelativeTime(s.last_activity_ms)}
                </td>
                <td className="whitespace-nowrap px-3 py-2.5 text-right">
                  <span className="inline-flex items-center gap-1 rounded-md bg-emerald-500/15 px-2.5 py-1 text-xs font-medium text-emerald-300 transition group-hover:bg-emerald-500 group-hover:text-slate-950">
                    打开
                    <ArrowRight className="h-3 w-3" />
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
