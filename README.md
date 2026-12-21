# CCDash V1.0 — 个人 AI 多 Agent 总控工作台

CCDash 是一套面向同时管理多个 **Claude Code** 与 **OpenAI Codex CLI** 会话的个人开发者总控工作台。采用**一套 Python + SQLite 数据核心、两个操作界面（Terminal TUI + Web Dashboard）**，后端统一运行在远端 Linux 开发机，Windows 本地零复杂服务依赖。

> 📘 **完整部署与配置步骤请阅读：[安装与运维手册 (docs/INSTALL.md)](docs/INSTALL.md)**

## 核心特性

- **全量 AI 会话感知**：自动发现原生 `claude` / `codex`、VS Code Remote SSH 终端、普通 SSH 终端、tmux 及历史会话，支持零 Token 在线实例与未关联进程（“待关联”）识别；内置 `ccdash doctor` 进程自检。
- **双 Provider 独立适配**：分别针对 Claude Code（`~/.claude/sessions/<pid>.json` + `procStart` + 项目 JSONL）与 Codex CLI（`/proc/<pid>/fd` 锁文件绑定 + rollout JSONL + 只读 SQLite 历史回退）独立建模与 Token 去重统计。
- **三维度独立状态**：运行状态（工作/等待/空闲/关闭/未知）、消息状态（醒目未读/已读）与操作能力（绿底黑粗体 `[进入]` / 灰色 `[只读]`）严格解耦，互不覆盖。
- **鼠标优先的终端工作台 (TUI)**：深色高密度界面、精确 `wcwidth` CJK 宽度 HitMap 保证按钮纵向对齐，每终端独立单/双击仲裁，支持 `J` / `N` / `R` / `M` / `F12` / `/` 搜索 / 排序 / 趋势切换。
- **多端共享与精准跳转**：基于专用 `tmux -L ccdash` 与原子 OSC-777 来源封包，支持多个终端共享同一 DASH 与同一 AI 会话，**谁点击进入谁切换，谁按 F12 谁独立返回**，执行 8 环身份校验与跳转后回读核验。
- **现代深色 Web Dashboard**：FastAPI + 500ms SSE + React/TypeScript/Tailwind，提供 Overview、Projects、Sessions、Inbox、三栏 Messages 实时消息中心、Usage 用量分析与 Diagnostics 自检页面，与 TUI 共享单调已读水位。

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
- **远端 Linux / VS Code 工程目录**：
  ```bash
  ccdash start claude [原生参数...]   # 或快捷命令: ccstart
  ccdash start codex  [原生参数...]   # 或快捷命令: cxstart
  ```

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
