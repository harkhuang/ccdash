import React, { useMemo, useState } from 'react'
import { fmtTokens } from '../api'
import type { TrendBucket } from '../types'

export const TrendChart: React.FC<{
  title: string
  subtitle?: string
  buckets: TrendBucket[]
  height?: number
}> = ({ title, subtitle, buckets, height = 188 }) => {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)

  const { maxVal, sumVal, sumReqs, peakIdx } = useMemo(() => {
    let max = 0
    let sum = 0
    let reqs = 0
    let pIdx = -1
    buckets.forEach((b, i) => {
      const v = b.total_tokens || 0
      sum += v
      reqs += b.requests || 0
      if (v > max) {
        max = v
        pIdx = i
      }
    })
    return { maxVal: max, sumVal: sum, sumReqs: reqs, peakIdx: pIdx }
  }, [buckets])

  const effectiveMax = Math.max(1, maxVal)
  const labelOf = (b: TrendBucket) => b.label || (b.hour ? b.hour.slice(0, 2) : b.date || '')
  const fullLabelOf = (b: TrendBucket) =>
    b.hour ? `今日 ${b.hour}` : b.date ? b.date : b.label || ''

  const hovered = hoverIdx !== null ? buckets[hoverIdx] : null
  const plotHeight = height - 30

  return (
    <div className="rounded-xl border border-slate-800/90 bg-[#0f1623] p-4 shadow-sm">
      {/* 头部标题 + 即时悬浮详情或汇总 */}
      <div className="mb-3.5 flex min-h-[36px] flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-xs font-semibold tracking-wide text-slate-200">{title}</div>
          {subtitle && <div className="mt-0.5 text-[11px] text-slate-500">{subtitle}</div>}
        </div>

        {hovered ? (
          <div className="flex items-center gap-3 rounded-lg border border-emerald-500/30 bg-[#0b151e] px-3 py-1 font-mono text-xs">
            <span className="text-slate-300">{fullLabelOf(hovered)}</span>
            <strong className="text-emerald-300">{fmtTokens(hovered.total_tokens)}</strong>
            <span className="text-[11px] text-slate-400">{hovered.requests} 次请求</span>
            {sumVal > 0 && hovered.total_tokens > 0 && (
              <span className="text-[11px] text-cyan-300">
                {Math.round((hovered.total_tokens / sumVal) * 100)}%
              </span>
            )}
          </div>
        ) : (
          <div className="flex items-center gap-3 font-mono text-[11px] text-slate-400">
            <span>
              合计 <strong className="text-slate-200">{fmtTokens(sumVal)}</strong>
            </span>
            <span>{sumReqs} 次请求</span>
          </div>
        )}
      </div>

      {/* 绘图区：左侧 Y 轴刻度 + 水平网格线 + 自适应交互柱 */}
      <div className="flex gap-2.5">
        <div
          className="flex w-11 shrink-0 flex-col justify-between pb-6 text-right font-mono text-[10px] text-slate-500"
          style={{ height }}
        >
          <span>{maxVal > 0 ? fmtTokens(maxVal) : '0'}</span>
          <span>{maxVal > 0 ? fmtTokens(Math.round(maxVal / 2)) : ''}</span>
          <span>0</span>
        </div>

        <div className="relative flex-1" style={{ height }}>
          {/* 三条水平网格参考线 */}
          <div
            className="pointer-events-none absolute inset-x-0 top-0 flex flex-col justify-between"
            style={{ height: plotHeight }}
          >
            <div className="border-b border-dashed border-slate-800/80" />
            <div className="border-b border-dashed border-slate-800/60" />
            <div className="border-b border-slate-800" />
          </div>

          {sumVal === 0 ? (
            <div
              className="flex items-center justify-center text-xs text-slate-500"
              style={{ height: plotHeight }}
            >
              该时间段暂无流量消耗记录
            </div>
          ) : (
            <div className="relative z-10 flex h-full items-end gap-1">
              {buckets.map((b, idx) => {
                const val = b.total_tokens || 0
                const barH = val > 0 ? Math.max(4, Math.round((val / effectiveMax) * (plotHeight - 4))) : 0
                const isHover = hoverIdx === idx
                const isPeak = idx === peakIdx && val > 0
                const showLbl =
                  buckets.length <= 10 || idx === 0 || idx === buckets.length - 1 || idx % 3 === 0

                return (
                  <div
                    key={idx}
                    onMouseEnter={() => setHoverIdx(idx)}
                    onMouseLeave={() => setHoverIdx(null)}
                    className={`flex h-full flex-1 cursor-pointer flex-col items-center justify-end rounded-md px-0.5 transition ${
                      isHover ? 'bg-slate-800/45' : ''
                    }`}
                  >
                    <div
                      className="flex w-full items-end justify-center"
                      style={{ height: plotHeight }}
                    >
                      {barH > 0 ? (
                        <div
                          className={`w-full max-w-[28px] rounded-t transition-all ${
                            isHover
                              ? 'bg-gradient-to-t from-emerald-400 to-cyan-300 shadow-[0_0_12px_rgba(52,211,153,0.35)]'
                              : isPeak
                              ? 'bg-gradient-to-t from-emerald-500 to-teal-300'
                              : 'bg-gradient-to-t from-emerald-600/80 to-emerald-400/85'
                          }`}
                          style={{ height: barH }}
                        />
                      ) : (
                        <div className="h-[1px] w-full max-w-[20px] bg-slate-800/80" />
                      )}
                    </div>

                    <span
                      className={`mt-1.5 h-4 font-mono text-[10px] leading-4 ${
                        isHover ? 'font-bold text-emerald-300' : 'text-slate-500'
                      }`}
                    >
                      {showLbl || isHover ? labelOf(b) : ''}
                    </span>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
