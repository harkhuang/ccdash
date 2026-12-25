import React from 'react'
import { fmtTokens } from '../api'
import type { TrendBucket } from '../types'

export const TrendChart: React.FC<{
  title: string
  buckets: TrendBucket[]
  height?: number
}> = ({ title, buckets, height = 148 }) => {
  const maxVal = Math.max(1, ...buckets.map((b) => b.total_tokens))
  const labelKey = (b: TrendBucket) => b.label || (b.hour ? b.hour.slice(0, 2) : b.date || '')

  return (
    <div className="rounded-lg border border-slate-800/90 bg-[#0f1623] p-4">
      <div className="mb-3 flex items-center justify-between">
        <div className="text-xs font-semibold uppercase tracking-wider text-slate-300">{title}</div>
        <div className="flex items-center gap-3 text-[11px] text-slate-400">
          <span className="inline-flex items-center gap-1">
            <span className="h-2 w-2 rounded-sm bg-cyan-400" /> Claude
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-2 w-2 rounded-sm bg-emerald-400" /> Codex
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-2 w-2 rounded-sm bg-violet-400" /> Agy
          </span>
        </div>
      </div>

      <div className="flex items-end gap-1" style={{ height }}>
        {buckets.map((b, idx) => {
          const totalH = Math.round((b.total_tokens / maxVal) * (height - 22))
          const agyTok = b.agy_tokens || 0
          const claudeH = b.total_tokens > 0 ? Math.round((b.claude_tokens / b.total_tokens) * totalH) : 0
          const agyH = b.total_tokens > 0 ? Math.round((agyTok / b.total_tokens) * totalH) : 0
          const codexH = Math.max(0, totalH - claudeH - agyH)
          const showLbl = buckets.length <= 10 || idx % 2 === 0
          return (
            <div
              key={idx}
              className="group relative flex flex-1 flex-col items-center justify-end"
              title={`${b.hour || b.date}: 总计 ${fmtTokens(b.total_tokens)} (Claude ${fmtTokens(b.claude_tokens)} / Codex ${fmtTokens(b.codex_tokens)} / Agy ${fmtTokens(agyTok)}, ${b.requests}次请求)`}
            >
              <div className="flex w-full max-w-[26px] flex-col justify-end overflow-hidden rounded-t bg-slate-800/40" style={{ height: Math.max(2, totalH) }}>
                {agyH > 0 && <div className="w-full bg-violet-400/90 transition-all group-hover:bg-violet-300" style={{ height: agyH }} />}
                {codexH > 0 && <div className="w-full bg-emerald-400/90 transition-all group-hover:bg-emerald-300" style={{ height: codexH }} />}
                {claudeH > 0 && <div className="w-full bg-cyan-400/90 transition-all group-hover:bg-cyan-300" style={{ height: claudeH }} />}
              </div>
              <span className="mt-1.5 font-mono text-[10px] text-slate-500">
                {showLbl ? labelKey(b) : ''}
              </span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
