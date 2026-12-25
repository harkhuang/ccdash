# 架构（V2：只保留共享）

```
终端 A  ──claude(shim)──┐
终端 B  ──ccdash attach─┼──▶  tmux -L ccdash : 真实 claude/codex/agy 进程  ◀── 日志 JSONL / SQLite（各 CLI 自己写）
Web     ──读日志 + paste─┘            ▲                                         │
        FastAPI + SSE                 └── /proc：pid ↔ tty ↔ tmux pane 实时绑定 ──┘
```

| 模块 | 职责 |
|---|---|
| `tmux_ctrl/launcher.py` | shim 的唯一入口 `run_agent`：直通判定 → 共享启动；`ls`/`attach`/`setup` |
| `tmux_ctrl/server.py` | 专用 socket 的 tmux 封装（`-f /dev/null`，不读用户 tmux.conf；status off） |
| `providers/{claude,codex,agy}.py` | 进程发现、日志增量解析、Token 去重口径 |
| `core/service.py` | 融合：进程 + 日志 + tmux pane 绑定 → `Session`（`can_jump=True` 即“已共享”）|
| `core/sender.py` | Web→终端投递：身份核验、屏幕状态检测（草稿/审批/忙碌）、bracketed paste、日志回执 |
| `web/api.py` | REST + SSE；写接口需同源 + 一次性写令牌 |
| `db.py` / `core/read_state.py` | SQLite：增量偏移、已读水位、Token 事件、投递记录 |

关键约定
1. **不改变 agent 行为**：整个环境变量被显式传给 tmux（避免长驻 server 的陈旧环境），启动命令不包 shell、不追加参数。
2. **直通优先**：任何不确定是否交互的情况一律直通，宁可不共享也不破坏脚本/管道。
3. **绑定只信实时事实**：pid+procStart、tty、tmux pane 一一核对；不按目录/时间猜测。
4. **发送宁拒勿错**：无法确认输入框空闲就拒绝；“已接收”以日志中出现匹配用户消息为准，绝不自动重发。
