import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ChevronDown,
  ChevronUp,
  Columns2,
  FolderOpen,
  Maximize2,
  Minimize2,
  Plus,
  RefreshCw,
  SquareTerminal,
  Terminal,
  Users,
  X,
} from 'lucide-react'
import { closeSharedTerminal, createSharedTerminal, fetchTerminals } from '../api'
import type { Project, Provider, SharedTerminalItem } from '../types'
import { ProviderBadge } from './StatusBadge'
import { XtermPane } from './XtermPane'

export interface OpenTerminalTab {
  tmuxSession: string
  title: string
  provider: Provider
  cwd?: string
  sshAttachCommand?: string
  localAttachCommand?: string
}

interface WorkspaceProps {
  mode: 'page' | 'drawer'
  projects: Project[]
  openTabs: OpenTerminalTab[]
  activeTabSession: string | null
  splitTabSession: string | null
  drawerExpanded?: boolean
  onSelectTab: (tmuxSession: string) => void
  onSetSplitTab: (tmuxSession: string | null) => void
  onOpenTerminal: (tab: OpenTerminalTab) => void
  onDetachTab: (tmuxSession: string) => void
  onToggleDrawerExpand?: () => void
  onCloseDrawer?: () => void
  onSwitchToFullPage?: () => void
  onRefreshGlobal?: () => void
}

