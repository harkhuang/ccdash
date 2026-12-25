# 安装与运维

## 要求
Linux 开发机：Python ≥3.11、tmux ≥3.2（`new-session -e` 需要）、Node ≥20（仅构建 Web）、已安装 `claude` 和/或 `codex`/`agy`。

## 安装
```bash
git clone https://github.com/harkhuang/ccdash.git ~/ccdash && cd ~/ccdash
bash scripts/install-remote.sh
```
脚本做四件事：建 venv 并安装 → 生成 `~/.local/bin/ccdash` → `ccdash setup`（安装 shim，并在 `~/.bashrc`/`~/.zshrc` 末尾写入一个带标记的 PATH 块）→ 构建并后台启动 Web（`127.0.0.1:18799`）。
**打开新终端后生效**，之后直接运行 `claude` / `codex` 即共享。

离线 tmux 包见 `tarpackage/`（glibc 2.31 与通用版本）。

## 日常
| 目的 | 命令 |
|---|---|
| 启动 agent | 直接 `claude` / `codex` / `agy`（参数原样透传） |
| 查看共享会话 | `ccdash ls` |
| 另一个终端加入 | `ccdash attach [名称/agent/目录片段]`（多个匹配时交互选择）|
| 脱离但不结束 | `Ctrl-b d`，或直接关终端 |
| 临时绕过共享 | `CCDASH_BYPASS=1 claude` |
| Web | `scripts/ccdash-service.sh {start|stop|restart|status}`；远程用 SSH 隧道 `-L 18799:127.0.0.1:18799` |

## 排障
- `claude` 没有共享：`type -a claude` 第一项应为 `~/.local/share/ccdash/shims/claude`；否则 `source ~/.bashrc` 或检查别的 rc 脚本是否把 PATH 重排。
- 网页里显示“未共享”：该进程不是经 shim 启动的（例如安装前就开着的终端）；退出后重新运行即可。
- 网页不能发送：agent 正停在审批/选择界面或输入框里有未提交草稿——系统故意拒绝，回终端处理。

## 卸载
`bash scripts/uninstall-remote.sh [--purge-data]`（不会终止运行中的 agent）。
