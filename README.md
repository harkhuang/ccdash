# CCDash V1.0 — 个人 AI 多 Agent 总控工作台

CCDash 是一套面向同时管理多个 **Claude Code** 与 **OpenAI Codex CLI** 会话的个人开发者总控工作台。采用**一套 Python + SQLite 数据核心、两个操作界面（Terminal TUI + Web Dashboard）**，后端统一运行在远端 Linux 开发机，Windows 本地零复杂服务依赖。

> 📘 **完整部署与配置步骤请阅读：[安装与运维手册 (docs/INSTALL.md)](docs/INSTALL.md)**

## 核心特性

- **全量 AI 会话感知**：自动发现原生 `claude` / `codex`、VS Code Remote SSH 终端、普通 SSH 终端、tmux 及历史会话，支持零 Token 在线实例与未关联进程（“待关联”）识别；内置 `ccdash doctor` 进程自检。
- **外部终端原生集成（零 ccstart）**：安装器向远端 bash/zsh 注入透明托管钩子；在任意交互终端直接敲 `claude` / `codex` 即自动进入专用 tmux 托管，完整透传环境变量、原生 CLI/skill/快捷键体验不变，退出后回到原 shell；非交互调用/脚本/IDE 直接 spawn 一律透传不拦截。
- **外部只读会话一键接管**：对未走托管的外部运行会话显示 `[只读]`，可在 TUI/Web/CLI 执行「接管」：身份核验 → SIGTERM → 超时 SIGKILL → 复核死亡 → 在托管终端原生 `resume`；`working` 状态需二次强确认，任何环节失败立即中止不双跑。
- **双 Provider 独立适配**：分别针对 Claude Code（`~/.claude/sessions/<pid>.json` + `procStart` + 项目 JSONL）与 Codex CLI（`/proc/<pid>/fd` 锁文件绑定 + rollout JSONL + 只读 SQLite 历史回退）独立建模与 Token 去重统计。
- **三维度独立状态**：运行状态（工作/等待/空闲/关闭/未知）、消息状态（醒目未读/已读）与操作能力（绿底黑粗体 `[进入]` / 灰色 `[只读]`）严格解耦，互不覆盖。
- **鼠标优先的终端工作台 (TUI)**：深色高密度界面、精确 `wcwidth` CJK 宽度 HitMap 保证按钮纵向对齐，每终端独立单/双击仲裁，支持 `J` / `N` / `R` / `M` / `F12` / `/` 搜索 / 排序 / 趋势切换。
- **多端共享与精准跳转**：基于专用 `tmux -L ccdash` 与原子 OSC-777 来源封包，支持多个终端共享同一 DASH 与同一 AI 会话，**谁点击进入谁切换，谁按 F12 谁独立返回**，执行 8 环身份校验与跳转后回读核验。
- **现代深色 Web Dashboard**：FastAPI + 500ms SSE + React/TypeScript/Tailwind，提供 Overview、Projects、Sessions、Inbox、三栏 Messages 实时消息中心、Usage 用量分析与 Diagnostics 自检页面，与 TUI 共享单调已读水位。
- **总控 Bot · 任务编排与调度**：自然语言目标由总控规划器拆成任务 DAG 草稿，确认后自动调度；支持依赖自动推进、优先级/并发上限、失败重试、人工审批门、手动完成/失败/重试/取消；每个任务在专用 tmux 原生 claude/codex 会话中执行，提示词自动注入并携带**上游依赖任务结果摘要**，随时可从 DASH `[进入]` 接管；Web「Orchestration 总控调度」页面与 `ccdash orch` CLI 全功能控制。
- **对话式总控 Bot 指挥**：Web 对话面板与 `ccdash bot chat/ask` 支持自然语言查询状态与下达指挥（暂停/恢复/取消任务图，批准/拒绝/重试/完成/失败任务，改优先级/提示词，向运行中 agent 追加补充指令）；LLM 大脑产出结构化动作并经白名单预览，**所有变更动作人工确认后才由确定性执行器落地**；模型不可用时自动降级为本地规则解析。

## 快速开始

