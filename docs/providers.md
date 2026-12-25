# Claude Code 适配与 Token 统计口径说明

CCDash 专注于 **Claude Code (`claude`)** 单一 Agent 的多端原生同步与用量分析（`src/ccdash/providers/claude.py`）。

| 维度 | 数据源与实现机制 |
|---|---|
| 运行实例发现 | 扫描 `/proc` 中非僵尸 `claude` 进程，与 `~/.claude/sessions/<pid>.json` 关联 |
| 身份防复用核验 | 严格比对 `~/.claude/sessions/<pid>.json` 的 `procStart` 与 `/proc/<pid>/stat` 第 22 字段 `starttime`；不一致判定为 PID 复用冲突并标为“待关联” |
| 原生终端双向同步 | 通过进程 TTY 与专用 `tmux -u -L ccdash` pane 实时核验绑定；Web 端通过 `/api/sessions/claude/<sid>/pty` WebSocket + 真实服务端 PTY `attach-session` 与本地 Terminal 共享同一原生交互界面 |
| 运行状态映射 | 映射登记文件中的 `status`：`busy/running/streaming` → `工作`、`waiting/permission/approval` → `等待`、`idle/ready` → `空闲` |
| 主对话日志 | `~/.claude/projects/<encoded-cwd>/<sessionId>.jsonl`，增量偏移读取 |
| 消息清洗规则 | 过滤 `thinking`/`redacted_thinking`、`tool_result`、`isMeta`、`isSidechain`、系统提示与自动续接摘要；`tool_use` 折叠为工具调用摘要 |
| Token 统计口径 | 读取 `assistant.message.usage`，**按 `message.id`（回退 `requestRef`/`uuid`）去重取最大值**，防止 Claude 流式写入多条同 `message.id` 记录导致重复累加。`total = input + output + cache_read + cache_write`；`context_tokens = input + cache_read + cache_write` |
