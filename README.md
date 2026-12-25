# CCDash — 多终端 + Web 共享原生 Claude / Codex 会话

**只做一件事**：你照常在任意终端里直接敲 `claude` / `codex` / `agy`，这个会话就自动对**其他终端**和 **Web** 共享——
另一个终端可以 `attach` 进同一个会话，网页能实时读取对话并把消息发进同一个会话。

## 用法

```bash
bash scripts/install-remote.sh     # 一次性安装（等价于 pip 安装 + ccdash setup + 启动 Web 服务）
# 打开一个新终端，然后——

claude                 # 和原来完全一样用；背后自动跑在专用 tmux 里（无状态栏、无快捷键劫持）
ccdash ls              # 列出所有共享中的会话
ccdash attach [名称]    # 在另一个终端加入同一个会话（Ctrl-b d 脱离，会话继续运行）
ccdash web             # 浏览器打开 http://127.0.0.1:18799 ：读取对话 + 发送消息 + Token 用量
```

Windows 本地：`scripts/install-windows.ps1 -RemoteHost user@host` 后，`dash` = 加入远端共享会话，`dash -Web` = 打开网页（自动 SSH 隧道）。

## 它如何做到“原生”

- `ccdash setup` 在 PATH 最前面放一个 `claude`/`codex`/`agy` shim。shim 判断：
  - 交互式终端 → 在专用 `tmux -L ccdash` 里启动**真实**命令并 attach（保留 cwd、全部环境变量、全部参数，终端大小一致）；
  - 非交互（管道、`-p/--print`、`--version`、`mcp`/`exec` 等子命令、`CCDASH_BYPASS=1`、已在共享会话内）→ **原样 exec**，零影响。
- agent 退出 = 会话结束，回到你原来的 shell；关掉终端窗口 = 会话继续在后台，`ccdash attach` 随时回来。
- Web 通过 `/proc` + 各 CLI 自己的日志发现会话、读取对话；发送消息经 tmux bracketed-paste 投递，并以日志里真实出现的用户消息作为“已接收”确认（不自动重发）。
- 卸载：`ccdash setup --uninstall`（不影响正在运行的会话）。

## 范围（刻意保持小）

保留：共享（终端 ↔ 终端 ↔ Web）、对话阅读/发送、会话与 Token 用量。
已删除：TUI 总控看板、鼠标 HitMap、F12/跳转 8 环校验、doctor、托管登记、`ccdash start/desk/jump/list`、`ccstart/cxstart/agystart`、Overview/Projects/Inbox/Diagnostics 页面、Skill 提炼。

文档：[安装](docs/INSTALL.md) · [架构](docs/architecture.md) · [Provider 口径](docs/providers.md)
