# CCDash V1.0 架构设计文档

## 1. 设计目标与总体架构

CCDash 采用 **一套 Python 数据核心 + 两个操作界面（Terminal TUI + Web Dashboard）**，全部后端与数据存储运行在远端 Linux 开发机，避免重量级微服务与额外中间件依赖。

```
Windows 本地 (PowerShell / Windows Terminal / Browser)
   ├── dash       ──SSH (-t)──▶ tmux -L ccdash (共享 DASH + 受管 Claude/Codex 会话)
   └── dash -Web  ──SSH (-L 18799:127.0.0.1:18799)──▶ FastAPI + SSE + React SPA
                                                              │
                                                              ▼
                                                CCDashService (统一数据核心)
                                    ┌─────────────────────────┼─────────────────────────┐
                                    ▼                         ▼                         ▼
                           ClaudeProvider              CodexProvider              CCDashDB (SQLite WAL)
                        (~/.claude + /proc)        (~/.codex + /proc fd)      (已读水位 / 增量偏移 / Token事件)
```

## 2. 统一领域模型与三维度解耦

在 `src/ccdash/models.py` 中明确分离：
- **核心实体**：`Provider`、`Project`、`Session`、`RuntimeInstance`、`Message`、`Turn`、`TokenUsage`、`ReadState`、`TerminalBinding`。
- **三种独立能力**：
  - `can_discover`：能发现进程或日志（包括原生非托管与待关联进程）
  - `can_read`：能阅读主日志或只读 SQLite 历史消息
  - `can_jump`：经 8 环核验后确认可安全精准进入原始终端
- **三种独立状态维度**：
  - 运行状态：`working`（绿）/ `waiting`（亮黄）/ `idle`（蓝）/ `closed`（灰）/ `unknown`（明确原因）
  - 消息状态：`is_unread`（独立橙色标记，不覆盖运行状态）
  - 操作能力：`[进入]`（绿底黑粗体）/ `[只读]`（灰）

## 3. 多终端共享 DASH 与原子来源跳转链路

### 3.1 为什么采用专用 `tmux -L ccdash` + 原子 OSC-777 封包
多个 PowerShell 终端可以同时附着到同一个共享 `ccdash-desk` 会话，但点击 `[进入]` 或按 `J` 时必须**只切换发起操作的那个终端**。

在 `src/ccdash/tmux_ctrl/server.py` 中，CCDash 仅对专用 `-L ccdash` 实例安装守卫绑定（绝不改动用户全局 `~/.tmux.conf` 或默认 tmux server）：
- 仅在 `#{==:#{session_name},ccdash-desk}` 时截获 `J`、`N`、`MouseDown1Pane`、`MouseUp1Pane`、`WheelUpPane`、`WheelDownPane`，通过 `send-keys -l` 向 DASH 发送**单条原子控制封包**：
  `\x1b]777;ccdash;<kind>;#{client_tty};<arg1>;<arg2>\x07`
- 同一封包同时携带动作、来源终端 `#{client_tty}` 与精确坐标 `(mouse_x, mouse_y)`，彻底消除来源标记与鼠标事件分步到达的交错/错配问题。
- 非 DASH 会话（Claude / Codex / shell）保持 100% 原生透传，不截获小写 `j`/`n`、中文、多行粘贴或鼠标滚轮。
- `F12` 绑定为 `ccdash _tmux-return "#{client_tty}"`，只把发起按键的终端切回共享 DASH，绝不连带切换 VS Code 或其他终端。

### 3.2 统一跳转 8 环核验 (`src/ccdash/tmux_ctrl/jump.py`)
所有进入入口（首页/项目页/详情页/消息页的 `[进入]` 按钮、正文双击、单会话项目双击、`J` 快捷键）全部汇合到 `execute_jump(service, provider, session_id, source_client)`：
1. 校验 `source_client` 存在于当前 `tmux -L ccdash list-clients`
2. 按完整 `(provider, session_id)` 唯一匹配目标（禁止索引/项目名/最近活动/唯一可跳猜测）
3. 跳转前快照 `latest_completed_msg` 已读水位
4. 实时核验目标进程 `PID` + `/proc/<pid>/stat` `procStart`（防 PID 复用）
5. 核验进程 `TTY` 与目标 tmux `pane_tty` / `pane_id` / `session_name` 一致
6. 仅对发起端执行 `tmux switch-client -c <source_client> -t <pane_id>`
7. **切换后回读校验**：重新 `list-clients` 验证实际落点与预期一致，且目标进程仍存活
8. 核验通过后才按跳转前快照单调推进已读，并写入脱敏一行式 `jump.log`

## 4. TUI 精确 HitMap 与单双击仲裁

- `src/ccdash/tui/renderer.py` 在渲染每个文本片段时基于 `wcwidth` 同步生成当前帧 `HitMap`，保证中文双宽字符、窄屏截断、缩放与刷新下 `[进入]`/`[只读]` 按钮列严格纵向对齐。
- `src/ccdash/tui/input_parser.py` 中的 `ClickArbitrator` 按 `source_client` 独立跟踪按下与待定单击：
  - 按钮与状态标签单击即时触发，不参与正文双击。
  - 正文/项目名仅在**同一终端、同一页面、同一目标、同一区域且 300ms 内**才触发双击，并销毁挂起单击，避免先开消息页误标已读再跳走。
  - 两个不同终端交错点击同一行绝不会合成双击。

## 5. 增量解析与 SQLite 单调已读存储

- `file_index_state` 记录每个 JSONL 的 `(inode, file_size, byte_offset, mtime_ns)`，仅增量读取以 `\n` 结尾的完整行，安全容忍半行落盘、截断重建与损坏行；大日志打开消息页时仅读取尾部 2MB。
- `read_states` 采用 SQLite WAL 模式 + `BEGIN IMMEDIATE` 事务，按 `(read_timestamp_ms, read_ordinal)` 严格单调前进，支持 TUI 与 Web 实时共享且旧写入永不覆盖新位置。
