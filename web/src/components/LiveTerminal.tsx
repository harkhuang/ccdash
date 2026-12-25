import React, { useCallback, useEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { WebLinksAddon } from '@xterm/addon-web-links'
import '@xterm/xterm/css/xterm.css'
import { getWriteToken } from '../api'
import type { Session } from '../types'

interface Props {
  session: Session
  onFallbackToReader?: () => void
}

type ConnState = 'connecting' | 'connected' | 'exited' | 'error'

export const LiveTerminal: React.FC<Props> = ({ session, onFallbackToReader }) => {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const termRef = useRef<Terminal | null>(null)
  const fitRef = useRef<FitAddon | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const dimsRef = useRef<{ cols: number; rows: number }>({ cols: 120, rows: 36 })
  const [connState, setConnState] = useState<ConnState>('connecting')
  const [errorNote, setErrorNote] = useState<string>('')
  const [reconnectSeq, setReconnectSeq] = useState(0)

  const sendResize = useCallback((cols: number, rows: number, force = false) => {
    const ws = wsRef.current
    if (ws && ws.readyState === WebSocket.OPEN && cols >= 20 && rows >= 5) {
      ws.send(JSON.stringify({ type: 'resize', cols, rows, force }))
    }
  }, [])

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

    // 与原生终端一致：有选区时 Ctrl+C 复制选区，无选区时发送 SIGINT (\x03)；Ctrl+V 交由原生 paste 处理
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
    dimsRef.current = { cols: initCols, rows: initRows }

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
    setErrorNote('')

    const ws = new WebSocket(wsUrl)
    ws.binaryType = 'arraybuffer'
    wsRef.current = ws
    const encoder = new TextEncoder()
    let manualExit = false

    ws.onopen = () => {
      if (disposed) return
      setConnState('connected')
      setErrorNote('')
      window.requestAnimationFrame(() => {
        if (disposed) return
        try {
          fitAddon.fit()
          dimsRef.current = { cols: term.cols, rows: term.rows }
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
            setErrorNote(msg.message || '暂时无法打开终端')
            // 若该会话在其他独立窗口运行，无感切回对话视图，不打扰用户
            if (onFallbackToReader) {
              onFallbackToReader()
            }
          } else if (msg.type === 'exit') {
            manualExit = true
            setConnState('exited')
          }
        } catch {
          term.write(ev.data)
        }
      }
    }

    ws.onerror = () => {
      if (disposed || manualExit) return
      setConnState('error')
    }

    ws.onclose = (ev) => {
      if (disposed || manualExit) return
      if (ev.code === 4401 || ev.code === 4403 || ev.code === 4404) {
        if (ev.code === 4404 && onFallbackToReader) {
          onFallbackToReader()
          return
        }
        setConnState('error')
        setErrorNote('连接已过期，请刷新页面')
        return
      }
      setConnState('connecting')
      reconnectTimer = window.setTimeout(() => {
        if (!disposed) setReconnectSeq((n) => n + 1)
      }, 1200)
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
      dimsRef.current = { cols, rows }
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
          dimsRef.current = { cols: term.cols, rows: term.rows }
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
    <div className="relative flex min-h-0 flex-1 flex-col bg-[#0b0f14]">
      {/* 仅在重连或退出时在右上角显示极简轻提示；正常同步时 0 状态栏干扰，100% 原生沉浸体验 */}
      {connState !== 'connected' && (
        <div className="pointer-events-auto absolute right-3 top-2.5 z-20 flex items-center gap-2 rounded-md border border-slate-700/80 bg-[#131b24]/95 px-2.5 py-1 text-xs text-slate-300 shadow-lg">
          <span>
            {connState === 'connecting'
              ? '正在同步对话框…'
              : connState === 'exited'
              ? '对话已退出'
              : errorNote || '连接中断'}
          </span>
          {(connState === 'exited' || connState === 'error') && (
            <button
              type="button"
              onClick={() => setReconnectSeq((n) => n + 1)}
              className="inline-flex items-center gap-1 rounded bg-emerald-500/20 px-2 py-0.5 text-[11px] font-medium text-emerald-300 hover:bg-emerald-500/30"
            >
              <RefreshCw className="h-3 w-3" />
              重新打开
            </button>
          )}
        </div>
      )}

      <div
        onMouseDown={() => {
          sendResize(dimsRef.current.cols, dimsRef.current.rows, true)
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
