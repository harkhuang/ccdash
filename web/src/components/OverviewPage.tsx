import React, { useState } from 'react'
import { Activity, AlertTriangle, Bell, Cpu, FolderGit2, Layers, Zap } from 'lucide-react'
import { fmtRelativeTime, fmtTokens } from '../api'
import type { BootstrapPayload, Session } from '../types'
import { ActionCapabilityButton, ProviderBadge, StatusBadge, UnreadBadge } from './StatusBadge'
import { TrendChart } from './TrendChart'

interface Props {
  data: BootstrapPayload
  onOpenMessages: (s: Session) => void
  onOpenTerminal: (s: Session) => void
  onSelectProject: (projectKey: string) => void
  onInspectSession: (s: Session) => void
}

export const OverviewPage: React.FC<Props> = ({
  data,
  onOpenMessages,
  onOpenTerminal,
  onSelectProject,
  onInspectSession,
}) => {
  const [expandFolded, setExpandFolded] = useState(false)
  const ov = data.overview
  const homeSet = new Set(data.home_session_keys)
  const foldedSet = new Set(data.folded_online_keys)

  const displaySessions = data.sessions.filter(
    (s) => homeSet.has(s.stable_key) || (expandFolded && foldedSet.has(s.stable_key))
  )

  const kpis = [
    { label: '今日 Token 消耗', value: fmtTokens(ov.today_tokens), sub: `近5分钟 ${fmtTokens(ov.recent_5m_tokens)}`, tone: 'text-cyan-300', icon: Zap },
    { label: '今日请求次数', value: String(ov.today_requests), sub: `计费会话 ${ov.today_billed_sessions}`, tone: 'text-slate-100', icon: Activity },
    {
      label: '活跃终端实例',
      value: `${ov.online_sessions}`,
      sub: `Claude ${ov.claude_sessions} · Codex ${ov.codex_sessions}${ov.shell_sessions ? ` · Shell ${ov.shell_sessions}` : ''}`,
      tone: 'text-indigo-300',
      icon: Cpu,
    },
    { label: '正在工作', value: String(ov.working_count), sub: '执行中', tone: 'text-emerald-400', icon: Layers },
    { label: '等待介入', value: String(ov.waiting_count), sub: '需审批/输入', tone: 'text-amber-300', icon: AlertTriangle },
    { label: '未读回复', value: String(ov.unread_count), sub: '点击立即阅读', tone: 'text-orange-400', icon: Bell },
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
      {/* KPI 条 */}
      <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4 xl:grid-cols-7">
        {kpis.map((k) => {
          const Icon = k.icon
          return (
            <div key={k.label} className="rounded-lg border border-slate-800/90 bg-[#0f1623] px-3.5 py-2.5">
              <div className="flex items-center justify-between text-[11px] text-slate-400">
                <span className="truncate">{k.label}</span>
                <Icon className="h-3.5 w-3.5 text-slate-500" />
              </div>
              <div className={`mt-1 font-mono text-lg font-semibold ${k.tone}`}>{k.value}</div>
              <div className="mt-0.5 truncate text-[11px] text-slate-500">{k.sub}</div>
            </div>
          )
        })}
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
          <div className="max-h-[260px] space-y-1.5 overflow-y-auto pr-1">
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
                    {fmtTokens(p.today_tokens || p.total_tokens)} · {p.online_sessions}/{p.total_sessions}在线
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

      {/* 活跃与关注会话列表 */}
      <div className="rounded-lg border border-slate-800/90 bg-[#0f1623]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-2.5">
          <div className="flex items-center gap-3">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              SESSIONS 活跃与今日会话 ({displaySessions.length})
            </h2>
            {data.folded_online_keys.length > 0 && (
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
            单击状态查看诊断 · 单击正文/未读阅读消息 · [进入] 直接打开双向实时共享终端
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
                <th className="px-2 py-2 text-right">Token</th>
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
                    <ActionCapabilityButton
                      session={s}
                      onOpenTerminal={onOpenTerminal}
                      onOpenMessages={() => onOpenMessages(s)}
                      compact
                    />
                  </td>
                  <td
                    onClick={() => onOpenMessages(s)}
                    className="max-w-[260px] cursor-pointer px-2 py-2 text-slate-300 hover:text-cyan-200 xl:max-w-[340px]"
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
                    {fmtTokens(s.today_usage.total_tokens || s.usage.total_tokens)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-slate-500">
                    {fmtRelativeTime(s.last_activity_ms)}
                  </td>
                </tr>
              ))}
              {displaySessions.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-500">
                    当前无今日活跃或在线会话。请前往「全部会话」查看历史记录，或在服务器上运行 <code className="text-emerald-300">ccdash start claude</code> / <code className="text-emerald-300">ccdash start codex</code>。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
