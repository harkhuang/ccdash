# CCDash V2 架构说明

CCDash V2 专注于单一目标：**为 Claude Code (`claude`) 提供命令行与 Web 1:1 原生同步体验，以及文件夹分组管理与 Token 流量统计**。

## 总体数据流

```
本地 Terminal ── 直接敲 claude (shim) ──┐
其他 Terminal ── ccdash attach        ──┼──▶ tmux -u -L ccdash (真实 claude 进程, window-size latest)
Web 浏览器    ── xterm.js + WS PTY    ──┘          ▲
                 FastAPI + SSE                     │ /proc + ~/.claude/sessions/<pid>.json
                 SQLite (WAL)                      └── ~/.claude/projects/*/*.jsonl (增量解析)
```

## 核心模块职责

| 模块 | 职责 |
|---|---|
| `src/ccdash/tmux_ctrl/launcher.py` | `claude` shim 入口：交互终端自动在 `-L ccdash` 启动；`--resume <sid>` 若目标已在线则直接共享接入；非交互调用（`-p`/管道/子命令）原样 `exec` 直通；支持 Web 端按需后台唤醒历史会话并自动回收超出上限的空闲唤醒会话 |
| `src/ccdash/tmux_ctrl/server.py` | 专用 `-u -L ccdash -f /dev/null` tmux 封装：关闭状态栏、启用 `window-size latest` 与 `aggressive-resize`，确保多端来回切换自动贴合当前操作端尺寸 |
| `src/ccdash/web/pty_bridge.py` | 服务端真实 PTY (`pty.openpty` + `TIOCSCTTY` + `TIOCSWINSZ`) 与 WebSocket 二进制帧双向直通桥接，UTF-8 流式透传零乱码 |
| `src/ccdash/providers/claude.py` | `/proc` 进程扫描与 `procStart` 防 PID 复用核验；JSONL 增量偏移解析；`assistant.message.usage` 按 `message.id` 去重统计 Token |
| `src/ccdash/db.py` | SQLite WAL 存储：`read_states`（单调已读水位）、`folders`（文件夹分组）、`session_preferences`（对话自定义命名、所属文件夹、回收站软删除状态）、`token_events`（去重流量事件）、`file_index_state` |
| `src/ccdash/core/service.py` & `analytics.py` | 会话状态融合、回收站软删/恢复/彻底删除、以及支持按文件夹和工程维度的纯 Claude Token 聚合 |
| `src/ccdash/web/api.py` | FastAPI REST + SSE + WebSocket PTY 接口；写接口与 WebSocket 统一校验同源 Origin 与持久化写令牌（`~/.local/share/ccdash/.web_write_token`） |
| `web/src/App.tsx` | 永久固定的全局左侧导航栏 + 乐观更新状态中心（点击即已读、文件夹与重命名、回收站） |
| `web/src/components/LiveTerminal.tsx` | 基于 `@xterm/xterm` + `FitAddon` 的沉浸式原生终端，自动适配网格尺寸与剪贴板快捷键 |
| `web/src/components/SessionsPage.tsx` & `MessagesPage.tsx` | 文件夹树拖拽分组合并、原地重命名、回收站两层删除管理、以及对话终端与文本记录切换 |
| `web/src/components/UsagePage.tsx` & `TrendChart.tsx` | 核心指标卡片、交互式悬浮 Tooltip 趋势图、文件夹分组流量占比与对话消耗排行 |

## 关键设计约定

1. **只信实时事实**：进程与会话绑定严格核验 `PID`、`procStart`、`TTY` 与 tmux `pane_tty`，绝不按目录或时间猜测。
2. **原生行为零侵入**：shim 将当前终端完整环境变量与参数显式传递给 `claude`，不修改用户全局 `~/.tmux.conf`，非交互调用直接 `os.execv` 零开销直通。
3. **两层删除与账单保真**：软删除仅写入 `trashed_at_ms` 并在需要时关闭托管 tmux 会话；彻底删除会清理磁盘 JSONL 与 SQLite 缓存，但刻意保留 `token_events` 确保历史流量统计真实准确。
4. **开机即用**：通过 `systemd --user`（`ccdash-web.service`，`Restart=always`）+ `loginctl enable-linger` 保证重启即自启常驻。
