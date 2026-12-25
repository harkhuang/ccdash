# 安装与运维

## 要求
Linux 开发机：Python ≥3.11、tmux ≥3.2、Node ≥20（仅构建 Web 前端）、已安装 `claude`（Claude Code CLI）。

## 安装
```bash
git clone https://github.com/harkhuang/ccdash.git ~/ccdash && cd ~/ccdash
bash scripts/install-remote.sh
```
脚本完成四件事：创建 venv 并安装 → 生成 `~/.local/bin/ccdash` → `ccdash setup`（安装 `claude` 共享 shim 并写入 `~/.bashrc` / `~/.zshrc`）→ 构建前端并后台启动 Web 服务（`127.0.0.1:18799`）。

**打开新终端后生效**：之后按最习惯的方式直接运行 `claude`，即可在本地终端与 Web 页面 1:1 实时同步。

## 日常命令
| 目的 | 命令 |
|---|---|
| 启动 Claude | 直接运行 `claude`（参数、工作目录、环境变量原样保留） |
| 查看共享会话 | `ccdash ls` |
| 另一终端接入 | `ccdash attach [名称/目录片段]` |
| 脱离但不结束 | `Ctrl-b d`，或直接关掉终端窗口 |
| 临时绕过共享 | `CCDASH_BYPASS=1 claude` |
| Web 服务管理 | `scripts/ccdash-service.sh {start|stop|restart|status}` |

## 卸载
`bash scripts/uninstall-remote.sh [--purge-data]`（不会终止任何正在运行的 Claude 会话）。