export const TerminalWorkspace: React.FC<WorkspaceProps> = ({
  mode,
  projects,
  openTabs,
  activeTabSession,
  splitTabSession,
  drawerExpanded = true,
  onSelectTab,
  onSetSplitTab,
  onOpenTerminal,
  onDetachTab,
  onToggleDrawerExpand,
  onCloseDrawer,
  onSwitchToFullPage,
  onRefreshGlobal,
}) => {
  const [serverTerminals, setServerTerminals] = useState<SharedTerminalItem[]>([])
  const [defaultCwd, setDefaultCwd] = useState<string>('')
  const [loadingList, setLoadingList] = useState<boolean>(false)
  const [showCreateModal, setShowCreateModal] = useState<boolean>(false)
  const [createProvider, setCreateProvider] = useState<Provider>('shell')
  const [createCwd, setCreateCwd] = useState<string>('')
  const [createName, setCreateName] = useState<string>('')
  const [createArgs, setCreateArgs] = useState<string>('')
  const [creating, setCreating] = useState<boolean>(false)
  const [createErr, setCreateErr] = useState<string | null>(null)
  const [splitEnabled, setSplitEnabled] = useState<boolean>(Boolean(splitTabSession))

  const loadTerminals = useCallback(async () => {
    setLoadingList(true)
    try {
      const res = await fetchTerminals()
      setServerTerminals(res.terminals || [])
      if (!defaultCwd && (res.default_cwd || res.home_dir)) {
        const initPath = projects[0]?.cwd || res.default_cwd || res.home_dir
        setDefaultCwd(initPath)
        setCreateCwd((prev) => prev || initPath)
      }
    } catch {
      // ignore transient errors
    } finally {
      setLoadingList(false)
    }
  }, [defaultCwd, projects])

  useEffect(() => {
    loadTerminals()
    const timer = window.setInterval(loadTerminals, 3000)
    return () => window.clearInterval(timer)
  }, [loadTerminals])

  useEffect(() => {
    if (!createCwd && projects.length > 0 && projects[0].cwd && projects[0].cwd !== 'unknown') {
      setCreateCwd(projects[0].cwd)
    }
  }, [projects, createCwd])

  const serverBySession = useMemo(() => {
    const map = new Map<string, SharedTerminalItem>()
    serverTerminals.forEach((t) => map.set(t.tmux_session, t))
    return map
  }, [serverTerminals])

  const primarySession = activeTabSession || openTabs[0]?.tmuxSession || null
  const secondarySession = useMemo(() => {
    if (!splitEnabled) return null
    if (splitTabSession && splitTabSession !== primarySession && openTabs.some((t) => t.tmuxSession === splitTabSession)) {
      return splitTabSession
    }
    const candidate = openTabs.find((t) => t.tmuxSession !== primarySession)
    return candidate?.tmuxSession || null
  }, [splitEnabled, splitTabSession, primarySession, openTabs])

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    if (creating) return
    setCreating(true)
    setCreateErr(null)
    try {
      const extraArgs = createArgs
        .trim()
        .split(/\s+/)
        .filter(Boolean)
      const res = await createSharedTerminal({
        provider: createProvider,
        cwd: createCwd.trim() || undefined,
        args: extraArgs,
        name: createName.trim() || undefined,
      })
      const tab: OpenTerminalTab = {
        tmuxSession: res.tmux_session,
        title: `${res.provider === 'shell' ? 'Shell' : res.provider} · ${res.tmux_session}`,
        provider: res.provider,
        cwd: res.cwd,
        sshAttachCommand: res.ssh_attach_command,
        localAttachCommand: res.local_attach_command,
      }
      onOpenTerminal(tab)
      setShowCreateModal(false)
      setCreateName('')
      setCreateArgs('')
      await loadTerminals()
      onRefreshGlobal?.()
    } catch (err) {
      setCreateErr(err instanceof Error ? err.message : '创建失败')
    } finally {
      setCreating(false)
    }
  }

  const handleKillSession = async (tmuxSession: string) => {
    const info = serverBySession.get(tmuxSession)
    const peerHint =
      info && info.cli_clients > 0
        ? `\n注意：当前还有 ${info.cli_clients} 个本地/SSH 终端正在共享该会话，终止后它们将返回看板。`
        : ''
    if (!window.confirm(`确认彻底终止共享终端会话 ${tmuxSession} 吗？${peerHint}\n（若只想关掉网页视图并让它在后台继续运行，请点「仅断开」）`)) {
      return
    }
    try {
      await closeSharedTerminal(tmuxSession)
      onDetachTab(tmuxSession)
      await loadTerminals()
      onRefreshGlobal?.()
    } catch (err) {
      window.alert(err instanceof Error ? err.message : '关闭终端失败')
    }
  }

  const connectExisting = (item: SharedTerminalItem) => {
    onOpenTerminal({
      tmuxSession: item.tmux_session,
      title: `${item.project_name} (${item.tmux_session})`,
      provider: item.provider,
      cwd: item.cwd,
      sshAttachCommand: item.ssh_attach_command,
      localAttachCommand: item.local_attach_command,
    })
  }

  const toggleSplit = () => {
    const next = !splitEnabled
    setSplitEnabled(next)
    if (!next) {
      onSetSplitTab(null)
    } else {
      const other = openTabs.find((t) => t.tmuxSession !== primarySession)
      if (other) onSetSplitTab(other.tmuxSession)
    }
  }

  return (
    <div
      className={
        mode === 'page'
          ? 'flex h-[calc(100vh-104px)] min-h-[460px] flex-col gap-3'
          : 'flex h-full min-h-0 flex-col bg-[#090d16]'
      }
    >
      {/* 顶部标签栏与操作栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-t-lg border border-slate-800 bg-[#0d1421] px-3 py-1.5 text-xs">
        <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto">
          <span className="inline-flex shrink-0 items-center gap-1.5 pr-1 font-semibold text-emerald-400">
            <SquareTerminal className="h-4 w-4" />
            <span>共享终端</span>
          </span>

          {openTabs.map((tab) => {
            const isPrimary = tab.tmuxSession === primarySession
            const isSecondary = splitEnabled && tab.tmuxSession === secondarySession
            const liveInfo = serverBySession.get(tab.tmuxSession)
            return (
              <div
                key={tab.tmuxSession}
                onClick={() => {
                  if (mode === 'drawer' && !drawerExpanded) onToggleDrawerExpand?.()
                  onSelectTab(tab.tmuxSession)
                }}
                className={`group inline-flex shrink-0 cursor-pointer items-center gap-1.5 rounded border px-2.5 py-1 transition ${
                  isPrimary
                    ? 'border-emerald-500/70 bg-emerald-500/15 text-white'
                    : isSecondary
                      ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                      : 'border-slate-800 bg-[#090d16] text-slate-400 hover:border-slate-700 hover:text-slate-200'
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    liveInfo ? 'bg-emerald-400' : 'bg-slate-500'
                  }`}
                />
                <span className="max-w-[165px] truncate font-mono text-[11px]">{tab.title}</span>
                {liveInfo && liveInfo.cli_clients > 0 && (
                  <span
                    title={`${liveInfo.cli_clients} 个 SSH/本地终端正在同步共享此画面`}
                    className="rounded bg-sky-500/20 px-1 font-mono text-[9px] text-sky-300"
                  >
                    SSH×{liveInfo.cli_clients}
                  </span>
                )}
                {splitEnabled && !isPrimary && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation()
                      onSetSplitTab(tab.tmuxSession)
                    }}
                    title="放到右侧分屏显示"
                    className="rounded px-1 text-[9px] text-cyan-300 hover:bg-cyan-500/20"
                  >
                    右屏
                  </button>
                )}
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    onDetachTab(tab.tmuxSession)
                  }}
                  title="仅关闭网页标签（后台进程继续运行）"
                  className="rounded p-0.5 text-slate-500 hover:bg-slate-700/60 hover:text-white"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            )
          })}

          <button
            type="button"
            onClick={() => {
              if (mode === 'drawer' && !drawerExpanded) onToggleDrawerExpand?.()
              setShowCreateModal(true)
            }}
            className="inline-flex shrink-0 items-center gap-1 rounded bg-emerald-500 px-2.5 py-1 text-[11px] font-bold text-slate-950 transition hover:bg-emerald-400"
          >
            <Plus className="h-3.5 w-3.5" /> 新建共享终端
          </button>
        </div>

        {/* 右侧布局切换控制 */}
        <div className="flex shrink-0 items-center gap-1.5">
          {openTabs.length >= 2 && (
            <button
              type="button"
              onClick={toggleSplit}
              className={`inline-flex items-center gap-1 rounded border px-2 py-1 text-[11px] ${
                splitEnabled
                  ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-200'
                  : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:text-white'
              }`}
            >
              <Columns2 className="h-3.5 w-3.5" /> {splitEnabled ? '退出分屏' : '左右分屏'}
            </button>
          )}

          <button
            type="button"
            onClick={loadTerminals}
            title="刷新服务器上全部活跃共享终端"
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] text-slate-300 hover:text-white"
          >
            <RefreshCw className={`h-3 w-3 ${loadingList ? 'animate-spin' : ''}`} />
            <span className="hidden sm:inline">在线 {serverTerminals.length}</span>
          </button>

          {mode === 'drawer' && onSwitchToFullPage && (
            <button
              type="button"
              onClick={onSwitchToFullPage}
              title="切换到全屏共享终端工作台专页"
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] text-slate-300 hover:border-emerald-500/50 hover:text-emerald-300"
            >
              <Maximize2 className="h-3 w-3" /> 全屏页
            </button>
          )}

          {mode === 'drawer' && onToggleDrawerExpand && (
            <button
              type="button"
              onClick={onToggleDrawerExpand}
              title={drawerExpanded ? '最小化终端抽屉（保持连接不断开）' : '展开终端抽屉'}
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-1 text-[11px] text-slate-300 hover:text-white"
            >
              {drawerExpanded ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronUp className="h-3.5 w-3.5" />}
              {drawerExpanded ? '收起' : '展开'}
            </button>
          )}

          {mode === 'drawer' && onCloseDrawer && (
            <button
              type="button"
              onClick={onCloseDrawer}
              title="断开当前打开的网页终端标签并隐藏抽屉（后台 tmux 进程继续运行）"
              className="inline-flex items-center rounded border border-slate-700 bg-slate-800/80 p-1 text-slate-400 hover:text-white"
            >
              <Minimize2 className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* 主体区域 */}
      {(mode === 'page' || drawerExpanded) && (
        <div className="grid min-h-0 flex-1 grid-cols-12 gap-3">
          {/* 专页模式下左侧展示服务器全部活跃共享终端池（含终端侧打开的所有会话） */}
          {mode === 'page' && (
            <div className="col-span-12 flex max-h-[180px] flex-col overflow-hidden rounded-lg border border-slate-800 bg-[#0f1623] lg:col-span-3 lg:max-h-none">
              <div className="flex items-center justify-between border-b border-slate-800 px-3 py-2 text-[11px]">
                <span className="font-semibold uppercase tracking-wider text-slate-300">
                  主机活跃共享池 ({serverTerminals.length})
                </span>
                <span className="font-mono text-[10px] text-slate-500">CLI ↔ Web 同源</span>
              </div>
              <div className="flex-1 divide-y divide-slate-800/60 overflow-y-auto">
                {serverTerminals.length === 0 ? (
                  <div className="p-4 text-xs text-slate-500">
                    当前暂无运行中的受管终端。
                    <div className="mt-2 text-[11px] text-slate-400">
                      • 点击上方 <span className="text-emerald-400">「+ 新建共享终端」</span> 直接在网页创建（SSH 端可立即 <code className="text-cyan-300">ccdash</code> 进入）
                      <br />• 或在服务器终端运行 <code className="text-cyan-300">claude</code> / <code className="text-cyan-300">codex</code> / <code className="text-cyan-300">ccdash shell</code>，此处将自动浮现。
                    </div>
                  </div>
                ) : (
                  serverTerminals.map((item) => {
                    const active = primarySession === item.tmux_session || secondarySession === item.tmux_session
                    const isOpened = openTabs.some((t) => t.tmuxSession === item.tmux_session)
                    return (
                      <div
                        key={item.tmux_session}
                        onClick={() => connectExisting(item)}
                        className={`cursor-pointer px-3 py-2.5 text-xs transition ${
                          active
                            ? 'border-l-2 border-emerald-400 bg-slate-800/80'
                            : 'hover:bg-slate-800/35'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-1.5">
                          <div className="flex min-w-0 items-center gap-1.5">
                            <ProviderBadge provider={item.provider} />
                            <span className="truncate font-semibold text-slate-100">{item.project_name}</span>
                          </div>
                          <span
                            className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                              isOpened
                                ? 'bg-emerald-500/20 text-emerald-300'
                                : 'bg-slate-800 text-slate-300'
                            }`}
                          >
                            {isOpened ? '已接入' : '点击同屏'}
                          </span>
                        </div>
                        <div className="mt-1 truncate font-mono text-[10px] text-slate-400">
                          {item.tmux_session} · {item.current_command}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center justify-between gap-1 text-[10px] text-slate-500">
                          <span className="truncate font-mono">{item.cwd}</span>
                          {item.attached_clients > 0 && (
                            <span className="inline-flex shrink-0 items-center gap-1 text-sky-300">
                              <Users className="h-3 w-3" />
                              {item.cli_clients > 0 ? `SSH×${item.cli_clients} ` : ''}
                              {item.web_clients > 0 ? `Web×${item.web_clients}` : ''}
                            </span>
                          )}
                        </div>
                      </div>
                    )
                  })
                )}
              </div>
            </div>
          )}

          {/* 右侧 xterm.js 实例区（保留所有打开标签的 DOM 实例避免切换标签重连丢帧） */}
          <div className={mode === 'page' ? 'col-span-12 min-h-0 lg:col-span-9' : 'col-span-12 min-h-0 px-2 pb-2'}>
            {openTabs.length === 0 ? (
              <div className="flex h-full flex-col items-center justify-center rounded-lg border border-dashed border-slate-800 bg-[#0b101b] p-8 text-center">
                <Terminal className="h-10 w-10 text-emerald-400/70" />
                <div className="mt-3 text-sm font-semibold text-slate-200">
                  终端与网页 100% 双向实时共享就绪
                </div>
                <p className="mt-1.5 max-w-md text-xs text-slate-400">
                  从左侧列表点击任意已在终端打开的会话即可同屏操作，或点击下方按钮直接在网页新建终端（在 SSH 终端运行 <code className="font-mono text-cyan-300">ccdash</code> 或 <code className="font-mono text-cyan-300">ccdash attach &lt;会话名&gt;</code> 立即可同步接手）。
                </p>
                <div className="mt-4 flex flex-wrap justify-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      setCreateProvider('shell')
                      setShowCreateModal(true)
                    }}
                    className="inline-flex items-center gap-1.5 rounded bg-emerald-500 px-3.5 py-1.5 text-xs font-bold text-slate-950 hover:bg-emerald-400"
                  >
                    <Plus className="h-4 w-4" /> 新建共享 Shell 终端
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setCreateProvider('claude')
                      setShowCreateModal(true)
                    }}
                    className="inline-flex items-center gap-1.5 rounded border border-cyan-500/50 bg-cyan-500/15 px-3.5 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25"
                  >
                    <Plus className="h-4 w-4" /> 新建共享 Claude 会话
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setCreateProvider('codex')
                      setShowCreateModal(true)
                    }}
                    className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/10 px-3.5 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/20"
                  >
                    <Plus className="h-4 w-4" /> 新建共享 Codex 会话
                  </button>
                </div>
              </div>
            ) : (
              <div className={`grid h-full min-h-0 gap-2 ${secondarySession ? 'grid-cols-1 lg:grid-cols-2' : 'grid-cols-1'}`}>
                {openTabs.map((tab) => {
                  const isVis = tab.tmuxSession === primarySession || tab.tmuxSession === secondarySession
                  const live = serverBySession.get(tab.tmuxSession)
                  return (
                    <div
                      key={tab.tmuxSession}
                      className={isVis ? 'h-full min-h-0' : 'hidden'}
                    >
                      <XtermPane
                        tmuxSession={tab.tmuxSession}
                        title={tab.title}
                        provider={live?.provider || tab.provider}
                        cwd={live?.cwd || tab.cwd}
                        sshAttachCommand={live?.ssh_attach_command || tab.sshAttachCommand}
                        localAttachCommand={live?.local_attach_command || tab.localAttachCommand}
                        visible={isVis}
                        onDetachTab={() => onDetachTab(tab.tmuxSession)}
                        onKillSession={() => handleKillSession(tab.tmuxSession)}
                      />
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {/* 新建共享终端弹窗 */}
      {showCreateModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4"
          onClick={() => setShowCreateModal(false)}
        >
          <form
            onSubmit={handleCreate}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md space-y-3.5 rounded-lg border border-slate-700 bg-[#0d1421] p-5 text-xs shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-slate-800 pb-2.5">
              <div className="flex items-center gap-2 text-sm font-bold text-white">
                <SquareTerminal className="h-4 w-4 text-emerald-400" />
                <span>新建双向共享终端</span>
              </div>
              <button
                type="button"
                onClick={() => setShowCreateModal(false)}
                className="text-slate-400 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div>
              <label className="mb-1.5 block font-semibold text-slate-300">终端类型</label>
              <div className="grid grid-cols-3 gap-2">
                {(
                  [
                    { id: 'shell', label: '普通 Shell', sub: 'bash / zsh' },
                    { id: 'claude', label: 'Claude Code', sub: '原生 CLI' },
                    { id: 'codex', label: 'Codex CLI', sub: '原生 CLI' },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setCreateProvider(opt.id)}
                    className={`rounded border p-2 text-left transition ${
                      createProvider === opt.id
                        ? 'border-emerald-500 bg-emerald-500/15 text-white'
                        : 'border-slate-700 bg-[#090d16] text-slate-400 hover:border-slate-600'
                    }`}
                  >
                    <div className="font-semibold">{opt.label}</div>
                    <div className="mt-0.5 font-mono text-[10px] text-slate-500">{opt.sub}</div>
                  </button>
                ))}
              </div>
            </div>

            <div>
              <label className="mb-1 block font-semibold text-slate-300">工作目录 (cwd)</label>
              {projects.length > 0 && (
                <div className="mb-1.5 flex items-center gap-1.5">
                  <FolderOpen className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                  <select
                    value={projects.some((p) => p.cwd === createCwd) ? createCwd : ''}
                    onChange={(e) => {
                      if (e.target.value) setCreateCwd(e.target.value)
                    }}
                    className="w-full rounded border border-slate-700 bg-[#090d16] px-2 py-1 text-xs text-slate-200"
                  >
                    <option value="">从已发现工程快速选择...</option>
                    {projects
                      .filter((p) => p.cwd && p.cwd !== 'unknown')
                      .map((p) => (
                        <option key={p.project_key} value={p.cwd}>
                          {p.name} ({p.cwd})
                        </option>
                      ))}
                  </select>
                </div>
              )}
              <input
                value={createCwd}
                onChange={(e) => setCreateCwd(e.target.value)}
                placeholder="/home/dev/..."
                className="w-full rounded border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
              />
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label className="mb-1 block text-slate-400">会话别名（可选）</label>
                <input
                  value={createName}
                  onChange={(e) => setCreateName(e.target.value)}
                  placeholder="如 backend-dev"
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-slate-400">附加启动参数（可选）</label>
                <input
                  value={createArgs}
                  onChange={(e) => setCreateArgs(e.target.value)}
                  placeholder={createProvider === 'claude' ? '如 --model sonnet' : ''}
                  className="w-full rounded border border-slate-700 bg-[#090d16] px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
                />
              </div>
            </div>

            <div className="rounded border border-slate-800 bg-[#090d16] px-3 py-2 text-[11px] text-slate-400">
              创建后将在远端 <code className="font-mono text-emerald-300">tmux -L ccdash</code> 持久驻留：关闭网页不退出，你在任意 SSH 终端执行 <code className="font-mono text-cyan-300">ccdash</code> 或 <code className="font-mono text-cyan-300">ccdash attach &lt;会话名&gt;</code> 即可同步操作同一终端。
            </div>

            {createErr && (
              <div className="rounded border border-rose-500/40 bg-rose-950/30 px-3 py-1.5 text-rose-300">
                {createErr}
              </div>
            )}

            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setShowCreateModal(false)}
                className="rounded border border-slate-700 bg-slate-800 px-3 py-1.5 text-slate-300 hover:text-white"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={creating}
                className="rounded bg-emerald-500 px-4 py-1.5 font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
              >
                {creating ? '创建中...' : '立即创建并连接'}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
