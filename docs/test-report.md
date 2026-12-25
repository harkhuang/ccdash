# CCDash V1.1 测试与验收报告

- **验证环境**：Ubuntu 24.04 LTS（Linux x86_64，Python 3.12.3，tmux 3.4，Node 24.11.1）+ Windows PowerShell / Windows Terminal
- **自动化回归总览**：`pytest -v` **27/27 全部通过**（含真实隔离 `tmux -L ccdash-e2e-*` + 3 个真实 PTY 客户端端到端测试）
- **生产保护验证**：全程未终止、未向正在运行的真实 Claude / Codex 会话发送任何测试输入，未修改用户默认 tmux 配置。

## T01–T20 验收矩阵

| 编号 | 验收场景 | 验证层级 | 状态 | 实测结果与证据 |
|---|---|---|---|---|
| T01 | 空环境首次安装及启动（幂等复用、退出 DASH 不杀 AI） | 隔离集成 + 真实服务器 | 通过 | `install-remote.sh` 一次成功；`test_tmux_e2e.py` 验证首次创建 DASH、二次复用无 duplicate session、关闭 DASH 后模拟 X/Y PID 不变 |
| T02 | Claude 已有会话自动发现 | 单元测试 + 真实服务器 | 通过 | 真机 `ccdash doctor` 零重启自动发现运行中 Claude 实例及全部历史 JSONL 会话，经 `procStart` 精准核验 |
| T03 | Codex 已有会话自动发现 | 单元测试 + 真实服务器 | 通过 | 真机 `ccdash doctor` 自动发现运行中 Codex 实例（折叠 wrapper 并通过 `/proc/<pid>/fd` 锁文件精确绑定）、过滤后台 `app-server` 守护进程，并融合 rollout + SQLite 历史会话 |
| T04 | 同一项目存在多个 Claude 与 Codex | 单元测试 | 通过 | `test_t02_t03_t04_claude_and_codex_full_discovery_same_project` 覆盖同目录多 Claude/Codex 托管、非托管、历史与待关联共存 |
| T05 | 不同项目存在同名会话 | 单元测试 | 通过 | `test_t05_different_projects_same_name_no_collision` 验证按完整 `project_key` 与完整 `session_id` 严格隔离，无冲突 |
| T06 | 在线但零 Token 实例的发现 | 单元测试 + 真实服务器 | 通过 | 真机 `ccdash list --online` 准确显示零 Token 在线 Claude/Codex，且 `test_t19` 验证不扭曲今日请求数与总 Token |
| T07 | 实时消息连续三轮同步及延迟 | 单元测试（实时增量落盘） | 通过 | `test_t07_live_three_rounds_incremental_and_noise_filtering` 三轮追加均远低于 1 秒目标，穿插 `thinking`、`tool_result`、半行与两次相同“你好”均正确过滤与保留 |
| T08 | 已读未读跨 TUI 与 Web 同步 | 单元测试 + 真实 API | 通过 | `test_t08` 与 `test_web_api_and_shared_read_state_with_tui` 覆盖 10/11 竞态、旧写不覆盖、真实输入确认、重启持久化与 Web/TUI 共享 SQLite |
| T09 | 鼠标单击、双击、按钮及键盘操作 | 单元测试（输入流 + HitMap） | 通过 | `test_tui_mouse_and_input.py` 验证 OSC-777 拆包/粘包/非法拒绝、CJK 宽窄屏按钮列对齐、两终端点击不合成双击、状态单击不标已读 |
| T10 | Claude 原始终端精准跳转 | 隔离 tmux/PTY 集成 | 通过 | `test_tmux_e2e.py` 中客户端 A 精准切入模拟 Claude X（回读 pane 与 PID 一致）并按跳转前快照推进已读，B 仍留 DASH |
| T11 | Codex 原始终端精准跳转 | 隔离 tmux/PTY 集成 | 通过 | `test_tmux_e2e.py` 中客户端 A 通过 `/proc/fd` 锁核验精准切入模拟 Codex Y，B 仍留 X |
| T12 | 多终端同时共享同一 AI 会话 | 隔离 tmux/PTY 集成 | 通过 | VS Code、A、B 三个真实 PTY 同时附着 X，从 A 写入输入后 pane 与其他端均观测到实时回显 |
| T13 | F12 独立返回共享看板 | 隔离 tmux/PTY 集成 | 通过 | A、B 分别执行 `return_client_to_desk`，仅发起终端返回 `ccdash-desk`，其余终端与 VS Code 连接丝毫未变 |
| T14 | 排序刷新后跳转一致性 | 单元测试 | 通过 | `test_t09_t14_cjk_hitmap_button_alignment_and_sort_stability` 验证排序后按 `stable_key` 维持选中、消息页按钮不受首页焦点变更影响、多会话项目不代选直达 |
| T15 | 进程退出、PID 复用、目标失效 | 单元测试 + 隔离 tmux 集成 | 通过 | `test_pid_reuse_rejected_as_conflict` 与 `test_tmux_e2e.py` 验证 procStart 冲突与失效来源客户端均拒绝跳转、已读不变、写入脱敏 `jump.log` |
| T16 | SSH 断开重连 | 隔离 tmux 集成 + 真实 SSH 隧道 | 通过 | 关闭共享 DASH 后重建可正常复用且工程 PID 不变；SSH 端口转发断开重连后 `dash -Web` 自动检测重建 |
| T17 | 大型日志及大量会话性能 | 性能基准测试 | 通过 | `test_t17_large_log_and_many_sessions_performance`：60 会话 + >3MB 大型 JSONL，增量暖刷新 < 0.5s，大文件尾部读取 < 1.0s |
| T18 | Web 前端真实浏览器交互测试 | 真实浏览器实测 | 通过 | 通过 SSH 隧道在真实 Chromium 浏览器完整验收全部 7 个页面（Overview/Projects/Sessions/Inbox/Messages/Usage/Diagnostics），0 控制台错误、0 4xx/5xx、SSE 实时连接正常 |
| T19 | Token 统计准确性及重复累计检查 | 单元测试 + 真实数据核验 | 通过 | `test_t19` 验证 Claude 同 `message.id` 去重、Codex `token_count` 累计差值去重、SQLite 历史缺失明细标 `不可用` 而非 `0` |
| T20 | Windows PowerShell 远程使用全链路 | 真实 Windows PowerShell 实测 | 通过 | 已安装 `dash` 至 Windows PowerShell 5.1 与 PowerShell 7 Profile，实测 `dash -Doctor` 返回远端实时自检结果 |
