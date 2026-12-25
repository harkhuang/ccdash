import React, { useEffect, useState } from 'react'
import { fetchAnalytics, fmtTokens } from '../api'
import type { BootstrapPayload, ModelUsageRow, Project, TrendBucket } from '../types'
import { TrendChart } from './TrendChart'

interface Props {
  data: BootstrapPayload
  projects: Project[]
}

export const UsagePage: React.FC<Props> = ({ data, projects }) => {
  const [projectKey, setProjectKey] = useState<string>('')
  const [hourly, setHourly] = useState<TrendBucket[]>(data.hourly)
  const [daily, setDaily] = useState<TrendBucket[]>(data.daily_7d)
  const [models, setModels] = useState<ModelUsageRow[]>(data.by_model)
  const [ov, setOv] = useState(data.overview)

  useEffect(() => {
    if (!projectKey) {
      setHourly(data.hourly)
      setDaily(data.daily_7d)
      setModels(data.by_model)
      setOv(data.overview)
      return
    }
    fetchAnalytics({ project_key: projectKey || undefined })
      .then((res) => {
        setHourly(res.hourly)
        setDaily(res.daily_7d)
        setModels(res.by_model)
        setOv(res.overview)
      })
      .catch(() => {})
  }, [projectKey, data])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-[#0f1623] p-3 text-xs">
        <span className="text-slate-400">工程筛选：</span>
        <select
          value={projectKey}
          onChange={(e) => setProjectKey(e.target.value)}
          className="rounded border border-slate-700 bg-[#0b101b] px-2.5 py-1.5 text-slate-200"
        >
          <option value="">全部 Claude 工程</option>
          {projects.map((p) => (
            <option key={p.project_key} value={p.project_key}>
              {p.name}
            </option>
          ))}
        </select>
        <div className="ml-auto flex flex-wrap gap-4 font-mono text-[11px] text-slate-300">
          <span>
            今日总计: <strong className="text-emerald-300">{fmtTokens(ov.today_tokens)}</strong>
          </span>
          <span>输入: {fmtTokens(ov.today_input_tokens)}</span>
          <span>输出: {fmtTokens(ov.today_output_tokens)}</span>
          <span>缓存读: {fmtTokens(ov.today_cache_read_tokens)}</span>
          <span>缓存写: {fmtTokens(ov.today_cache_write_tokens)}</span>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <TrendChart title="今日逐小时 Token 消耗（Claude Code）" buckets={hourly} height={180} />
        <TrendChart title="近七日 Token 消耗趋势（Claude Code）" buckets={daily} height={180} />
      </div>

      {/* 模型消耗明细 */}
      <div className="rounded-lg border border-slate-800 bg-[#0f1623]">
        <div className="border-b border-slate-800 px-4 py-2.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
          近七日 Claude 模型消耗明细（按 message.id 去重累加）
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-[#0b101b] text-[11px] text-slate-400">
              <tr>
                <th className="px-4 py-2">Model</th>
                <th className="px-3 py-2 text-right">请求次数</th>
                <th className="px-3 py-2 text-right">Input</th>
                <th className="px-3 py-2 text-right">Output</th>
                <th className="px-3 py-2 text-right">Cache Read</th>
                <th className="px-3 py-2 text-right">Cache Write</th>
                <th className="px-4 py-2 text-right">Total</th>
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
                    当前筛选范围内暂无近七日 Claude Token 事件
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 可追溯统计口径说明 */}
      <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-4 text-xs text-slate-400">
        <div className="mb-1.5 font-semibold text-slate-200">Claude Code 统计口径说明</div>
        <p className="leading-relaxed">{data.accounting_notes.claude}</p>
      </div>
    </div>
  )
}
