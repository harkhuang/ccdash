import React, { useMemo, useState } from 'react'
import { Activity, AlertTriangle, Bell, Cpu, FolderGit2, Layers, Zap } from 'lucide-react'
import { fmtRelativeTime, fmtTokens } from '../api'
import type { BootstrapPayload, Session } from '../types'
import { ActionCapabilityButton, ProviderBadge, StatusBadge, UnreadBadge } from './StatusBadge'
import { TrendChart } from './TrendChart'

interface Props {
  data: BootstrapPayload
  onOpenMessages: (s: Session) => void
  onSelectProject: (projectKey: string) => void
  onInspectSession: (s: Session) => void
}

type FocusFilter = 'all' | 'waiting' | 'unread' | 'working'

export const OverviewPage: React.FC<Props> = ({
  data,
  onOpenMessages,
  onSelectProject,
  onInspectSession,
}) => {
  const [expandFolded, setExpandFolded] = useState(false)
  const [providerFilter, setProviderFilter] = useState<'all' | 'claude' | 'codex' | 'agy'>('all')
  const [focusFilter, setFocusFilter] = useState<FocusFilter>('all')

  const ov = data.overview
  const homeSet = useMemo(() => new Set(data.home_session_keys), [data.home_session_keys])
  const foldedSet = useMemo(() => new Set(data.folded_online_keys), [data.folded_online_keys])

  const onlineClaude = useMemo(
    () => data.sessions.filter((s) => s.is_online && s.provider === 'claude').length,
    [data.sessions]
  )
  const onlineCodex = useMemo(
    () => data.sessions.filter((s) => s.is_online && s.provider === 'codex').length,
    [data.sessions]
  )
  const onlineAgy = useMemo(
    () => data.sessions.filter((s) => s.is_online && s.provider === 'agy').length,
    [data.sessions]
  )

  const displaySessions = useMemo(() => {
    const base =
      focusFilter === 'all'
        ? data.sessions.filter((s) => homeSet.has(s.stable_key) || (expandFolded && foldedSet.has(s.stable_key)))
        : data.sessions.filter((s) => {
            if (focusFilter === 'waiting') return s.status === 'waiting'
            if (focusFilter === 'unread') return s.is_unread
            if (focusFilter === 'working') return s.status === 'working'
            return true
          })
    return base.filter((s) => providerFilter === 'all' || s.provider === providerFilter)
  }, [data.sessions, homeSet, foldedSet, expandFolded, providerFilter, focusFilter])

  const toggleFocus = (next: FocusFilter) => {
    setFocusFilter((cur) => (cur === next ? 'all' : next))
  }

  const kpis: Array<{
    label: string
    value: string
    sub: string
    tone: string
    icon: React.ComponentType<{ className?: string }>
    filterKey?: FocusFilter
  }> = [
    { label: '今日 Token 消耗', value: fmtTokens(ov.today_tokens), sub: `近5分钟 ${fmtTokens(ov.recent_5m_tokens)}`, tone: 'text-cyan-300', icon: Zap },
    { label: '今日请求次数', value: String(ov.today_requests), sub: `计费会话 ${ov.today_billed_sessions}`, tone: 'text-slate-100', icon: Activity },
    {
      label: '在线 AI 实例',
      value: `${ov.online_sessions}`,
      sub: `在线 C:${onlineClaude} X:${onlineCodex} A:${onlineAgy} · 共${data.sessions.length}`,
      tone: 'text-indigo-300',
      icon: Cpu,
    },
    { label: '正在工作', value: String(ov.working_count), sub: '点击筛选工作中', tone: 'text-emerald-400', icon: Layers, filterKey: 'working' },
    { label: '等待介入', value: String(ov.waiting_count), sub: '点击直接筛选', tone: 'text-amber-300', icon: AlertTriangle, filterKey: 'waiting' },
    { label: '未读回复', value: String(ov.unread_count), sub: '点击直接筛选', tone: 'text-orange-400', icon: Bell, filterKey: 'unread' },
    {
      label: '缓存 / 上下文峰值',
      value: `${ov.cache_hit_pct !== null ? `${ov.cache_hit_pct}%` : '—'} / ${ov.max_context_pct !== null ? `${ov.max_context_pct}%` : '—'}`,
      sub: ov.max_context_tokens ? `峰值 ${fmtTokens(ov.max_context_tokens)}` : '无活跃上下文数据',
      tone: 'text-sky-300',
      icon: FolderGit2,
    },
  ]

  return (
    <div className="space-y-4">
      {/* 顶部快速筛选工具条：Claude / Codex / Agy / 全部 + 等待 / 未读直达筛选 */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/90 bg-[#0f1623] px-3.5 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex overflow-hidden rounded border border-slate-700" role="group" aria-label="AI 工具筛选">
            {(['all', 'claude', 'codex', 'agy'] as const).map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => setProviderFilter(p)}
                className={`px-2.5 py-1 font-medium transition ${
                  providerFilter === p
                    ? 'bg-cyan-500/20 text-cyan-200'
                    : 'bg-[#0b101b] text-slate-400 hover:text-slate-200'
                }`}
              >
                {p === 'all' ? '全部' : p === 'claude' ? 'Claude' : p === 'codex' ? 'Codex' : 'Agy'}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={() => toggleFocus('waiting')}
            className={`rounded border px-2.5 py-1 font-medium transition ${
              focusFilter === 'waiting'
                ? 'border-amber-400 bg-amber-400/25 text-amber-200'
                : 'border-amber-500/35 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20'
            }`}
          >
            等待 {ov.waiting_count}
          </button>
          <button
            type="button"
            onClick={() => toggleFocus('unread')}
            className={`rounded border px-2.5 py-1 font-medium transition ${
              focusFilter === 'unread'
                ? 'border-orange-400 bg-orange-500/30 text-orange-100'
                : 'border-orange-500/35 bg-orange-500/10 text-orange-300 hover:bg-orange-500/20'
            }`}
          >
            未读 {ov.unread_count}
          </button>
          {(providerFilter !== 'all' || focusFilter !== 'all') && (
            <button
              type="button"
              onClick={() => {
                setProviderFilter('all')
                setFocusFilter('all')
              }}
              className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-400 hover:text-slate-200"
            >
              重置筛选
            </button>
          )}
        </div>
        <div className="font-mono text-[11px] text-slate-400">
          全局 {data.sessions.length} 条（默认今日 {data.home_session_keys.length}） · 当前展示 {displaySessions.length} 条
        </div>
      </div>

      {/* KPI 条（工作/等待/未读支持直接点击筛选） */}
      <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4 xl:grid-cols-7">
        {kpis.map((k) => {
          const Icon = k.icon
          const active = k.filterKey && focusFilter === k.filterKey
          const cls = `rounded-lg border px-3.5 py-2.5 text-left transition ${
            active
              ? 'border-cyan-400 bg-slate-800/80 ring-1 ring-cyan-400/40'
              : k.filterKey
              ? 'cursor-pointer border-slate-800/90 bg-[#0f1623] hover:border-slate-600 hover:bg-slate-800/50'
              : 'border-slate-800/90 bg-[#0f1623]'
          }`
          const inner = (
            <>
              <div className="flex items-center justify-between text-[11px] text-slate-400">
                <span className="truncate">{k.label}</span>
                <Icon className="h-3.5 w-3.5 shrink-0 text-slate-500" />
              </div>
              <div className={`mt-1 font-mono text-lg font-semibold ${k.tone}`}>{k.value}</div>
              <div className="mt-0.5 truncate text-[11px] text-slate-500">{k.sub}</div>
            </>
          )
          if (k.filterKey) {
            return (
              <button key={k.label} type="button" onClick={() => toggleFocus(k.filterKey!)} className={cls}>
                {inner}
              </button>
            )
          }
          return (
            <div key={k.label} className={cls}>
              {inner}
            </div>
          )
        })}
      </div>

      {/* 活跃与关注会话列表（首屏优先可见！） */}
      <div className="rounded-lg border border-slate-800/90 bg-[#0f1623]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-2.5">
          <div className="flex items-center gap-3">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              SESSIONS {focusFilter === 'all' ? '活跃与今日会话' : `筛选结果（${focusFilter}）`} ({displaySessions.length})
            </h2>
            {focusFilter === 'all' && data.folded_online_keys.length > 0 && (
              <button
                type="button"
                onClick={() => setExpandFolded((v) => !v)}
                className="rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
              >
                {expandFolded
                  ? `收起其他在线 (${data.folded_online_keys.length})`
                  : `展开其他在线 (${data.folded_online_keys.length})`}
              </button>
            )}
          </div>
          <span className="text-[11px] text-slate-500">
            单击状态查看诊断 · 单击正文/未读阅读消息 · [进入] 一键复制原终端命令
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800/80 bg-[#0b101b] text-[11px] text-slate-400">
              <tr>
                <th className="px-3 py-2">状态</th>
                <th className="px-2 py-2">消息</th>
                <th className="px-2 py-2">AI</th>
                <th className="px-2 py-2">工程</th>
                <th className="px-2 py-2">操作</th>
                <th className="px-2 py-2">最新任务摘要 / 离开期间</th>
                <th className="px-2 py-2 text-right">今日Token</th>
                <th className="px-3 py-2 text-right">最近活动</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {displaySessions.map((s) => (
                <tr key={s.stable_key} className="transition hover:bg-slate-800/35">
                  <td className="whitespace-nowrap px-3 py-2">
                    <StatusBadge status={s.status} reason={s.status_reason} onClick={() => onInspectSession(s)} />
                  </td>
                  <td className="whitespace-nowrap px-2 py-2">
                    <UnreadBadge unread={s.is_unread} onClick={() => onOpenMessages(s)} />
                  </td>
                  <td className="whitespace-nowrap px-2 py-2">
                    <ProviderBadge provider={s.provider} />
                  </td>
                  <td className="max-w-[130px] whitespace-nowrap px-2 py-2 font-medium text-slate-100">
                    <div className="truncate">{s.project_name}</div>
                    {s.git_branch && <div className="truncate font-mono text-[10px] text-slate-500">{s.git_branch}</div>}
                  </td>
                  <td className="whitespace-nowrap px-2 py-2">
                    <ActionCapabilityButton session={s} onOpenMessages={() => onOpenMessages(s)} compact />
                  </td>
                  <td
                    onClick={() => onOpenMessages(s)}
                    className="max-w-[260px] cursor-pointer px-2 py-2 text-slate-300 hover:text-cyan-200 xl:max-w-[360px]"
                  >
                    <div className="truncate font-medium">
                      {s.is_unlinked && <span className="mr-1 text-purple-300">[待关联]</span>}
                      {s.latest_summary || s.title}
                    </div>
                    {s.needs_attention_reason && (
                      <div className="truncate text-[11px] text-amber-300/80">{s.needs_attention_reason}</div>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-2 py-2 text-right font-mono text-slate-300">
                    {fmtTokens(s.today_usage.total_tokens)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-slate-500">
                    {fmtRelativeTime(s.last_activity_ms)}
                  </td>
                </tr>
              ))}
              {displaySessions.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-500">
                    当前筛选条件下无匹配会话。可点击上方「重置筛选」或前往「全部会话」查看历史记录。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 工程分布 + 趋势图 */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        <div className="rounded-lg border border-slate-800/90 bg-[#0f1623] p-4 xl:col-span-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              PROJECTS 工程列表 ({data.projects.length})
            </h2>
            <span className="text-[11px] text-slate-500">点击进入工程详情</span>
          </div>
          <div className="max-h-[240px] space-y-1.5 overflow-y-auto pr-1">
            {data.projects.slice(0, 12).map((p) => (
              <div
                key={p.project_key}
                onClick={() => onSelectProject(p.project_key)}
                className="group cursor-pointer rounded border border-slate-800/70 bg-[#0b101b] px-3 py-2 transition hover:border-slate-700 hover:bg-slate-800/40"
              >
                <div className="flex items-center justify-between gap-2 text-xs">
                  <span className="truncate font-semibold text-slate-100 group-hover:text-cyan-300">{p.name}</span>
                  <div className="flex shrink-0 items-center gap-2 font-mono text-[11px]">
                    {p.working_count > 0 && <span className="text-emerald-400">工:{p.working_count}</span>}
                    {p.waiting_count > 0 && <span className="text-amber-300">等:{p.waiting_count}</span>}
                    {p.unread_count > 0 && <span className="text-orange-400">未读:{p.unread_count}</span>}
                    <span className="text-slate-400">{p.token_share_pct.toFixed(1)}%</span>
                  </div>
                </div>
                <div className="mt-1.5 flex items-center gap-2">
                  <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-800">
                    <div
                      className="h-full rounded-full bg-indigo-400"
                      style={{ width: `${Math.min(100, Math.max(2, p.token_share_pct))}%` }}
                    />
                  </div>
                  <span className="font-mono text-[10px] text-slate-500">
                    今日 {fmtTokens(p.today_tokens)} · {p.online_sessions}/{p.total_sessions}在线
                  </span>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:col-span-7">
          <TrendChart title="今日逐小时 Token 趋势" buckets={data.hourly} />
          <TrendChart title="最近七天 Token 趋势" buckets={data.daily_7d} />
        </div>
      </div>
    </div>
  )
}
