import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Maximize2, RefreshCw, Wifi, WifiOff } from 'lucide-react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { WebLinksAddon } from '@xterm/addon-web-links'
import '@xterm/xterm/css/xterm.css'
import { getWriteToken } from '../api'
import type { Session } from '../types'

interface Props {
  session: Session
  onSwitchToReader?: () => void
}

type ConnState = 'connecting' | 'connected' | 'exited' | 'error'

export const LiveTerminal: React.FC<Props> = ({ session, onSwitchToReader }) => {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const termRef = useRef<Terminal | null>(null)
  const fitRef = useRef<FitAddon | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const [connState, setConnState] = useState<ConnState>('connecting')
  const [statusNote, setStatusNote] = useState<string>('正在连接原生 Claude 终端...')
  const [dims, setDims] = useState<{ cols: number; rows: number }>({ cols: 120, rows: 36 })
  const [reconnectSeq, setReconnectSeq] = useState(0)

  const sendResize = useCallback((cols: number, rows: number, force = false) => {
    const ws = wsRef.current
    if (ws && ws.readyState === WebSocket.OPEN && cols >= 20 && rows >= 5) {
      ws.send(JSON.stringify({ type: 'resize', cols, rows, force }))
    }
  }, [])

  const fitAndSync = useCallback(
    (force = false) => {
      const fit = fitRef.current
      const term = termRef.current
      const el = containerRef.current
      if (!fit || !term || !el || el.clientWidth < 40 || el.clientHeight < 40) return
      try {
        fit.fit()
        setDims({ cols: term.cols, rows: term.rows })
        sendResize(term.cols, term.rows, force)
      } catch {
        // ignore layout race
      }
    },
    [sendResize]
  )

  useEffect(() => {
    const el = containerRef.current
    if (!el) return

    let disposed = false
    let reconnectTimer: number | null = null
    let resizeTimer: number | null = null

    const term = new Terminal({
      cursorBlink: true,
      cursorStyle: 'bar',
      fontSize: 13.5,
      lineHeight: 1.16,
      fontFamily:
        "'JetBrains Mono', 'Cascadia Code', 'Fira Code', 'Menlo', 'Monaco', 'Consolas', 'Noto Sans Mono CJK SC', monospace",
      customGlyphs: true,
      scrollback: 10000,
      allowProposedApi: true,
      macOptionIsMeta: true,
      theme: {
        background: '#0b0f14',
        foreground: '#e5ecf2',
        cursor: '#58e1c3',
        cursorAccent: '#0b0f14',
        selectionBackground: 'rgba(88, 225, 195, 0.28)',
        black: '#151b23',
        red: '#ff7b72',
        green: '#3fb950',
        yellow: '#d29922',
        blue: '#58a6ff',
        magenta: '#bc8cff',
        cyan: '#39c5cf',
        white: '#d0d7de',
        brightBlack: '#6e7681',
        brightRed: '#ffa198',
        brightGreen: '#56d364',
        brightYellow: '#e3b341',
        brightBlue: '#79c0ff',
        brightMagenta: '#d2a8ff',
        brightCyan: '#56d4dd',
        brightWhite: '#ffffff',
      },
    })

    const fitAddon = new FitAddon()
    const linksAddon = new WebLinksAddon()
    term.loadAddon(fitAddon)
    term.loadAddon(linksAddon)
    term.open(el)

    termRef.current = term
    fitRef.current = fitAddon

    // 复制/粘贴体验与本地终端一致：有选区时 Ctrl+C 复制，无选区时发送 SIGINT (\x03)；Ctrl+V 走浏览器原生 paste（自动兼容 Bracketed Paste）
    term.attachCustomKeyEventHandler((ev: KeyboardEvent) => {
      if (ev.type !== 'keydown') return true
      const isMod = ev.ctrlKey || ev.metaKey
      if (isMod && (ev.key === 'c' || ev.key === 'C')) {
        if (ev.shiftKey || term.hasSelection()) {
          const sel = term.getSelection()
          if (sel) {
            navigator.clipboard?.writeText(sel).catch(() => {})
            term.clearSelection()
          }
          return false
        }
        return true
      }
      if (isMod && (ev.key === 'v' || ev.key === 'V')) {
        // 交由浏览器原生 paste 事件触发 xterm paste，避免额外写入 \x16
        return false
      }
      return true
    })

    try {
      fitAddon.fit()
    } catch {
      // ignore initial fit race
    }
    const initCols = Math.max(20, term.cols || 120)
    const initRows = Math.max(5, term.rows || 36)
    setDims({ cols: initCols, rows: initRows })

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const token = getWriteToken()
    const qs = new URLSearchParams({
      cols: String(initCols),
      rows: String(initRows),
      token,
    })
    const wsUrl = `${proto}//${window.location.host}/api/sessions/claude/${encodeURIComponent(
      session.session_id
    )}/pty?${qs.toString()}`

    setConnState('connecting')
    setStatusNote('正在同步原生终端画面...')

    const ws = new WebSocket(wsUrl)
    ws.binaryType = 'arraybuffer'
    wsRef.current = ws
    const encoder = new TextEncoder()
    let manualExit = false

    ws.onopen = () => {
      if (disposed) return
      setConnState('connected')
      setStatusNote('与本地 Terminal 实时双向同步中')
      window.requestAnimationFrame(() => {
        if (disposed) return
        try {
          fitAddon.fit()
          setDims({ cols: term.cols, rows: term.rows })
          ws.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows, force: true }))
          term.focus()
        } catch {
          // ignore
        }
      })
    }

    ws.onmessage = (ev) => {
      if (disposed) return
      if (ev.data instanceof ArrayBuffer) {
        term.write(new Uint8Array(ev.data))
        return
      }
      if (typeof ev.data === 'string') {
        try {
          const msg = JSON.parse(ev.data)
          if (msg.type === 'error') {
            manualExit = true
            setConnState('error')
            setStatusNote(msg.message || '无法连接原生终端')
          } else if (msg.type === 'exit') {
            manualExit = true
            setConnState('exited')
            setStatusNote(msg.reason || 'Claude 终端会话已退出')
          }
        } catch {
          term.write(ev.data)
        }
      }
    }

    ws.onerror = () => {
      if (disposed || manualExit) return
      setConnState('error')
      setStatusNote('同步连接中断')
    }

    ws.onclose = (ev) => {
      if (disposed || manualExit) return
      if (ev.code === 4401 || ev.code === 4403 || ev.code === 4404) {
        setConnState('error')
        setStatusNote(ev.code === 4404 ? '该会话已结束或未开启共享' : '终端连接鉴权失败，请刷新页面')
        return
      }
      setConnState('connecting')
      setStatusNote('连接断开，正在自动重连...')
      reconnectTimer = window.setTimeout(() => {
        if (!disposed) setReconnectSeq((n) => n + 1)
      }, 1500)
    }

    const dataDisp = term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(encoder.encode(data))
      }
    })

    const binDisp = term.onBinary((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        const bytes = new Uint8Array(data.length)
        for (let i = 0; i < data.length; i += 1) {
          bytes[i] = data.charCodeAt(i) & 0xff
        }
        ws.send(bytes)
      }
    })

    const resizeDisp = term.onResize(({ cols, rows }) => {
      setDims({ cols, rows })
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'resize', cols, rows }))
      }
    })

    const ro = new ResizeObserver(() => {
      if (resizeTimer) window.clearTimeout(resizeTimer)
      resizeTimer = window.setTimeout(() => {
        if (!disposed) {
          try {
            fitAddon.fit()
          } catch {
            // ignore
          }
        }
      }, 50)
    })
    ro.observe(el)

    // 字体加载完成后再校准一次字符网格
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => {
        if (!disposed) {
          try {
            fitAddon.fit()
          } catch {
            // ignore
          }
        }
      })
    }

    const onWindowFocus = () => {
      if (!disposed && ws.readyState === WebSocket.OPEN) {
        try {
          fitAddon.fit()
          ws.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows, force: true }))
        } catch {
          // ignore
        }
      }
    }
    window.addEventListener('focus', onWindowFocus)

    return () => {
      disposed = true
      window.removeEventListener('focus', onWindowFocus)
      if (reconnectTimer) window.clearTimeout(reconnectTimer)
      if (resizeTimer) window.clearTimeout(resizeTimer)
      ro.disconnect()
      dataDisp.dispose()
      binDisp.dispose()
      resizeDisp.dispose()
      try {
        ws.close()
      } catch {
        // ignore
      }
      wsRef.current = null
      termRef.current = null
      fitRef.current = null
      term.dispose()
    }
  }, [session.session_id, reconnectSeq])

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-[#0b0f14]">
      {/* 极简原生终端同步状态栏 */}
      <div className="flex h-8 shrink-0 items-center justify-between border-b border-[#1e2731] bg-[#0e141b] px-3 text-[12px] text-[#8fa1b0]">
        <div className="flex min-w-0 items-center gap-2">
          {connState === 'connected' ? (
            <Wifi className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
          ) : (
            <WifiOff className="h-3.5 w-3.5 shrink-0 text-amber-400" />
          )}
          <span
            className={`truncate ${
              connState === 'connected'
                ? 'text-emerald-300'
                : connState === 'error'
                ? 'text-rose-300'
                : 'text-amber-300'
            }`}
          >
            {statusNote}
          </span>
          {session.terminal.tmux_session && (
            <span className="hidden font-mono text-[11px] text-[#647687] sm:inline">
              · {session.terminal.tmux_session} ({dims.cols}×{dims.rows})
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            onClick={() => {
              fitAndSync(true)
              termRef.current?.focus()
            }}
            className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11.5px] text-[#9fb1c1] hover:bg-[#1a2430] hover:text-white"
            title="将终端画面尺寸适配到当前网页窗口"
          >
            <Maximize2 className="h-3 w-3" />
            <span>适配屏幕</span>
          </button>
          <button
            type="button"
            onClick={() => setReconnectSeq((n) => n + 1)}
            className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11.5px] text-[#9fb1c1] hover:bg-[#1a2430] hover:text-white"
            title="重新连接原生终端"
          >
            <RefreshCw className="h-3 w-3" />
            <span>重连</span>
          </button>
          {(connState === 'exited' || connState === 'error') && onSwitchToReader && (
            <button
              type="button"
              onClick={onSwitchToReader}
              className="rounded bg-[#1a2d34] px-2 py-0.5 text-[11.5px] font-medium text-[#58e1c3] hover:bg-[#223b44]"
            >
              查看历史对话记录
            </button>
          )}
        </div>
      </div>

      {/* 1:1 原生 xterm 容器（外层留白，内层 0-padding 供 FitAddon 精确测量像素网格，绝不切底边） */}
      <div
        onMouseDown={() => {
          sendResize(dims.cols, dims.rows, true)
        }}
        className="min-h-0 flex-1 overflow-hidden px-2 py-1.5"
      >
        <div
          ref={containerRef}
          data-testid="live-terminal-canvas"
          className="live-xterm-mount h-full w-full overflow-hidden"
        />
      </div>
    </div>
  )
}
