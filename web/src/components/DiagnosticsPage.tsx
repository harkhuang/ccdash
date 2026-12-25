import React, { useEffect, useState } from 'react'
import { RefreshCw, ShieldCheck } from 'lucide-react'
import { fetchDoctor } from '../api'
import type { DoctorReport } from '../types'

export const DiagnosticsPage: React.FC = () => {
  const [report, setReport] = useState<DoctorReport | null>(null)
  const [loading, setLoading] = useState(false)

  const load = async () => {
    setLoading(true)
    try {
      setReport(await fetchDoctor())
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [])

  if (!report) {
    return <div className="py-10 text-center text-xs text-slate-500">正在运行 CCDash Doctor 自检...</div>
  }

  const d = report.discovery
  const tm = report.tmux

  return (
    <div className="space-y-4 text-xs">
      <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-[#0f1623] px-4 py-3">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-emerald-400" />
          <span className="font-semibold text-slate-100">CCDash Doctor 进程与终端绑定自检</span>
          <span className="font-mono text-slate-500">检查时间: {report.checked_at}</span>
        </div>
        <button
          type="button"
          onClick={load}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-800 px-3 py-1 text-slate-200 hover:border-cyan-500/50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} /> 重新自检
        </button>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-4 space-y-1.5">
          <div className="font-semibold text-cyan-300">OS 进程发现核对</div>
          <div className="flex justify-between"><span>Claude 活跃进程</span><span className="font-mono">{d.os_claude_procs}</span></div>
          <div className="flex justify-between"><span>Codex 交互进程</span><span className="font-mono">{d.os_codex_interactive_procs}</span></div>
          <div className="flex justify-between text-slate-500"><span>Codex 守护进程（已过滤）</span><span className="font-mono">{d.os_codex_daemon_procs_ignored}</span></div>
          <div className="flex justify-between"><span>Agy 交互进程</span><span className="font-mono">{d.os_agy_procs ?? 0}</span></div>
          <div className="flex justify-between"><span>在线会话 / 可跳 / 待关联</span><span className="font-mono">{d.online_sessions} / {d.jumpable_sessions} / {d.unlinked_processes}</span></div>
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-4 space-y-1.5">
          <div className="font-semibold text-emerald-300">专用 tmux (-L {tm.socket})</div>
          <div className="flex justify-between"><span>Server 运行</span><span className="font-mono">{tm.server_running ? '是' : '否'}</span></div>
          <div className="flex justify-between"><span>共享 DASH 存在</span><span className="font-mono">{tm.desk_exists ? '是' : '否'}</span></div>
          <div className="flex justify-between"><span>Panes / Clients</span><span className="font-mono">{tm.pane_count} / {tm.client_count}</span></div>
          {tm.desk_error && <div className="text-red-400">{tm.desk_error}</div>}
        </div>

        <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-4 space-y-1.5">
          <div className="font-semibold text-indigo-300">本地存储健康度</div>
          {Object.entries(report.storage).map(([k, ok]) => (
            <div key={k} className="flex justify-between">
              <span className="text-slate-400">{k}</span>
              <span className={`font-mono ${ok ? 'text-emerald-400' : 'text-amber-300'}`}>{ok ? 'OK' : '缺失'}</span>
            </div>
          ))}
        </div>
      </div>

      {/* 在线实例逐条核验表 */}
      <div className="rounded-lg border border-slate-800 bg-[#0f1623]">
        <div className="border-b border-slate-800 px-4 py-2.5 font-semibold text-slate-300">
          在线进程与终端绑定核验明细 ({report.online_details.length})
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead className="border-b border-slate-800 bg-[#0b101b] text-[11px] text-slate-400">
              <tr>
                <th className="px-3 py-2">Provider</th>
                <th className="px-2 py-2">PID</th>
                <th className="px-2 py-2">TTY</th>
                <th className="px-2 py-2">状态</th>
                <th className="px-2 py-2">能力</th>
                <th className="px-2 py-2">关联核验依据</th>
                <th className="px-3 py-2">跳转资格说明</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {report.online_details.map((it) => (
                <tr key={it.stable_key}>
                  <td className="px-3 py-2 font-mono">{it.provider}</td>
                  <td className="px-2 py-2 font-mono">{it.pid ?? '-'}</td>
                  <td className="px-2 py-2 font-mono text-slate-400">{it.tty ?? '-'}</td>
                  <td className="px-2 py-2">{it.status}</td>
                  <td className="px-2 py-2">
                    <span className={it.can_jump ? 'font-bold text-emerald-400' : 'text-slate-400'}>
                      {it.can_jump ? '[进入]' : '[只读]'}
                    </span>
                  </td>
                  <td className="px-2 py-2 text-slate-300">{it.association_reason}</td>
                  <td className="px-3 py-2 text-slate-400">{it.jump_reason}</td>
                </tr>
              ))}
              {report.online_details.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center text-slate-500">当前无运行中的 Claude / Codex / Agy 进程</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
