import React, { useMemo, useState } from 'react'
import { FolderGit2, GitBranch } from 'lucide-react'
import { fmtRelativeTime, fmtTokens } from '../api'
import type { Project, Session } from '../types'
import { ActionCapabilityButton, ProviderBadge, StatusBadge, UnreadBadge } from './StatusBadge'

interface Props {
  projects: Project[]
  sessions: Session[]
  initialProjectKey: string | null
  onOpenMessages: (s: Session) => void
  onOpenTerminal: (s: Session) => void
  onInspectSession: (s: Session) => void
}

export const ProjectsPage: React.FC<Props> = ({
  projects,
  sessions,
  initialProjectKey,
  onOpenMessages,
  onOpenTerminal,
  onInspectSession,
}) => {
  const [selectedKey, setSelectedKey] = useState<string>(initialProjectKey || projects[0]?.project_key || '')

  const activeProject = useMemo(
    () => projects.find((p) => p.project_key === selectedKey) || projects[0] || null,
    [projects, selectedKey]
  )

  const projectSessions = useMemo(
    () => (activeProject ? sessions.filter((s) => s.project_key === activeProject.project_key) : []),
    [sessions, activeProject]
  )

  const toolHotspots = useMemo(() => {
    const map: Record<string, number> = {}
    projectSessions.forEach((s) => {
      Object.entries(s.tool_stats || {}).forEach(([k, v]) => {
        map[k] = (map[k] || 0) + v
      })
    })
    return Object.entries(map).sort((a, b) => b[1] - a[1]).slice(0, 8)
  }, [projectSessions])

  const fileHotspots = useMemo(() => {
    const map: Record<string, number> = {}
    projectSessions.forEach((s) => {
      Object.entries(s.file_reads || {}).forEach(([k, v]) => {
        map[k] = (map[k] || 0) + v
      })
    })
    return Object.entries(map).sort((a, b) => b[1] - a[1]).slice(0, 8)
  }, [projectSessions])

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      {/* 左侧工程清单 */}
      <div className="rounded-lg border border-slate-800 bg-[#0f1623] lg:col-span-4">
        <div className="border-b border-slate-800 px-4 py-3 text-xs font-semibold uppercase tracking-wider text-slate-300">
          全部工程 ({projects.length})
        </div>
        <div className="max-h-[calc(100vh-190px)] divide-y divide-slate-800/60 overflow-y-auto">
          {projects.map((p) => {
            const active = activeProject?.project_key === p.project_key
            return (
              <button
                key={p.project_key}
                type="button"
                onClick={() => setSelectedKey(p.project_key)}
                className={`w-full px-4 py-3 text-left transition ${
                  active ? 'bg-slate-800/70' : 'hover:bg-slate-800/30'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-sm font-semibold text-slate-100">{p.name}</span>
                  <span className="font-mono text-xs text-indigo-300">{p.token_share_pct.toFixed(1)}%</span>
                </div>
                <div className="mt-1 truncate font-mono text-[11px] text-slate-500">{p.cwd}</div>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
                  <span className="text-slate-400">会话 {p.total_sessions} (在线 {p.online_sessions})</span>
                  <span className="text-cyan-300">Claude {p.claude_sessions}</span>
                  <span className="text-emerald-300">Codex {p.codex_sessions}</span>
                  {p.unread_count > 0 && <span className="font-semibold text-orange-400">未读 {p.unread_count}</span>}
                </div>
              </button>
            )
          })}
        </div>
      </div>

      {/* 右侧工程详情 + 全部会话 */}
      <div className="space-y-4 lg:col-span-8">
        {activeProject ? (
          <>
            <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <FolderGit2 className="h-4 w-4 text-cyan-400" />
                    <h2 className="text-base font-bold text-white">{activeProject.name}</h2>
                    {activeProject.git_branch && (
                      <span className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                        <GitBranch className="h-3 w-3" /> {activeProject.git_branch}
                      </span>
                    )}
                  </div>
                  <div className="mt-1 font-mono text-xs text-slate-400">{activeProject.cwd}</div>
                </div>
                <div className="text-right font-mono text-xs">
                  <div className="text-cyan-300">今日 {fmtTokens(activeProject.today_tokens)}</div>
                  <div className="text-slate-500">累计 {fmtTokens(activeProject.total_tokens)} · 近5m {fmtTokens(activeProject.recent_5m_tokens)}</div>
                </div>
              </div>

              <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2">
                <div className="rounded border border-slate-800/80 bg-[#0b101b] p-3">
                  <div className="mb-1.5 text-[11px] font-semibold text-slate-400">工具调用统计</div>
                  {toolHotspots.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5">
                      {toolHotspots.map(([name, cnt]) => (
                        <span key={name} className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-200">
                          {name} ×{cnt}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <span className="text-xs text-slate-500">暂无工具调用记录</span>
                  )}
                </div>
                <div className="rounded border border-slate-800/80 bg-[#0b101b] p-3">
                  <div className="mb-1.5 text-[11px] font-semibold text-slate-400">文件读取热点</div>
                  {fileHotspots.length > 0 ? (
                    <div className="space-y-1">
                      {fileHotspots.slice(0, 5).map(([fp, cnt]) => (
                        <div key={fp} className="flex justify-between gap-2 font-mono text-[11px]">
                          <span className="truncate text-slate-300" title={fp}>{fp}</span>
                          <span className={cnt >= 5 ? 'text-amber-300' : 'text-slate-500'}>{cnt}次</span>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <span className="text-xs text-slate-500">暂无文件读取记录</span>
                  )}
                </div>
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#0f1623]">
              <div className="border-b border-slate-800 px-4 py-2.5 text-xs font-semibold text-slate-300">
                本工程全部会话 ({projectSessions.length}) — 不折叠、不代选
              </div>
              <div className="divide-y divide-slate-800/60">
                {projectSessions.map((s) => (
                  <div key={s.stable_key} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs hover:bg-slate-800/30">
                    <div className="flex min-w-0 flex-1 items-center gap-2">
                      <StatusBadge status={s.status} reason={s.status_reason} onClick={() => onInspectSession(s)} />
                      <UnreadBadge unread={s.is_unread} onClick={() => onOpenMessages(s)} />
                      <ProviderBadge provider={s.provider} />
                      <ActionCapabilityButton
                        session={s}
                        onOpenTerminal={onOpenTerminal}
                        onOpenMessages={() => onOpenMessages(s)}
                        compact
                      />
                      <button
                        type="button"
                        onClick={() => onOpenMessages(s)}
                        className="min-w-0 flex-1 truncate text-left text-slate-200 hover:text-cyan-300"
                      >
                        {s.latest_summary || s.title}
                      </button>
                    </div>
                    <div className="flex shrink-0 items-center gap-3 font-mono text-[11px] text-slate-400">
                      <span>{fmtTokens(s.usage.total_tokens)}</span>
                      <span>{fmtRelativeTime(s.last_activity_ms)}</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </>
        ) : (
          <div className="rounded-lg border border-slate-800 bg-[#0f1623] p-8 text-center text-sm text-slate-500">
            暂未发现工程
          </div>
        )}
      </div>
    </div>
  )
}
