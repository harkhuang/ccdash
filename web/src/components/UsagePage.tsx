import React, { useEffect, useState } from 'react'
import { fetchAnalytics, fmtTokens } from '../api'
import type { BootstrapPayload, ModelUsageRow, Project, TrendBucket } from '../types'
import { TrendChart } from './TrendChart'

interface Props {
  data: BootstrapPayload
  projects: Project[]
}

export const UsagePage: React.FC<Props> = ({ data, projects }) => {
  const [provider, setProvider] = useState<string>('')
  const [projectKey, setProjectKey] = useState<string>('')
  const [hourly, setHourly] = useState<TrendBucket[]>(data.hourly)
  const [daily, setDaily] = useState<TrendBucket[]>(data.daily_7d)
  const [models, setModels] = useState<ModelUsageRow[]>(data.by_model)
  const [ov, setOv] = useState(data.overview)

  useEffect(() => {
    if (!provider && !projectKey) {
      setHourly(data.hourly)
      setDaily(data.daily_7d)
      setModels(data.by_model)
      setOv(data.overview)
      return
    }
    fetchAnalytics({ provider: provider || undefined, project_key: projectKey || undefined })
      .then((res) => {
        setHourly(res.hourly)
        setDaily(res.daily_7d)
        setModels(res.by_model)
        setOv(res.overview)
      })
      .catch(() => {})
  }, [provider, projectKey, data])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-[#0f1623] p-3 text-xs">
        <span className="text-slate-400">筛选维度：</span>
        <select
          value={provider}
          onChange={(e) => setProvider(e.target.value)}
          className="rounded border border-slate-700 bg-[#0b101b] px-2.5 py-1.5 text-slate-200"
        >
          <option value="">全部 AI (Claude + Codex + Agy)</option>
          <option value="claude">仅 Claude Code</option>
          <option value="codex">仅 Codex CLI</option>
          <option value="agy">仅 Antigravity (Agy)</option>
        </select>
        <select
          value={projectKey}
          onChange={(e) => setProjectKey(e.target.value)}
          className="rounded border border-slate-700 bg-[#0b101b] px-2.5 py-1.5 text-slate-200"
        >
          <option value="">全部工程</option>
          {projects.map((p) => (
            <option key={p.project_key} value={p.project_key}>
              {p.name}
            </option>
          ))}
        </select>
        <div className="ml-auto flex flex-wrap gap-4 font-mono text-[11px] text-slate-300">
          <span>今日总计: <strong className="text-cyan-300">{fmtTokens(ov.today_tokens)}</strong></span>
          <span>输入: {fmtTokens(ov.today_input_tokens)}</span>
          <span>输出: {fmtTokens(ov.today_output_tokens)}</span>
          <span>缓存读: {fmtTokens(ov.today_cache_read_tokens)}</span>
          <span>缓存写: {fmtTokens(ov.today_cache_write_tokens)}</span>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <TrendChart title="今日逐小时 Token 消耗（Claude / Codex / Agy）" buckets={hourly} height={180} />
        <TrendChart title="近七日 Token 消耗趋势（Claude / Codex / Agy）" buckets={daily} height={180} />
      </div>

      {/* 模型消耗明细 */}
      <div className="rounded-lg border border-slate-800 bg-[#0f1623]">
        <div className="border-b border-slate-800 px-4 py-2.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
          近七日按模型消耗明细（去重后单次请求累加）
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-[#0b101b] text-[11px] text-slate-400">
              <tr>
                <th className="px-4 py-2">Provider</th>
                <th className="px-3 py-2">Model</th>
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
                <tr key={`${m.provider}:${m.model}`} className="hover:bg-slate-800/30">
                  <td className="px-4 py-2 text-slate-300">{m.provider}</td>
                  <td className="px-3 py-2 text-cyan-200">{m.model}</td>
                  <td className="px-3 py-2 text-right text-slate-300">{m.requests}</td>
                  <td className="px-3 py-2 text-right text-slate-300">{fmtTokens(m.input_tokens)}</td>
                  <td className="px-3 py-2 text-right text-slate-300">{fmtTokens(m.output_tokens)}</td>
                  <td className="px-3 py-2 text-right text-emerald-300">{fmtTokens(m.cache_read_tokens)}</td>
                  <td className="px-3 py-2 text-right text-slate-400">{fmtTokens(m.cache_write_tokens)}</td>
                  <td className="px-4 py-2 text-right font-semibold text-white">{fmtTokens(m.total_tokens)}</td>
                </tr>
              ))}
              {models.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-6 text-center font-sans text-slate-500">
                    当前筛选范围内暂无近七日去重 Token 事件
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 可追溯统计口径说明 */}
      <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-4 text-xs text-slate-400">
        <div className="mb-2 font-semibold text-slate-200">统计口径与防重复累计说明</div>
        <ul className="space-y-1.5 leading-relaxed">
          <li><strong className="text-cyan-300">Claude Code：</strong>{data.accounting_notes.claude}</li>
          <li><strong className="text-emerald-300">Codex CLI：</strong>{data.accounting_notes.codex}</li>
          {data.accounting_notes.agy && (
            <li><strong className="text-violet-300">Antigravity (Agy)：</strong>{data.accounting_notes.agy}</li>
          )}
        </ul>
      </div>
    </div>
  )
}
