# CCDash — 多终端 + Web 1:1 原生同步 Claude Code

**只做一件事并做到极致**：你按最习惯的方式在任意 Terminal 终端里直接敲 `claude`，打开 Web 页面看到的就是**一模一样的原生 Claude 终端界面**，两边毫秒级双向实时同步（键盘输入、权限审批、快捷键、流式输出、窗口自适应全部同步），并附带纯粹的 Claude Code Token 消耗统计。

## 日常用法

```bash
bash scripts/install-remote.sh     # 一次性安装（安装 claude 共享 shim + 构建并后台启动 Web 服务）
# 打开新终端后——

claude                 # 和原来 100% 一样使用；Web 页面点开即是同一个实时同步的原生 Claude 终端
ccdash ls              # 列出当前共享中的 Claude 会话
ccdash attach [名称]    # 在另一个终端加入同一个 Claude 会话（Ctrl-b d 脱离，会话继续运行）
ccdash web             # 浏览器打开 http://127.0.0.1:18799
```

Windows 本地执行 `scripts/install-windows.ps1 -RemoteHost user@host` 后：`dash` 加入远端共享会话，`dash -Web` 自动建立 SSH 隧道并打开 Web 页面。

## 核心机制

1. **零心智负担启动**：`ccdash setup` 在 PATH 最前面放置 `claude` shim。交互式终端自动在隔离的 `tmux -u -L ccdash`（无状态栏、无快捷键劫持、`window-size latest` 动态贴合当前活动端尺寸）中运行真实 `claude`；非交互调用（`-p/--print`、管道、`--version`、`mcp` 等子命令、`CCDASH_BYPASS=1`）100% 原样 `exec` 直通。
2. **Web 1:1 原生同步终端**：Web 页面通过鉴权 WebSocket 连接服务端真实 PTY（`attach-session`）与前端 `xterm.js` 二进制直通，无论在本地 Terminal 还是在 Web 页面敲字、审批、切换模式，两边实时同步；同时保留“对话记录”视图方便翻阅历史与复制 Markdown。
3. **永久固定的左侧导航栏**：全局最左侧导航栏（`会话总览` / `同步终端 / 对话` / `Token 统计`）在任何页面跳转和按钮操作下始终保持固定。
4. **纯 Claude Token 统计**：仅针对 Claude Code（`~/.claude/projects/*/*.jsonl`）按 `message.id` 去重统计今日逐小时、近七日及各模型/工程 Token 消耗。

文档：[安装手册](docs/INSTALL.md) · [架构说明](docs/architecture.md) · [统计口径](docs/providers.md)
