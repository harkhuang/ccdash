import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { WebLinksAddon } from '@xterm/addon-web-links'
import { Unicode11Addon } from '@xterm/addon-unicode11'
import { WebglAddon } from '@xterm/addon-webgl'
import '@xterm/xterm/css/xterm.css'
import {
  Check,
  Copy,
  Eye,
  Lock,
  Maximize2,
  Power,
  RefreshCw,
  Trash2,
  Unlock,
  Users,
} from 'lucide-react'
import { buildTerminalWsUrl } from '../api'
import type { Provider, TerminalPeer } from '../types'
import { ProviderBadge } from './StatusBadge'

export interface XtermPaneProps {
  tmuxSession: string
  title?: string
  provider?: Provider
  cwd?: string
  sshAttachCommand?: string
  localAttachCommand?: string
  visible?: boolean
  markReadOnConnect?: boolean
  onDetachTab?: () => void
  onKillSession?: () => void
  onPeersChange?: (peers: TerminalPeer[]) => void
}

function decodeOsc52Base64(b64: string): string | null {
  try {
    const bin = window.atob(b64.trim())
    const bytes = new Uint8Array(bin.length)
    for (let i = 0; i < bin.length; i++) {
      bytes[i] = bin.charCodeAt(i)
    }
    return new TextDecoder('utf-8').decode(bytes)
  } catch {
    return null
  }
}

