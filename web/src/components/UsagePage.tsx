import React, { useEffect, useMemo, useState } from 'react'
import {
  Activity,
  ArrowUpRight,
  Database,
  Folder,
  Layers,
  Sparkles,
  Zap,
} from 'lucide-react'
import { fetchAnalytics, fmtRelativeTime, fmtTokens } from '../api'
import { getSessionDisplayName } from '../App'
import type {
  BootstrapPayload,
  FolderItem,
  ModelUsageRow,
  Project,
  Session,
  TrendBucket,
} from '../types'
import { TrendChart } from './TrendChart'

interface Props {
  data: BootstrapPayload
  projects: Project[]
  folders: FolderItem[]
  onOpenSession: (s: Session) => void
}

export const UsagePage: React.FC<Props> = ({ data, projects, folders, onOpenSession }) => {
  const [folderFilter, setFolderFilter] = useState<string>('') // '' | folder_id | '__unfiled__'
  const [projectKey, setProjectKey] = useState<string>('')
  const [sessionRankMode, setSessionRankMode] = useState<'today' | 'total'>('today')

  const [hourly, setHourly] = useState<TrendBucket[]>(data.hourly)
  const [daily, setDaily] = useState<TrendBucket[]>(data.daily_7d)
  const [models, setModels] = useState<ModelUsageRow[]>(data.by_model)
  const [ov, setOv] = useState(data.overview)

  useEffect(() => {
    if (!projectKey && !folderFilter) {
      setHourly(data.hourly)
      setDaily(data.daily_7d)
      setModels(data.by_model)
      setOv(data.overview)
      return
    }
    fetchAnalytics({
      project_key: projectKey || undefined,
      folder_id: folderFilter || undefined,
    })
      .then((res) => {
        setHourly(res.hourly)
        setDaily(res.daily_7d)
        setModels(res.by_model)
        setOv(res.overview)
      })
      .catch(() => {})
  }, [projectKey, folderFilter, data])

  const folderMap = useMemo(() => {
    const m = new Map<string, FolderItem>()
    for (const f of folders) m.set(f.folder_id, f)
    return m
  }, [folders])

  // 按文件夹聚合各组流量消耗，便于查看每类需求的总消耗
  const folderStats = useMemo(() => {
    if (folders.length === 0) return []
    const rows = folders.map((f) => {
      const list = data.sessions.filter((s) => !s.is_unlinked && s.folder_id === f.folder_id)
      const todayTok = list.reduce((sum, s) => sum + (s.today_usage.total_tokens || 0), 0)
      const totalTok = list.reduce((sum, s) => sum + (s.usage.total_tokens || 0), 0)
      const reqs = list.reduce((sum, s) => sum + (s.usage.requests || 0), 0)
      return {
        id: f.folder_id,
        name: f.name,
        count: list.length,
        todayTokens: todayTok,
        totalTokens: totalTok,
        requests: reqs,
      }
    })
    const unfiledList = data.sessions.filter((s) => !s.is_unlinked && (!s.folder_id || !folderMap.has(s.folder_id)))
    rows.push({
      id: '__unfiled__',
      name: '未分组对话',
      count: unfiledList.length,
      todayTokens: unfiledList.reduce((sum, s) => sum + (s.today_usage.total_tokens || 0), 0),
      totalTokens: unfiledList.reduce((sum, s) => sum + (s.usage.total_tokens || 0), 0),
      requests: unfiledList.reduce((sum, s) => sum + (s.usage.requests || 0), 0),
    })
    return rows.sort((a, b) => b.todayTokens - a.todayTokens || b.totalTokens - a.totalTokens)
  }, [folders, folderMap, data.sessions])

  // 当前筛选下的对话级流量排行榜
  const rankedSessions = useMemo(() => {
    const filtered = data.sessions.filter((s) => {
      if (s.is_unlinked) return false
      if (projectKey && s.project_key !== projectKey) return false
      if (folderFilter === '__unfiled__') {
        if (s.folder_id && folderMap.has(s.folder_id)) return false
      } else if (folderFilter) {
        if (s.folder_id !== folderFilter) return false
      }
      const tok =
        sessionRankMode === 'today'
          ? s.today_usage.total_tokens || 0
          : s.usage.total_tokens || 0
      return tok > 0
    })
    return filtered.sort((a, b) => {
      if (sessionRankMode === 'today') {
        return (
          (b.today_usage.total_tokens || 0) - (a.today_usage.total_tokens || 0) ||
          (b.usage.total_tokens || 0) - (a.usage.total_tokens || 0)
        )
      }
      return (b.usage.total_tokens || 0) - (a.usage.total_tokens || 0)
    })
  }, [data.sessions, projectKey, folderFilter, folderMap, sessionRankMode])

  // 若今日尚无消耗，自动默认切到“累计流量”排行，避免空白表
  useEffect(() => {
    const hasToday = data.sessions.some((s) => (s.today_usage.total_tokens || 0) > 0)
    if (!hasToday && sessionRankMode === 'today') {
      setSessionRankMode('total')
    }
  }, [data.sessions])

  const weekTokens = useMemo(
    () => ov.week_tokens ?? daily.reduce((sum, b) => sum + (b.total_tokens || 0), 0),
    [ov.week_tokens, daily]
  )
  const weekRequests = useMemo(
    () => ov.week_requests ?? daily.reduce((sum, b) => sum + (b.requests || 0), 0),
    [ov.week_requests, daily]
  )

  const ioTotal = Math.max(1, (ov.today_input_tokens || 0) + (ov.today_output_tokens || 0))
  const inputPct = Math.round(((ov.today_input_tokens || 0) / ioTotal) * 100)
  const cacheHit = ov.cache_hit_pct ?? 0

  const topSessionMax = Math.max(
    1,
    ...rankedSessions.slice(0, 25).map((s) =>
      sessionRankMode === 'today' ? s.today_usage.total_tokens || 0 : s.usage.total_tokens || 0
    )
  )
  const maxFolderVal = Math.max(1, ...folderStats.map((r) => r.totalTokens || 1))

  return (
    <div className="space-y-4">
      {/* 顶部筛选栏：按文件夹分组 / 工程快速切换 */}
      <div className="flex flex-wrap items-center gap-2.5 rounded-xl border border-slate-800 bg-[#0f1623] px-4 py-3 text-xs">
        <span className="font-medium text-slate-300">统计范围：</span>

        {folders.length > 0 && (
          <select
            value={folderFilter}
            onChange={(e) => setFolderFilter(e.target.value)}
            className="rounded-md border border-slate-700 bg-[#0b101b] px-2.5 py-1.5 text-slate-200 focus:border-emerald-500 focus:outline-none"
          >
            <option value="">全部文件夹分组</option>
            {folders.map((f) => (
              <option key={f.folder_id} value={f.folder_id}>
                📁 {f.name}
              </option>
            ))}
            <option value="__unfiled__">未分组对话</option>
          </select>
        )}

        <select
          value={projectKey}
          onChange={(e) => setProjectKey(e.target.value)}
          className="rounded-md border border-slate-700 bg-[#0b101b] px-2.5 py-1.5 text-slate-200 focus:border-emerald-500 focus:outline-none"
        >
          <option value="">全部工程 ({projects.length})</option>
          {projects.map((p) => (
            <option key={p.project_key} value={p.project_key}>
              {p.name}
            </option>
          ))}
        </select>

        {(folderFilter || projectKey) && (
          <button
            type="button"
            onClick={() => {
              setFolderFilter('')
              setProjectKey('')
            }}
            className="rounded-md border border-slate-700 px-2.5 py-1 text-slate-300 hover:bg-slate-800 hover:text-white"
          >
            重置筛选
          </button>
        )}

        <span className="ml-auto hidden text-[11px] text-slate-500 md:inline">
          按单次请求去重统计，实时同步更新
        </span>
      </div>

      {/* 4 张核心流量指标大卡片 */}
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-xl border border-slate-800/90 bg-[#0f1623] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>今日总流量</span>
            <Zap className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="mt-2 font-mono text-2xl font-bold tracking-tight text-white">
            {fmtTokens(ov.today_tokens)}
          </div>
          <div className="mt-2 flex items-center justify-between font-mono text-[11px] text-slate-400">
            <span>今日 {ov.today_requests} 次请求</span>
            {ov.recent_5m_tokens > 0 && (
              <span className="text-emerald-300">近 5 分钟 +{fmtTokens(ov.recent_5m_tokens)}</span>
            )}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800/90 bg-[#0f1623] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>今日输入 / 输出</span>
            <Activity className="h-4 w-4 text-sky-400" />
          </div>
          <div className="mt-2 flex items-baseline gap-2 font-mono">
            <span className="text-lg font-bold text-sky-300">{fmtTokens(ov.today_input_tokens)}</span>
            <span className="text-xs text-slate-500">/</span>
            <span className="text-lg font-bold text-indigo-300">{fmtTokens(ov.today_output_tokens)}</span>
          </div>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-gradient-to-r from-sky-400 to-indigo-400"
              style={{ width: `${ov.today_tokens > 0 ? inputPct : 0}%` }}
            />
          </div>
          <div className="mt-1.5 flex justify-between text-[11px] text-slate-500">
            <span>输入占比 {ov.today_tokens > 0 ? `${inputPct}%` : '-'}</span>
            <span>活跃对话 {ov.today_billed_sessions} 个</span>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800/90 bg-[#0f1623] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>缓存命中率</span>
            <Database className="h-4 w-4 text-cyan-400" />
          </div>
          <div className="mt-2 font-mono text-2xl font-bold tracking-tight text-cyan-300">
            {ov.cache_hit_pct !== null ? `${ov.cache_hit_pct}%` : '-'}
          </div>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-cyan-400 transition-all"
              style={{ width: `${Math.min(100, Math.max(0, cacheHit))}%` }}
            />
          </div>
          <div className="mt-1.5 flex justify-between font-mono text-[11px] text-slate-400">
            <span>读 {fmtTokens(ov.today_cache_read_tokens)}</span>
            <span>写 {fmtTokens(ov.today_cache_write_tokens)}</span>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800/90 bg-[#0f1623] p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>近 7 日累计流量</span>
            <Layers className="h-4 w-4 text-amber-400" />
          </div>
          <div className="mt-2 font-mono text-2xl font-bold tracking-tight text-slate-100">
            {fmtTokens(weekTokens)}
          </div>
          <div className="mt-2 flex items-center justify-between font-mono text-[11px] text-slate-400">
            <span>7 日共 {weekRequests} 次请求</span>
            <span>共 {ov.claude_sessions} 个对话</span>
          </div>
        </div>
      </div>

      {/* 交互式趋势双图（悬停柱子即时显示精确数值） */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <TrendChart
          title="今日 24 小时流量分布"
          subtitle="移动鼠标到柱状图查看每小时精确消耗与请求轮次"
          buckets={hourly}
          height={196}
        />
        <TrendChart
          title="近 7 日流量趋势"
          subtitle="按天聚合单次请求 Token 消耗总量"
          buckets={daily}
          height={196}
        />
      </div>

      {/* 文件夹分组流量汇总（当创建了文件夹时展示，点击可直接按该文件夹过滤） */}
      {folderStats.length > 0 && (
        <div className="rounded-xl border border-slate-800 bg-[#0f1623] p-4">
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
              <Folder className="h-4 w-4 text-amber-400" />
              <span>各文件夹分组流量占比</span>
            </div>
            <span className="text-[11px] text-slate-500">点击任意文件夹可单独筛选该组流量</span>
          </div>

          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 xl:grid-cols-3">
            {folderStats.map((fs) => {
              const active = folderFilter === fs.id
              const pct = Math.max(2, Math.round((fs.totalTokens / maxFolderVal) * 100))
              return (
                <button
                  key={fs.id}
                  type="button"
                  onClick={() => setFolderFilter(active ? '' : fs.id)}
                  className={`rounded-lg border p-3 text-left transition ${
                    active
                      ? 'border-emerald-400 bg-emerald-500/10'
                      : 'border-slate-800 bg-[#0b101b] hover:border-slate-700'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2 text-xs">
                    <span className="truncate font-semibold text-slate-100">
                      {fs.id === '__unfiled__' ? fs.name : `📁 ${fs.name}`}
                    </span>
                    <span className="shrink-0 font-mono text-[11px] text-slate-400">
                      {fs.count} 个对话
                    </span>
                  </div>
                  <div className="mt-2 flex items-baseline justify-between font-mono text-xs">
                    <span className="text-sm font-bold text-emerald-300">
                      {fmtTokens(fs.totalTokens)}
                    </span>
                    <span className="text-[11px] text-slate-400">
                      今日 {fmtTokens(fs.todayTokens)} · {fs.requests} 轮
                    </span>
                  </div>
                  <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                    <div
                      className="h-full rounded-full bg-amber-400/85"
                      style={{ width: `${fs.totalTokens > 0 ? pct : 0}%` }}
                    />
                  </div>
                </button>
              )
            })}
          </div>
        </div>
      )}

      {/* 对话级流量消耗排行榜（点击直接跳进该对话框） */}
      <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#0f1623]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-3">
          <div>
            <div className="text-xs font-semibold text-slate-200">对话流量消耗排行</div>
            <div className="mt-0.5 text-[11px] text-slate-500">
              点击任意对话可直接打开对应终端或历史记录
            </div>
          </div>

          <div className="inline-flex overflow-hidden rounded-md border border-slate-700 bg-[#0b101b] text-xs">
            <button
              type="button"
              onClick={() => setSessionRankMode('today')}
              className={`px-3 py-1 font-medium transition ${
                sessionRankMode === 'today'
                  ? 'bg-emerald-500/20 text-emerald-300'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              按今日消耗
            </button>
            <button
              type="button"
              onClick={() => setSessionRankMode('total')}
              className={`px-3 py-1 font-medium transition ${
                sessionRankMode === 'total'
                  ? 'bg-emerald-500/20 text-emerald-300'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              按累计总消耗
            </button>
          </div>
        </div>

        <div className="divide-y divide-slate-800/60">
          {rankedSessions.length === 0 ? (
            <div className="px-4 py-8 text-center text-xs text-slate-500">
              当前筛选范围内暂无产生流量消耗的对话
            </div>
          ) : (
            rankedSessions.slice(0, 25).map((s, idx) => {
              const u = sessionRankMode === 'today' ? s.today_usage : s.usage
              const tok = u.total_tokens || 0
              const barPct = Math.max(3, Math.round((tok / topSessionMax) * 100))
              const fld = s.folder_id ? folderMap.get(s.folder_id) : null

              return (
                <div
                  key={s.stable_key}
                  onClick={() => onOpenSession(s)}
                  className="group flex cursor-pointer items-center gap-3 px-4 py-2.5 text-xs transition hover:bg-slate-800/40"
                >
                  <span className="w-6 shrink-0 font-mono text-[11px] text-slate-500">
                    #{idx + 1}
                  </span>

                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate font-semibold text-slate-100 group-hover:text-emerald-300">
                        {getSessionDisplayName(s)}
                      </span>
                      {fld && (
                        <span className="shrink-0 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10.5px] text-amber-300">
                          📁 {fld.name}
                        </span>
                      )}
                      <span className="hidden shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400 sm:inline">
                        {s.project_name}
                      </span>
                    </div>

                    <div className="mt-1.5 flex items-center gap-3">
                      <div className="h-1.5 max-w-xs flex-1 overflow-hidden rounded-full bg-slate-800">
                        <div
                          className="h-full rounded-full bg-gradient-to-r from-emerald-500 to-cyan-400"
                          style={{ width: `${barPct}%` }}
                        />
                      </div>
                      <span className="hidden truncate font-mono text-[10.5px] text-slate-500 lg:inline">
                        输入 {fmtTokens(u.input_tokens)} · 输出 {fmtTokens(u.output_tokens)} · 缓存读{' '}
                        {fmtTokens(u.cache_read_tokens)}
                      </span>
                    </div>
                  </div>

                  <div className="shrink-0 text-right font-mono">
                    <div className="text-sm font-bold text-white">{fmtTokens(tok)}</div>
                    <div className="text-[10.5px] text-slate-500">
                      {u.requests} 次请求 · {fmtRelativeTime(s.last_activity_ms)}
                    </div>
                  </div>

                  <ArrowUpRight className="h-4 w-4 shrink-0 text-slate-600 transition group-hover:text-emerald-300" />
                </div>
              )
            })
          )}
        </div>
      </div>

      {/* 模型消耗分布 */}
      <div className="overflow-hidden rounded-xl border border-slate-800 bg-[#0f1623]">
        <div className="flex items-center gap-2 border-b border-slate-800 px-4 py-2.5 text-xs font-semibold text-slate-200">
          <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
          <span>近 7 日按模型流量明细</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-[#0b101b] text-[11px] text-slate-400">
              <tr>
                <th className="px-4 py-2">模型</th>
                <th className="px-3 py-2 text-right">请求次数</th>
                <th className="px-3 py-2 text-right">输入</th>
                <th className="px-3 py-2 text-right">输出</th>
                <th className="px-3 py-2 text-right">缓存读</th>
                <th className="px-3 py-2 text-right">缓存写</th>
                <th className="px-4 py-2 text-right">总流量</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60 font-mono">
              {models.map((m) => (
                <tr key={m.model} className="hover:bg-slate-800/30">
                  <td className="px-4 py-2 text-emerald-200">{m.model}</td>
                  <td className="px-3 py-2 text-right text-slate-300">{m.requests}</td>
                  <td className="px-3 py-2 text-right text-slate-300">{fmtTokens(m.input_tokens)}</td>
                  <td className="px-3 py-2 text-right text-slate-300">{fmtTokens(m.output_tokens)}</td>
                  <td className="px-3 py-2 text-right text-cyan-300">{fmtTokens(m.cache_read_tokens)}</td>
                  <td className="px-3 py-2 text-right text-slate-400">{fmtTokens(m.cache_write_tokens)}</td>
                  <td className="px-4 py-2 text-right font-semibold text-white">{fmtTokens(m.total_tokens)}</td>
                </tr>
              ))}
              {models.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center font-sans text-slate-500">
                    暂无近 7 日模型流量记录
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
