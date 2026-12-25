# 架构说明（Claude Code 原生多端同步）

```
终端 A ── 直接敲 claude (shim) ──┐
终端 B ── ccdash attach        ──┼──▶ tmux -u -L ccdash (真实 claude 进程, window-size latest)
Web    ── xterm.js + WS PTY    ──┘          ▲
          FastAPI + SSE                     └── /proc + ~/.claude/sessions/<pid>.json + projects/*.jsonl
```

| 模块 | 职责 |
|---|---|
| `tmux_ctrl/launcher.py` | `claude` shim 入口：交互终端自动共享启动，非交互调用（`-p`、管道、子命令）100% 原样直通 |
| `tmux_ctrl/server.py` | 隔离 `-L ccdash` tmux 控制（`-u` UTF-8、无状态栏、`window-size latest` 多端自适应尺寸） |
| `web/pty_bridge.py` | 服务端真实 PTY `attach-session` ↔ WebSocket 二进制字节流双向同步桥接 |
| `providers/claude.py` | Claude Code 进程身份核验、增量 JSONL 解析、按 `message.id` Token 去重统计 |
| `core/service.py` / `analytics.py` | 会话状态融合与纯 Claude Token 趋势聚合 |
| `web/src/components/LiveTerminal.tsx` | 前端 `xterm.js` 原生终端（自适应网格、智能复制粘贴、聚焦尺寸同步、断线自动重连） |
| `web/src/App.tsx` | 永久固定的最左侧全局导航栏 + 会话总览 / 同步终端与对话 / Token 统计 |
