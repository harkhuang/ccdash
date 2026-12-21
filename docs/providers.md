# Claude Code 与 Codex CLI Provider 适配与统计口径说明

CCDash 为两个 AI CLI 建立完全独立的适配器（`src/ccdash/providers/claude.py` 与 `src/ccdash/providers/codex.py`），不假设两者共享相同文件格式或统计口径。

## 1. Claude Code Provider (`ClaudeProvider`)

经 Ubuntu 24.04 Linux 上 **Claude Code 2.1.x** 实测验证：

| 维度 | 真实数据源与实现机制 |
|---|---|
| 运行实例发现 | 扫描 `/proc` 中非僵尸 `claude` 进程，与 `~/.claude/sessions/<pid>.json` 关联 |
| 身份防复用核验 | 严格比对 `~/.claude/sessions/<pid>.json` 的 `procStart` 与 `/proc/<pid>/stat` 第 22 字段 `starttime`；不一致判定为 PID 复用冲突并标为“未知/待关联” |
| 运行状态映射 | 直接映射登记文件中的 `status`：`busy/running/streaming` → `工作`、`waiting/permission/approval` → `等待`、`idle/ready` → `空闲`；缺失或未知标 `未知` 并说明原因 |
| 主对话日志 | `~/.claude/projects/<encoded-cwd>/<sessionId>.jsonl`，增量偏移读取 |
| 消息清洗规则 | 过滤 `thinking`/`redacted_thinking`、`tool_result`、`isMeta`、`isSidechain`、系统提示与自动续接摘要；`tool_use` 折叠为工具调用摘要并提取热点读取文件；保留用户重复输入的真实消息 |
| Token 统计口径 | 读取 `assistant.message.usage`，**按 `message.id`（回退 `requestRef`/`uuid`）去重取最大值**，防止 Claude 流式写入多条同 `message.id` 记录导致重复累加。`total = input + output + cache_read + cache_write`；`context_tokens = input + cache_read + cache_write` |

## 2. OpenAI Codex CLI Provider (`CodexProvider`)

经 Ubuntu 24.04 Linux 上 **codex-cli 0.142+ / 0.172+** 实测验证：

| 维度 | 真实数据源与实现机制 |
|---|---|
| 运行实例发现 | 扫描 `/proc` 中交互式 `codex` 进程，显式排除 `app-server`、`codex-code-mode-host`、`pid-update-loop` 后台守护进程及 `<defunct>` 僵尸进程；将 `node/bun .../bin/codex` 包装进程与同 TTY 原生子进程折叠为单一逻辑实例 |
| 身份精确绑定 | 通过 `/proc/<pid>/fd` 检索打开的 `~/.codex/thread-writer-locks/<thread_id>.lock` 或 `rollout-*-<thread_id>.jsonl` 建立 OS 级精确关联；尚未持有锁文件时明确标为 **待关联**，严禁按目录或时间猜测 |
| 运行状态判断 | 结合对应 rollout JSONL 最新生命周期事件：`task_started` → `工作`、`exec_approval_request`/`apply_patch_approval_request`/`request_user_input` → `等待`、`task_complete`/`turn_aborted` → `空闲` |
| 实时日志与历史回退 | 活跃/近期会话读取 `~/.codex/sessions/**/*.jsonl`（支持 500ms 增量追尾）；rollout 已清理的历史会话只读查询 `~/.codex/state_5.sqlite`（`threads` 表）与 `~/.codex/thread_history_1.sqlite`（`thread_items` 表，`mode=ro`）实现历史阅读恢复 |
| 消息清洗规则 | 读取 `response_item:message`（`user`/`assistant`），过滤 `<environment_context>`/`<permissions instructions>`/`<AGENTS.md>` 等系统注入文本；工具调用折叠为摘要 |
| Token 统计口径 | 优先读取 `token_usage_record` 按 `response_id` 去重累加单次 `payload.usage`（注意 Codex 的 `input_tokens` 已包含 `cached_input_tokens`）；旧 rollout 回退至 `event_msg:token_count`，按 `total_token_usage` 严格递增差值计算增量，过滤重复心跳；仅存 SQLite 的历史会话保留 `tokens_used` 作为 `total_tokens`，细分项保持 `None` 并显示 **不可用**（不伪造为 0） |

## 3. 统计隔离原则

- 按完整 `(provider, session_id)` 合并日志与运行实例，绝不重复计数。
- 今日新启动但尚无模型请求的**零 Token 在线会话**会在首页展示并计入在线会话数，但不会向 `token_events` 写入虚假记录，因此不会扭曲今日请求数、总 Token、计费会话数或小时/七日趋势。