export const XtermPane: React.FC<XtermPaneProps> = ({
  tmuxSession,
  title,
  provider = 'shell',
  cwd,
  sshAttachCommand,
  localAttachCommand,
  visible = true,
  markReadOnConnect = true,
  onDetachTab,
  onKillSession,
  onPeersChange,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null)
  const termRef = useRef<Terminal | null>(null)
  const fitRef = useRef<FitAddon | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const readonlyRef = useRef<boolean>(false)
  const spectatorSizeRef = useRef<boolean>(false)

  const [connState, setConnState] = useState<'connecting' | 'connected' | 'exited' | 'disconnected' | 'error'>('connecting')
  const [statusMsg, setStatusMsg] = useState<string>('正在连接共享 tmux 会话...')
  const [selfTty, setSelfTty] = useState<string>('')
  const [peers, setPeers] = useState<TerminalPeer[]>([])
  const [rttMs, setRttMs] = useState<number | null>(null)
  const [readonly, setReadonly] = useState<boolean>(false)
  const [spectatorSize, setSpectatorSize] = useState<boolean>(false)
  const [reconnectSeq, setReconnectSeq] = useState<number>(0)
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false)

  const sendRawInput = useCallback((text: string) => {
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN || readonlyRef.current) return
    ws.send(new TextEncoder().encode(text))
    termRef.current?.focus()
  }, [])

  const syncMode = useCallback((nextReadonly: boolean, nextSpectatorSize: boolean) => {
    readonlyRef.current = nextReadonly
    spectatorSizeRef.current = nextSpectatorSize
    setReadonly(nextReadonly)
    setSpectatorSize(nextSpectatorSize)
    const ws = wsRef.current
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(
        JSON.stringify({
          type: 'mode',
          readonly: nextReadonly,
          spectator_size: nextSpectatorSize,
        })
      )
    }
  }, [])

  const fitAndSyncSize = useCallback((forceResize = false) => {
    const fit = fitRef.current
    const term = termRef.current
    const el = hostRef.current
    if (!fit || !term || !el || el.clientWidth < 40 || el.clientHeight < 40) return
    try {
      fit.fit()
      const ws = wsRef.current
      if (ws && ws.readyState === WebSocket.OPEN && (forceResize || !spectatorSizeRef.current)) {
        ws.send(
          JSON.stringify({
            type: 'resize',
            cols: term.cols,
            rows: term.rows,
          })
        )
      }
    } catch {
      // ignore transient layout errors
    }
  }, [])

  useEffect(() => {
    const container = hostRef.current
    if (!container) return

    const term = new Terminal({
      allowProposedApi: true,
      cursorBlink: true,
      cursorStyle: 'block',
      fontSize: 13,
      lineHeight: 1.22,
      scrollback: 10000,
      macOptionIsMeta: true,
      fontFamily: '"JetBrains Mono", "Cascadia Mono", "Fira Code", Menlo, Monaco, Consolas, "Liberation Mono", monospace',
      theme: {
        background: '#05080f',
        foreground: '#e2e8f0',
        cursor: '#10b981',
        cursorAccent: '#020617',
        selectionBackground: 'rgba(56, 189, 248, 0.28)',
        black: '#0f172a',
        red: '#f87171',
        green: '#34d399',
        yellow: '#fbbf24',
        blue: '#60a5fa',
        magenta: '#c084fc',
        cyan: '#22d3ee',
        white: '#e2e8f0',
        brightBlack: '#64748b',
        brightRed: '#fca5a5',
        brightGreen: '#6ee7b7',
        brightYellow: '#fde047',
        brightBlue: '#93c5fd',
        brightMagenta: '#d8b4fe',
        brightCyan: '#67e8f9',
        brightWhite: '#f8fafc',
      },
    })

    const fitAddon = new FitAddon()
    const webLinksAddon = new WebLinksAddon()
    const unicode11Addon = new Unicode11Addon()

    term.loadAddon(fitAddon)
    term.loadAddon(webLinksAddon)
    term.loadAddon(unicode11Addon)
    term.unicode.activeVersion = '11'

    term.open(container)

    try {
      const webgl = new WebglAddon()
      webgl.onContextLoss(() => {
        webgl.dispose()
      })
      term.loadAddon(webgl)
    } catch {
      // Canvas fallback works automatically
    }

    // OSC 52 剪贴板桥接（支持 tmux / vim / Claude 复制内容直达浏览器剪贴板）
    term.parser.registerOscHandler(52, (data: string) => {
      const idx = data.indexOf(';')
      const b64 = idx >= 0 ? data.slice(idx + 1) : data
      if (b64 && b64 !== '?') {
        const decoded = decodeOsc52Base64(b64)
        if (decoded !== null && navigator.clipboard?.writeText) {
          navigator.clipboard.writeText(decoded).catch(() => {})
        }
      }
      return true
    })

    try {
      fitAddon.fit()
    } catch {
      // ignore initial hidden fit
    }

    termRef.current = term
    fitRef.current = fitAddon

    const initCols = Math.max(40, term.cols || 120)
    const initRows = Math.max(12, term.rows || 36)
    const wsUrl = buildTerminalWsUrl(tmuxSession, {
      cols: initCols,
      rows: initRows,
      readonly: readonlyRef.current,
      spectatorSize: spectatorSizeRef.current,
      markRead: markReadOnConnect,
    })

    setConnState('connecting')
    setStatusMsg(`正在接入 tmux(${tmuxSession})...`)

    const ws = new WebSocket(wsUrl)
    ws.binaryType = 'arraybuffer'
    wsRef.current = ws
    const encoder = new TextEncoder()
    let closedIntentionally = false

    ws.onopen = () => {
      setConnState('connected')
      setStatusMsg('实时共享已建立')
      requestAnimationFrame(() => {
        fitAndSyncSize()
        if (visible) term.focus()
      })
    }

    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        term.write(new Uint8Array(ev.data))
        return
      }
      if (typeof ev.data === 'string') {
        try {
          const msg = JSON.parse(ev.data)
          if (msg.type === 'ready') {
            setSelfTty(msg.client_tty || '')
            setConnState('connected')
          } else if (msg.type === 'peers') {
            const nextPeers: TerminalPeer[] = msg.peers || []
            setPeers(nextPeers)
            onPeersChange?.(nextPeers)
          } else if (msg.type === 'mode') {
            readonlyRef.current = Boolean(msg.readonly)
            spectatorSizeRef.current = Boolean(msg.spectator_size)
            setReadonly(Boolean(msg.readonly))
            setSpectatorSize(Boolean(msg.spectator_size))
          } else if (msg.type === 'pong' && msg.ts) {
            setRttMs(Math.max(1, Date.now() - Number(msg.ts)))
          } else if (msg.type === 'exit') {
            closedIntentionally = true
            setConnState('exited')
            setStatusMsg(`终端会话已正常退出 (code=${msg.code ?? 0})`)
          } else if (msg.type === 'error') {
            closedIntentionally = true
            setConnState('error')
            setStatusMsg(msg.message || '目标终端连接异常')
          }
        } catch {
          term.write(ev.data)
        }
      }
    }

    ws.onerror = () => {
      if (!closedIntentionally) {
        setConnState('error')
        setStatusMsg('WebSocket 终端连接失败')
      }
    }

    ws.onclose = (ev) => {
      if (!closedIntentionally) {
        if (ev.code === 4401 || ev.code === 1008) {
          setConnState('error')
          setStatusMsg('鉴权未通过或跨源访问被拒绝')
        } else if (ev.code === 4404) {
          setConnState('exited')
          setStatusMsg('目标共享终端不存在或已结束')
        } else {
          setConnState('disconnected')
          setStatusMsg('网页与服务器终端连接已断开（后台 tmux 进程仍在运行，点击重连即可恢复）')
        }
      }
    }

    const dataDispose = term.onData((data) => {
      if (readonlyRef.current) return
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(encoder.encode(data))
      }
    })

    const binDispose = term.onBinary((b) => {
      if (readonlyRef.current) return
      if (ws.readyState === WebSocket.OPEN) {
        const buf = new Uint8Array(b.length)
        for (let i = 0; i < b.length; i++) buf[i] = b.charCodeAt(i) & 0xff
        ws.send(buf)
      }
    })

    let resizeTimer: number | null = null
    const ro = new ResizeObserver(() => {
      if (resizeTimer) window.clearTimeout(resizeTimer)
      resizeTimer = window.setTimeout(() => {
        fitAndSyncSize()
      }, 80)
    })
    ro.observe(container)

    const pingTimer = window.setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'ping', ts: Date.now() }))
      }
    }, 5000)

    return () => {
      closedIntentionally = true
      if (resizeTimer) window.clearTimeout(resizeTimer)
      window.clearInterval(pingTimer)
      ro.disconnect()
      dataDispose.dispose()
      binDispose.dispose()
      try {
        ws.close()
      } catch {
        // ignore
      }
      term.dispose()
      termRef.current = null
      fitRef.current = null
      wsRef.current = null
    }
  }, [tmuxSession, reconnectSeq])

  useEffect(() => {
    if (visible) {
      const t = window.setTimeout(() => {
        fitAndSyncSize()
        termRef.current?.focus()
      }, 40)
      return () => window.clearTimeout(t)
    }
  }, [visible, fitAndSyncSize])

  const cliPeers = peers.filter((p) => p.source === 'cli')
  const webPeers = peers.filter((p) => p.source === 'web')
  const cmdToCopy = localAttachCommand || `ccdash attach ${tmuxSession}`

  const handleCopyAttach = async () => {
    const full = sshAttachCommand || cmdToCopy
    try {
      await navigator.clipboard.writeText(full)
      setCopiedCmd(true)
      window.setTimeout(() => setCopiedCmd(false), 1800)
    } catch {
      window.prompt('复制终端同屏进入命令:', full)
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-md border border-slate-800 bg-[#05080f]">
      {/* 顶部协同状态与控制条 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/90 bg-[#0b101b] px-3 py-1.5 text-[11px]">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span
            className={`h-2 w-2 shrink-0 rounded-full ${
              connState === 'connected'
                ? 'bg-emerald-400 shadow-[0_0_6px_#34d399]'
                : connState === 'connecting'
                  ? 'bg-amber-400 animate-pulse'
                  : 'bg-rose-400'
            }`}
          />
          <ProviderBadge provider={provider} />
          <span className="truncate font-mono font-semibold text-slate-100">{title || tmuxSession}</span>
          {cwd && <span className="hidden max-w-[220px] truncate font-mono text-[10px] text-slate-500 lg:inline">{cwd}</span>}
          {rttMs !== null && connState === 'connected' && (
            <span className="font-mono text-[10px] text-emerald-400/90">{rttMs}ms</span>
          )}

          {/* 实时在线协同端徽章 */}
          {peers.length > 0 && (
            <div className="flex flex-wrap items-center gap-1 pl-1">
              <span className="inline-flex items-center gap-1 rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                <Users className="h-3 w-3" />
                {peers.length}端共享
              </span>
              {cliPeers.map((cp) => (
                <span
                  key={cp.client_tty}
                  title={`本地/SSH 终端正在同屏共享 (${cp.width}×${cp.height})`}
                  className="rounded border border-sky-500/35 bg-sky-500/15 px-1.5 py-0.5 font-mono text-[10px] text-sky-300"
                >
                  SSH {cp.client_tty.replace('/dev/', '')} ({cp.width}×{cp.height})
                </span>
              ))}
              {webPeers.length > 1 && (
                <span className="rounded border border-indigo-500/35 bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                  网页 ×{webPeers.length}
                </span>
              )}
              {selfTty && cliPeers.length === 0 && webPeers.length <= 1 && (
                <span className="font-mono text-[10px] text-slate-500">
                  可随时在终端执行 <code className="text-cyan-300">{cmdToCopy}</code> 同屏进入
                </span>
              )}
            </div>
          )}
        </div>

        {/* 右侧快捷控制按钮组 */}
        <div className="flex flex-wrap items-center gap-1">
          {/* 快捷按键（方便点击发送 Esc / Ctrl+C） */}
          <div className="mr-1 hidden items-center gap-1 sm:flex">
            <button
              type="button"
              disabled={readonly || connState !== 'connected'}
              onClick={() => sendRawInput('\x1b')}
              title="发送 Esc"
              className="rounded border border-slate-700/80 bg-slate-800/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-600 hover:text-white disabled:opacity-40"
            >
              Esc
            </button>
            <button
              type="button"
              disabled={readonly || connState !== 'connected'}
              onClick={() => sendRawInput('\x03')}
              title="发送中断信号 Ctrl+C"
              className="rounded border border-slate-700/80 bg-slate-800/80 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-rose-500/50 hover:text-rose-200 disabled:opacity-40"
            >
              ^C
            </button>
          </div>

          <button
            type="button"
            onClick={() => syncMode(!readonly, spectatorSize)}
            title={readonly ? '当前为旁观只读模式，点击恢复键盘输入' : '开启旁观只读锁，防止误敲键盘打断正在工作的 Agent'}
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] transition ${
              readonly
                ? 'border-amber-500/50 bg-amber-500/20 text-amber-200'
                : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:text-white'
            }`}
          >
            {readonly ? <Lock className="h-3 w-3" /> : <Unlock className="h-3 w-3" />}
            {readonly ? '只读已锁' : '可输入'}
          </button>

          <button
            type="button"
            onClick={() => {
              const next = !spectatorSize
              syncMode(readonly, next)
              if (!next) fitAndSyncSize(true)
            }}
            title={
              spectatorSize
                ? '当前不主动改变终端尺寸（保持 SSH 端行列排版），点击恢复跟随网页尺寸'
                : '当前自动跟随最近操作端尺寸（window-size latest），点击可锁定不抢占 SSH 尺寸'
            }
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] transition ${
              spectatorSize
                ? 'border-purple-500/50 bg-purple-500/20 text-purple-200'
                : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:text-white'
            }`}
          >
            {spectatorSize ? <Eye className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
            {spectatorSize ? '保持原尺寸' : '自适应尺寸'}
          </button>

          <button
            type="button"
            onClick={handleCopyAttach}
            title={`复制 SSH / 终端同屏进入命令:\n${sshAttachCommand || cmdToCopy}`}
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-0.5 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
          >
            {copiedCmd ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
            {copiedCmd ? '已复制' : 'SSH同屏命令'}
          </button>

          <button
            type="button"
            onClick={() => setReconnectSeq((n) => n + 1)}
            title="重新建立网页终端流连接（不影响后台进程）"
            className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300 hover:text-white"
          >
            <RefreshCw className="h-3 w-3" />
          </button>

          {onDetachTab && (
            <button
              type="button"
              onClick={onDetachTab}
              title="仅关闭网页标签视图（终端在后台 tmux 继续运行，SSH 与网页随时可重进）"
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800/80 px-2 py-0.5 text-[10px] text-slate-300 hover:border-slate-500 hover:text-white"
            >
              <Power className="h-3 w-3" /> 仅断开
            </button>
          )}

          {onKillSession && (
            <button
              type="button"
              onClick={onKillSession}
              title="彻底终止该共享终端会话进程"
              className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-950/30 px-1.5 py-0.5 text-[10px] text-rose-300 hover:bg-rose-500/25"
            >
              <Trash2 className="h-3 w-3" />
            </button>
          )}
        </div>
      </div>

      {/* 终端主体渲染容器 */}
      <div className="relative min-h-0 flex-1 p-1.5">
        <div ref={hostRef} className="h-full w-full overflow-hidden" />

        {connState !== 'connected' && (
          <div className="pointer-events-auto absolute inset-x-4 bottom-4 flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-700/90 bg-[#0d1421]/95 px-3.5 py-2.5 text-xs shadow-xl">
            <span className={connState === 'error' ? 'text-rose-300' : 'text-slate-200'}>{statusMsg}</span>
            <div className="flex items-center gap-2">
              {connState !== 'exited' && (
                <button
                  type="button"
                  onClick={() => setReconnectSeq((n) => n + 1)}
                  className="rounded bg-emerald-500 px-2.5 py-1 font-semibold text-slate-950 hover:bg-emerald-400"
                >
                  立即重连
                </button>
              )}
              {onDetachTab && (
                <button
                  type="button"
                  onClick={onDetachTab}
                  className="rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:text-white"
                >
                  关闭标签
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