### 1. 远端 Linux 一键安装
```bash
git clone https://github.com/harkhuang/ccdash.git ~/ccdash
cd ~/ccdash
bash scripts/install-remote.sh
```

### 2. Windows PowerShell 快捷入口安装
```powershell
git clone https://github.com/harkhuang/ccdash.git "$env:USERPROFILE\Documents\ccdash"
cd "$env:USERPROFILE\Documents\ccdash"
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -RemoteHost "<user>@<linux-host>"
```

### 3. 日常使用
- **PowerShell**：
  ```powershell
  dash             # 进入共享终端总控工作台 (TUI)
  dash -Web        # 自动建立 SSH 隧道并在浏览器打开 Web 总控工作台
  dash -Doctor     # 运行远端环境与进程发现自检
  ```
- **远端 Linux / VS Code 交互终端**（安装后新开终端或 `source ~/.bashrc` / `source ~/.zshrc` 后生效）：
  ```bash
  claude [原生参数...]   # 自动透明托管；也可 ccdash start claude 显式启动
  codex  [原生参数...]   # 自动透明托管；也可 ccdash start codex 显式启动
  ccdash takeover claude <session-id>   # 接管外部只读会话（终止旧进程后在托管终端 resume）
  ```
  说明：`ccstart` / `cxstart` 旧包装已移除；仅远端 Linux 交互式 bash/zsh 覆盖，非交互调用与本地 Windows claude 不在托管范围。

- **任务编排 / 总控 Bot 调度**（Web 服务运行时会自动后台 tick；无 Web 时用 `ccdash orch run`）：
  ```bash
  ccdash orch plan "给结算模块增加退款接口并补测试"   # 自然语言 -> DAG 草稿，确认后 activate
  ccdash orch create tasks.json                      # 声明式 JSON/YAML 任务图直接创建
  ccdash orch list / show <graph_id> / tick
  ccdash orch activate|pause|resume|cancel <graph_id>
  ccdash orch approve|reject <graph_id> <task_key>
  ccdash orch complete|fail <graph_id> <task_key> [--result/--reason ...]
  ccdash orch retry <graph_id> <task_key>
  ccdash bot ask "查看状态" / "批准 migrate" / "把 implement 优先级设为 20" --graph <gid>
  ccdash bot chat [--graph <gid>]          # 交互式总控对话（变更动作逐条确认）
  ccdash bot confirm <message_id> / cancel <message_id> / history
  ```
  Web 左侧进入 **Orchestration 总控调度** 页面：自然语言生成 DAG 草稿、可视化任务依赖与状态、审批/重试/手动完成、事件时间线。任务完成判定基于 agent 回复中的 `CCDASH_TASK_DONE` / `CCDASH_TASK_FAIL: <原因>` 标记（调度器自动追加到提示词；也可人工标记），任务图 JSON 示例见 `docs/INSTALL.md`。

## 终端工作台 (TUI) 交互速查

| 区域与操作 | 动作 |
|---|---|
| 绿色粗体 **`[进入]`** | 单击立即将发起终端精准切入原 Claude / Codex 会话 |
| 灰色 **`[只读]`** | 单击打开该会话实时消息页 |
| **运行状态**（工作/等待/空闲/关闭/未知） | 单击进入会话详情与终端诊断（不标已读） |
| **未读标记**或**会话正文** | 单击打开实时消息页；双击会话正文直达原会话 |
| **PROJECTS 工程行** | 单击进工程详情；双击仅当该工程全部候选中只有 1 条且可跳时直达 |

快捷键：`J` 进入 · `N` 下一等待 · `R` 阅读 · `M` 标已读 · `F12` 独立回看板 · `Enter` 详情 · `Esc` 返回 · `Tab` 切区/下一未读 · `/` 搜索 · `s` 排序 · `f` 筛选 · `t` 趋势周期 · `D` 自检 · `Q` 仅退出看板

## 文档索引
- [安装与运维手册](docs/INSTALL.md)
- [架构设计文档](docs/architecture.md)
- [Claude / Codex Provider 适配与统计口径说明](docs/providers.md)
- [测试与验收报告](docs/test-report.md)

## 开源协议
本项目采用 [MIT License](LICENSE) 开源。
