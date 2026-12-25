import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Bot, Play, Plus, RefreshCw, Send, Square } from 'lucide-react'
import {
  askBot,
  cancelBotMessage,
  confirmBotMessage,
  createOrchGraph,
  fetchBotMessages,
  fetchOrchGraph,
  fetchOrchGraphs,
  fmtRelativeTime,
  orchGraphAction,
  orchTaskAction,
  planOrchGoal,
} from '../api'
import type { BotMessage, OrchestrationGraph, OrchestrationTask } from '../types'

const STATUS_STYLE: Record<string, string> = {
  draft: 'bg-slate-700/60 text-slate-200',
  active: 'bg-cyan-500/20 text-cyan-200',
  paused: 'bg-amber-500/20 text-amber-200',
  completed: 'bg-emerald-500/20 text-emerald-200',
  failed: 'bg-red-500/20 text-red-200',
  cancelled: 'bg-slate-600/50 text-slate-300',
  pending: 'bg-slate-700/50 text-slate-300',
  ready: 'bg-blue-500/20 text-blue-200',
  awaiting_approval: 'bg-amber-500/20 text-amber-200',
  running: 'bg-cyan-500/20 text-cyan-100',
  succeeded: 'bg-emerald-500/20 text-emerald-200',
}

const StatusChip: React.FC<{ status: string }> = ({ status }) => (
  <span className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${STATUS_STYLE[status] || 'bg-slate-700 text-slate-200'}`}>
    {status}
  </span>
)

export const OrchestrationPage: React.FC<{
  onOpenTmuxSession?: (tmuxSession: string, title?: string, provider?: 'claude' | 'codex' | 'shell', cwd?: string) => void
}> = ({ onOpenTmuxSession }) => {
  const [graphs, setGraphs] = useState<OrchestrationGraph[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<OrchestrationGraph | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const [goal, setGoal] = useState('')
  const [provider, setProvider] = useState<'claude' | 'codex'>('claude')
  const [cwd, setCwd] = useState('')
  const [graphName, setGraphName] = useState('')
  const [planning, setPlanning] = useState(false)

  const [botMessages, setBotMessages] = useState<BotMessage[]>([])
  const [botInput, setBotInput] = useState('')
  const [botProvider, setBotProvider] = useState<'claude' | 'codex'>('claude')
  const [botBusy, setBotBusy] = useState(false)
  const [botError, setBotError] = useState<string | null>(null)

  const [showSpec, setShowSpec] = useState(false)
  const [specText, setSpecText] = useState(
    JSON.stringify(
      {
        name: 'my-task-graph',
        goal: '说明目标',
        cwd: '/path/to/repo',
        provider: 'claude',
        max_concurrency: 2,
        default_timeout_s: 1800,
        tasks: [
          { key: 'design', title: '设计', prompt: '给出实现方案', depends_on: [], approval: false },
          { key: 'implement', title: '实现', prompt: '按方案实现并验证', depends_on: ['design'], priority: 1 },
        ],
      },
      null,
      2
    )
  )

  const loadList = useCallback(async () => {
    try {
      const list = await fetchOrchGraphs()
      setGraphs(list)
      setError(null)
      setSelectedId((prev) => prev || (list.length ? list[0].id : null))
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载任务图失败')
    }
  }, [])

  const loadDetail = useCallback(async (id: string) => {
    try {
      setDetail(await fetchOrchGraph(id))
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载任务图详情失败')
    }
  }, [])

  const loadBot = useCallback(async () => {
    try {
      setBotMessages(await fetchBotMessages(40))
    } catch {
      // ignore polling errors
    }
  }, [])

  useEffect(() => {
    loadList()
    loadBot()
  }, [loadList, loadBot])

  useEffect(() => {
    if (!selectedId) {
      setDetail(null)
      return
    }
    loadDetail(selectedId)
    const t = window.setInterval(() => {
      loadDetail(selectedId)
      loadList()
      loadBot()
    }, 2000)
    return () => window.clearInterval(t)
  }, [selectedId, loadDetail, loadList, loadBot])

  const handleBotSend = async () => {
    const text = botInput.trim()
    if (!text || botBusy) return
    setBotBusy(true)
    setBotError(null)
    try {
      await askBot({ text, graph_id: selectedId || undefined, provider: botProvider })
      setBotInput('')
      await loadBot()
    } catch (e) {
      setBotError(e instanceof Error ? e.message : '总控 Bot 请求失败')
    } finally {
      setBotBusy(false)
    }
  }

  const handleBotDecision = async (id: number, decision: 'confirm' | 'cancel') => {
    setBotBusy(true)
    setBotError(null)
    try {
      if (decision === 'confirm') await confirmBotMessage(id)
      else await cancelBotMessage(id)
      await loadBot()
      await loadList()
      if (selectedId) await loadDetail(selectedId)
    } catch (e) {
      setBotError(e instanceof Error ? e.message : '总控操作失败')
    } finally {
      setBotBusy(false)
    }
  }

  const selectedSummary = useMemo(() => graphs.find((g) => g.id === selectedId), [graphs, selectedId])

  const run = async (fn: () => Promise<string | void>) => {
    if (busy) return
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const msg = await fn()
      if (msg) setMessage(msg)
      await loadList()
      if (selectedId) await loadDetail(selectedId)
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }

  const handlePlan = async () => {
    if (!goal.trim()) {
      setError('请先输入目标')
      return
    }
    setPlanning(true)
    setError(null)
    setMessage(null)
    try {
      const g = await planOrchGoal({
        goal: goal.trim(),
        provider,
        cwd: cwd.trim() || undefined,
        name: graphName.trim() || undefined,
        activate: false,
      })
      setMessage(`已生成草稿任务图 ${g.id}（${g.tasks?.length ?? 0} 个任务），请检查依赖后点击「激活」`)
      await loadList()
      setSelectedId(g.id)
    } catch (e) {
      setError(e instanceof Error ? e.message : '规划失败')
    } finally {
      setPlanning(false)
    }
  }

  const handleCreateSpec = async () => {
    let spec: unknown
    try {
      spec = JSON.parse(specText)
    } catch {
      setError('任务图 JSON 解析失败')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const g = await createOrchGraph(spec, true)
      setMessage(`已创建并激活任务图 ${g.id}`)
      await loadList()
      setSelectedId(g.id)
    } catch (e) {
      setError(e instanceof Error ? e.message : '创建失败')
    } finally {
      setBusy(false)
    }
  }

  const taskActions = (t: OrchestrationTask) => {
    const gid = detail?.id || selectedId
    if (!gid) return null
    const act = (action: 'approve' | 'reject' | 'retry' | 'complete' | 'fail', payload = {}) =>
      run(async () => {
        await orchTaskAction(gid, t.task_key, action, payload)
        return `任务 ${t.task_key} 已执行 ${action}`
      })
    return (
      <div className="flex flex-wrap gap-1">
        {t.status === 'awaiting_approval' && (
          <>
            <button type="button" disabled={busy} onClick={() => act('approve')} className="rounded bg-emerald-500/20 px-2 py-0.5 text-[10px] text-emerald-200 hover:bg-emerald-500/30">
              批准
            </button>
            <button type="button" disabled={busy} onClick={() => act('reject', { reason: '人工拒绝' })} className="rounded bg-red-500/20 px-2 py-0.5 text-[10px] text-red-200 hover:bg-red-500/30">
              拒绝
            </button>
          </>
        )}
        {(t.status === 'failed' || t.status === 'cancelled') && (
          <button type="button" disabled={busy} onClick={() => act('retry')} className="rounded bg-blue-500/20 px-2 py-0.5 text-[10px] text-blue-200 hover:bg-blue-500/30">
            重试
          </button>
        )}
        {!['succeeded', 'failed', 'cancelled'].includes(t.status) && (
          <>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                const result = window.prompt('完成摘要（可选）', '') || ''
                act('complete', { result })
              }}
              className="rounded bg-emerald-500/20 px-2 py-0.5 text-[10px] text-emerald-200 hover:bg-emerald-500/30"
            >
              手动完成
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                const reason = window.prompt('失败原因（可选）', '') || ''
                act('fail', { reason })
              }}
              className="rounded bg-red-500/20 px-2 py-0.5 text-[10px] text-red-200 hover:bg-red-500/30"
            >
              手动失败
            </button>
          </>
        )}
      </div>
    )
  }

  return (
    <div className="grid h-[calc(100vh-116px)] grid-cols-12 gap-3 text-xs">
      {/* 左侧：任务图列表 + 总控规划入口 */}
      <div className="col-span-4 flex min-h-0 flex-col gap-3 overflow-y-auto">
        <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-3">
          <div className="mb-2 flex items-center justify-between">
            <div className="font-semibold text-cyan-300">总控 Bot · 自然语言生成 DAG</div>
            <span className="text-[10px] text-slate-500">规划后先存草稿，确认再激活</span>
          </div>
          <textarea
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            rows={3}
            placeholder="描述你要完成的开发目标，例如：给结算模块增加退款接口，补测试并更新文档..."
            className="w-full rounded border border-slate-700 bg-[#0b101b] p-2 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
          />
          <div className="mt-2 grid grid-cols-3 gap-2">
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value as 'claude' | 'codex')}
              className="rounded border border-slate-700 bg-[#0b101b] px-2 py-1 text-xs text-slate-200"
            >
              <option value="claude">claude</option>
              <option value="codex">codex</option>
            </select>
            <input
              value={graphName}
              onChange={(e) => setGraphName(e.target.value)}
              placeholder="图名称(可选)"
              className="rounded border border-slate-700 bg-[#0b101b] px-2 py-1 text-xs text-slate-200"
            />
            <input
              value={cwd}
              onChange={(e) => setCwd(e.target.value)}
              placeholder="工作目录(可选)"
              className="rounded border border-slate-700 bg-[#0b101b] px-2 py-1 text-xs text-slate-200"
            />
          </div>
          <button
            type="button"
            disabled={planning}
            onClick={handlePlan}
            className="mt-2 inline-flex w-full items-center justify-center gap-1.5 rounded bg-cyan-500 px-3 py-1.5 font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            <Send className="h-3.5 w-3.5" /> {planning ? '总控规划器拆解中...' : '生成任务图草稿'}
          </button>
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-3">
          <button
            type="button"
            onClick={() => setShowSpec((v) => !v)}
            className="flex w-full items-center justify-between font-semibold text-cyan-300"
          >
            <span>声明式任务图 (JSON)</span>
            <Plus className={`h-3.5 w-3.5 transition ${showSpec ? 'rotate-45' : ''}`} />
          </button>
          {showSpec && (
            <div className="mt-2 space-y-2">
              <textarea
                value={specText}
                onChange={(e) => setSpecText(e.target.value)}
                rows={12}
                spellCheck={false}
                className="w-full rounded border border-slate-700 bg-[#0b101b] p-2 font-mono text-[10px] text-slate-200 focus:border-cyan-500 focus:outline-none"
              />
              <button
                type="button"
                disabled={busy}
                onClick={handleCreateSpec}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded border border-cyan-500/50 bg-cyan-500/10 px-3 py-1.5 text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-50"
              >
                创建并激活
              </button>
            </div>
          )}
        </div>

        <div className="min-h-0 flex-1 rounded-lg border border-slate-800 bg-[#0f1623]">
          <div className="flex items-center justify-between border-b border-slate-800 px-3 py-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            <span>任务图 ({graphs.length})</span>
            <button type="button" onClick={() => loadList()} className="text-slate-400 hover:text-white">
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="divide-y divide-slate-800/70 overflow-y-auto">
            {graphs.map((g) => (
              <button
                key={g.id}
                type="button"
                onClick={() => setSelectedId(g.id)}
                className={`block w-full px-3 py-2 text-left transition ${
                  selectedId === g.id ? 'border-l-2 border-cyan-400 bg-slate-800/70' : 'hover:bg-slate-800/35'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-semibold text-slate-100">{g.name}</span>
                  <StatusChip status={g.status} />
                </div>
                <div className="mt-1 flex items-center justify-between text-[10px] text-slate-500">
                  <span className="truncate">{g.id} · {g.cwd}</span>
                  <span>{fmtRelativeTime(g.updated_at_ms)}</span>
                </div>
                {g.counts && (
                  <div className="mt-1 flex flex-wrap gap-1.5 font-mono text-[10px] text-slate-400">
                    {Object.entries(g.counts)
                      .filter(([, v]) => v > 0)
                      .map(([k, v]) => (
                        <span key={k}>{k}:{v}</span>
                      ))}
                  </div>
                )}
              </button>
            ))}
            {graphs.length === 0 && <div className="p-4 text-center text-slate-500">暂无任务图</div>}
          </div>
        </div>
      </div>

      {/* 右侧：任务图详情、调度控制与事件 */}
      <div className="col-span-8 flex min-h-0 flex-col gap-3 overflow-y-auto">
        {error && <div className="rounded border border-red-500/40 bg-red-950/30 px-3 py-2 text-xs text-red-300">{error}</div>}
        {message && <div className="rounded border border-cyan-500/40 bg-cyan-950/30 px-3 py-2 text-xs text-cyan-200">{message}</div>}
        {/* 对话式总控 Bot */}
        <div className="rounded-lg border border-cyan-500/30 bg-[#0f1623] p-3">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 font-semibold text-cyan-300">
              <Bot className="h-4 w-4" /> 总控 Bot · 对话式指挥
              <span className="font-normal text-[10px] text-slate-500">（变更动作先预览，人工确认后才执行）</span>
            </div>
            <select
              value={botProvider}
              onChange={(e) => setBotProvider(e.target.value as 'claude' | 'codex')}
              className="rounded border border-slate-700 bg-[#0b101b] px-2 py-0.5 text-[11px] text-slate-300"
            >
              <option value="claude">大脑: claude</option>
              <option value="codex">大脑: codex</option>
            </select>
          </div>
          {botError && <div className="mb-2 rounded border border-red-500/40 bg-red-950/30 px-2 py-1 text-[11px] text-red-300">{botError}</div>}
          <div className="mb-2 max-h-72 space-y-2 overflow-y-auto rounded border border-slate-800/80 bg-[#0b101b] p-2">
            {botMessages.length === 0 && (
              <div className="py-3 text-center text-[11px] text-slate-500">
                例：查看状态 / 暂停 design / 批准 migrate / 把 implement 优先级设为 20 / 给 implement 补充指令：改用 pytest
              </div>
            )}
            {botMessages.map((m) => (
              <div key={m.id} className="space-y-1">
                <div className="flex justify-end">
                  <div className="max-w-[85%] rounded bg-slate-800 px-2.5 py-1.5 text-slate-100">
                    {m.user_text}
                  </div>
                </div>
                <div className="flex justify-start">
                  <div className="max-w-[92%] rounded border border-slate-800 bg-[#111a2b] px-2.5 py-1.5 text-slate-200">
                    <div className="whitespace-pre-wrap">{m.bot_reply}</div>
                    {m.proposed_actions && m.proposed_actions.length > 0 && (
                      <div className="mt-1.5 space-y-1">
                        {m.proposed_actions.map((a, idx) => (
                          <div
                            key={idx}
                            className={`rounded border px-2 py-1 text-[10px] ${
                              a.valid
                                ? a.risk === 'high'
                                  ? 'border-amber-500/40 bg-amber-950/20 text-amber-200'
                                  : 'border-slate-700 bg-slate-800/50 text-slate-300'
                                : 'border-red-500/40 bg-red-950/20 text-red-300'
                            }`}
                          >
                            <div>
                              <span className="font-mono">{a.action}</span> · {a.summary}
                              {a.risk === 'high' && <span className="ml-1 rounded bg-amber-500/25 px-1">高风险</span>}
                              {!a.valid && <span className="ml-1">无效: {a.error}</span>}
                            </div>
                          </div>
                        ))}
                        {m.status === 'pending_confirm' && (
                          <div className="flex gap-1.5 pt-1">
                            <button
                              type="button"
                              disabled={botBusy}
                              onClick={() => handleBotDecision(m.id, 'confirm')}
                              className="rounded bg-emerald-500 px-2 py-0.5 text-[10px] font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                            >
                              确认执行
                            </button>
                            <button
                              type="button"
                              disabled={botBusy}
                              onClick={() => handleBotDecision(m.id, 'cancel')}
                              className="rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300 hover:text-white disabled:opacity-50"
                            >
                              取消
                            </button>
                          </div>
                        )}
                        {m.status === 'executed' && m.results && m.results.length > 0 && (
                          <div className="space-y-0.5 pt-1 font-mono text-[10px]">
                            {m.results.map((r, ri) => (
                              <div key={ri} className={r.ok ? 'text-emerald-300' : 'text-red-300'}>
                                {r.ok ? '✓' : '✗'} {r.summary}{r.error ? ` — ${r.error}` : ''}
                              </div>
                            ))}
                          </div>
                        )}
                        {m.status === 'cancelled' && <div className="text-[10px] text-slate-500">已取消</div>}
                      </div>
                    )}
                    <div className="mt-1 text-right font-mono text-[9px] text-slate-600">
                      #{m.id} · {m.status}
                      {m.brain_source === 'rules' ? ' · 规则降级' : ''}
                    </div>
                  </div>
                </div>
              </div>
            ))}
          </div>
          <div className="flex gap-2">
            <textarea
              value={botInput}
              onChange={(e) => setBotInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault()
                  handleBotSend()
                }
              }}
              rows={2}
              placeholder={`向总控 Bot 提问或下令（焦点任务图：${selectedId || '未选择，将汇总全部'}）...`}
              className="flex-1 rounded border border-slate-700 bg-[#0b101b] px-2 py-1.5 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
            />
            <button
              type="button"
              disabled={botBusy || !botInput.trim()}
              onClick={handleBotSend}
              className="inline-flex items-center gap-1 self-end rounded bg-cyan-500 px-3 py-1.5 font-semibold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
            >
              <Send className="h-3 w-3" /> {botBusy ? '思考中' : '发送'}
            </button>
          </div>
        </div>

        {!detail ? (
          <div className="flex flex-1 items-center justify-center rounded-lg border border-slate-800 bg-[#0f1623] text-slate-500">
            选择或创建一个任务图
          </div>
        ) : (
          <>
            <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-bold text-white">{detail.name}</span>
                  <StatusChip status={detail.status} />
                  <span className="font-mono text-[10px] text-slate-500">{detail.id}</span>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {detail.status === 'draft' && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => run(async () => (await orchGraphAction(detail.id, 'activate')).status === 'active' ? '任务图已激活，开始调度' : undefined)}
                      className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2.5 py-1 font-semibold text-slate-950 hover:bg-emerald-400"
                    >
                      <Play className="h-3 w-3" /> 激活
                    </button>
                  )}
                  {detail.status === 'active' && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => run(async () => { await orchGraphAction(detail.id, 'pause'); return '任务图已暂停' })}
                      className="inline-flex items-center gap-1 rounded border border-amber-500/50 bg-amber-500/10 px-2.5 py-1 text-amber-200 hover:bg-amber-500/20"
                    >
                      <Square className="h-3 w-3" /> 暂停
                    </button>
                  )}
                  {detail.status === 'paused' && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => run(async () => { await orchGraphAction(detail.id, 'resume'); return '任务图已恢复调度' })}
                      className="inline-flex items-center gap-1 rounded bg-cyan-500 px-2.5 py-1 font-semibold text-slate-950 hover:bg-cyan-400"
                    >
                      <Play className="h-3 w-3" /> 恢复
                    </button>
                  )}
                  {!['completed', 'failed', 'cancelled'].includes(detail.status) && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        if (!window.confirm('取消任务图会终止所有运行中任务的托管会话，确认？')) return
                        run(async () => { await orchGraphAction(detail.id, 'cancel'); return '任务图已取消' })
                      }}
                      className="rounded border border-red-500/50 bg-red-500/10 px-2.5 py-1 text-red-200 hover:bg-red-500/20"
                    >
                      取消
                    </button>
                  )}
                </div>
              </div>
              {detail.goal && <div className="mt-2 text-slate-300">目标：{detail.goal}</div>}
              <div className="mt-1 flex flex-wrap gap-3 font-mono text-[11px] text-slate-500">
                <span>cwd={detail.cwd}</span>
                <span>provider={detail.provider}</span>
                <span>max_concurrency={detail.max_concurrency}</span>
                <span>default_timeout_s={detail.default_timeout_s}</span>
                {selectedSummary && <span>任务数={selectedSummary.task_total}</span>}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0f1623]">
              <div className="border-b border-slate-800 px-3 py-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                任务 DAG ({detail.tasks?.length || 0})
              </div>
              <div className="divide-y divide-slate-800/70">
                {(detail.tasks || []).map((t) => (
                  <div key={t.task_key} className="px-3 py-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-2">
                        <span className="font-mono font-semibold text-cyan-200">{t.task_key}</span>
                        <span className="truncate text-slate-200">{t.title}</span>
                        <StatusChip status={t.status} />
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">{t.provider}</span>
                      </div>
                      {taskActions(t)}
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[10px] text-slate-500">
                      <span>deps: {(t.depends_on || []).join(', ') || '-'}</span>
                      <span>priority={t.priority}</span>
                      <span>retry={t.retry_count}/{t.max_retries}</span>
                      {t.approval_required && <span className="text-amber-300">需要审批{ t.approved ? '(已通过)' : '' }</span>}
                      {t.timeout_s > 0 && <span>timeout={t.timeout_s}s</span>}
                      {t.tmux_session && (
                        <span className="inline-flex items-center gap-1">
                          <span>tmux={t.tmux_session}/{t.tmux_pane || '-'}</span>
                          {onOpenTmuxSession && (
                            <button
                              type="button"
                              onClick={() => onOpenTmuxSession(t.tmux_session!, `${t.task_key} (${t.tmux_session})`, t.provider, t.cwd)}
                              className="rounded bg-emerald-500 px-1.5 py-0.5 font-sans text-[10px] font-bold text-slate-950 hover:bg-emerald-400"
                            >
                              [进入终端]
                            </button>
                          )}
                        </span>
                      )}
                      {t.assigned_session_id && <span>sid={t.assigned_session_id.slice(0, 12)}</span>}
                      {t.prompt_injected && <span className="text-emerald-300">prompt已注入</span>}
                    </div>
                    {t.last_error && <div className="mt-1 text-[11px] text-red-300">错误：{t.last_error}</div>}
                    {t.result_summary && (
                      <div className="mt-1 max-h-20 overflow-y-auto whitespace-pre-wrap rounded bg-[#0b101b] p-1.5 text-[11px] text-slate-300">
                        {t.result_summary}
                      </div>
                    )}
                    {!['succeeded', 'failed', 'cancelled'].includes(t.status) && t.prompt && (
                      <div className="mt-1 max-h-16 overflow-y-auto whitespace-pre-wrap text-[10px] text-slate-600">{t.prompt}</div>
                    )}
                  </div>
                ))}
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0f1623]">
              <div className="border-b border-slate-800 px-3 py-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                调度事件
              </div>
              <div className="max-h-56 space-y-1 overflow-y-auto p-3 font-mono text-[10px]">
                {[...(detail.events || [])].reverse().map((ev) => (
                  <div key={ev.id} className="flex gap-2 text-slate-400">
                    <span className="shrink-0 text-slate-600">{new Date(ev.timestamp_ms).toLocaleTimeString('zh-CN', { hour12: false })}</span>
                    <span className="shrink-0 text-cyan-400">{ev.kind}</span>
                    {ev.task_key && <span className="shrink-0 text-amber-300">[{ev.task_key}]</span>}
                    <span className="text-slate-300">{ev.message}</span>
                  </div>
                ))}
                {(!detail.events || detail.events.length === 0) && <div className="text-slate-600">暂无事件</div>}
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
