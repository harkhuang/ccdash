# CCDash V1.1 安装与运维手册

本手册指导你在 **远端 Linux 开发机（服务端）** 与 **本地 Windows（客户端）** 上从零部署、配置、验证及维护 CCDash。

---

## 1. 环境要求

### 远端 Linux 开发机（后端、TUI、Web 与会话均运行于此）
| 组件 | 最低要求 | 推荐版本 |
|---|---|---|
| 操作系统 | Ubuntu 22.04 / Debian 12 / 任意主流 Linux | Ubuntu 24.04 LTS |
| Python | 3.11+（含 `venv` 与 `sqlite3`） | Python 3.12+（推荐安装 `uv`） |
| tmux | 3.0+ | tmux 3.4+ |
| Node.js | 20+（仅构建 Web 前端需要） | Node 22 / 24 LTS |
| AI CLI | Claude Code 和/或 OpenAI Codex CLI | 最新稳定版 |

### 本地 Windows 客户端
- Windows 10 / 11
- PowerShell 5.1 或 PowerShell 7+（推荐搭配 **Windows Terminal** 以获得完整鼠标、真彩色与中文渲染体验）
- OpenSSH Client（Windows 内置 `ssh` 命令）
- 现代浏览器（Chrome / Edge，用于访问 Web 工作台）

---

## 2. 前置准备：配置 SSH 免密登录

为了在 Windows PowerShell 中直接执行 `dash` 和 `dash -Web` 而无需重复输入密码，请先确保免密 SSH 可用：

1. 在 Windows PowerShell 中检查或生成密钥：
   ```powershell
   if (-not (Test-Path "$env:USERPROFILE\.ssh\id_ed25519")) {
       ssh-keygen -t ed25519 -C "ccdash-client"
   }
   ```
2. 将公钥写入远端 Linux 服务器的 `~/.ssh/authorized_keys`：
   ```powershell
   type "$env:USERPROFILE\.ssh\id_ed25519.pub" | ssh <user>@<linux-host> "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
   ```
3. 验证免密登录成功：
   ```powershell
   ssh -o BatchMode=yes <user>@<linux-host> "hostname && tmux -V && python3 --version"
   ```

---

## 3. 远端 Linux 服务端安装

登录到你的 Linux 开发机（`ssh <user>@<linux-host>`）：

### 方式一：一键安装（推荐）

```bash
git clone https://github.com/harkhuang/ccdash.git ~/ccdash
cd ~/ccdash
bash scripts/install-remote.sh
```

`scripts/install-remote.sh` 会自动完成以下工作：
1. 在 `~/ccdash/.venv` 创建独立 Python 虚拟环境（优先使用 `uv`，无 `uv` 时回退 `python3 -m venv`）并安装 CCDash 及其依赖；
2. 在 `~/.local/bin/` 安装用户级可执行入口（**绝不覆盖系统 `/bin/dash`**）：
   - `ccdash`：主命令行与共享终端工作台入口
   - `ccstart`：`ccdash start claude` 快捷方式
   - `cxstart`：`ccdash start codex` 快捷方式
3. 在 `~/ccdash/web` 执行 `npm install && npm run build` 构建 Web 前端静态资源；
4. 启动仅监听本机回环地址 `127.0.0.1:18799` 的 FastAPI Web 服务。

### 确保 `~/.local/bin` 在远端 `PATH` 中

如果远端执行 `which ccdash` 未找到，请在 `~/.bashrc` 或 `~/.zshrc` 中加入：

```bash
export PATH="$HOME/.local/bin:$PATH"
```

并执行 `source ~/.bashrc`（或 `source ~/.zshrc`）。

### 可选环境变量（按需定制）

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `CCDASH_WEB_HOST` | `127.0.0.1` | Web 后端监听地址（强烈建议保持 `127.0.0.1`，通过 SSH 隧道访问） |
| `CCDASH_WEB_PORT` | `18799` | Web 后端监听端口（如端口冲突可自行调整） |
| `CCDASH_TMUX_SOCKET` | `ccdash` | 专用 tmux socket 名称（与用户默认 tmux 完全隔离） |
| `CCDASH_DESK_SESSION` | `ccdash-desk` | 共享 DASH 看板 tmux 会话名 |
| `CCDASH_DATA_DIR` | `~/.local/share/ccdash` | SQLite 数据库、托管登记表与 `jump.log` 存储目录 |
| `CCDASH_SSH_TARGET` | `<当前用户>@<主机名>` | Web 端“复制 PowerShell 进入命令”使用的 SSH 目标地址（建议设为 `<user>@<可连IP或域名>`） |

> 若希望 Web 界面里复制的 SSH 命令直接显示服务器 IP，可在启动 Web 服务前导出：
> ```bash
> export CCDASH_SSH_TARGET="<user>@<linux-host>"
> ~/ccdash/scripts/ccdash-service.sh restart
> ```

---

## 4. 本地 Windows PowerShell 快捷入口安装

在 Windows PowerShell 中克隆仓库（或单独下载 `scripts/install-windows.ps1`），执行安装脚本：

```powershell
git clone https://github.com/harkhuang/ccdash.git "$env:USERPROFILE\Documents\ccdash"
cd "$env:USERPROFILE\Documents\ccdash"
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -RemoteHost "<user>@<linux-host>" -WebPort 18799
```

脚本会自动：
- 为现有的 PowerShell 5.1 与 PowerShell 7 `$PROFILE` 创建 `.ccdash.bak` 备份；
- 幂等写入 `dash` 快捷函数，屏蔽 SSH 与 tmux 细节；
- 重新打开 PowerShell（或执行 `. $PROFILE`）即可生效。

---

## 5. 安装后自检与首次使用

### 5.1 运行自检
在 Windows PowerShell 中执行：
```powershell
dash -Doctor
```
或在远端 Linux 执行：
```bash
ccdash doctor
```
正常输出将显示：
- 当前主机发现的 Claude Code 与 Codex CLI 运行进程数量（自动过滤 Codex 后台 `app-server` 守护进程）；
- 历史日志与在线会话总数；
- 每个在线实例的关联依据与跳转资格（原有非托管终端会准确标记 `[只读]`，无需重启即可阅读）。

### 5.2 日常高频命令

| 场景 | 命令 | 位置 |
|---|---|---|
| 打开共享终端总控工作台 (TUI) | `dash` | Windows PowerShell |
| 打开浏览器 Web 总控工作台 | `dash -Web` | Windows PowerShell |
| 查看运行与进程发现自检 | `dash -Doctor` | Windows PowerShell |
| 在工程目录启动可精准直达的 Claude | `ccdash start claude`（或 `ccstart`） | 远端 Linux / VS Code 终端 |
| 在工程目录启动可精准直达的 Codex | `ccdash start codex`（或 `cxstart`） | 远端 Linux / VS Code 终端 |
| 从任意 AI 会话独立返回共享看板 | 按 `F12` | 终端内 |
| 仅关闭共享看板（不终止任何 AI） | 在看板按 `Q` | 终端内 |

---

## 6. 服务管理与升级

### 远端 Web 服务启停
```bash
~/ccdash/scripts/ccdash-service.sh start    # 启动 Web 后端
~/ccdash/scripts/ccdash-service.sh stop     # 停止 Web 后端
~/ccdash/scripts/ccdash-service.sh restart  # 重启 Web 后端
~/ccdash/scripts/ccdash-service.sh status   # 查看 PID 与 /api/health 状态
```

### 在线升级（不中断正在运行的 Claude / Codex）
```bash
cd ~/ccdash
git pull origin main
bash scripts/install-remote.sh
```
> 若当前正开着旧版共享 DASH，在 DASH 内按 `Q` 退出后再执行 `dash` 即可加载新版本代码，运行中的工程 Claude / Codex 会话不会受到任何影响。

### 自动化回归测试
```bash
cd ~/ccdash
.venv/bin/pytest -v
```
> 测试全部在独立临时目录和随机隔离 `tmux -L ccdash-e2e-*` socket 中运行，不会影响真实运行中的 AI 会话或用户数据。

---

## 7. 常见问题排查

1. **Web 服务启动超时 / 端口被占用**
   - 检查日志：`cat ~/.local/share/ccdash/web.log`
   - 若 `18799` 被占用，设置新端口并重启：
     ```bash
     CCDASH_WEB_PORT=18888 ~/ccdash/scripts/ccdash-service.sh restart
     ```
     并在 Windows 端重新执行 `install-windows.ps1 -RemoteHost "<user>@<linux-host>" -WebPort 18888`。

2. **看板中某个运行中的 Claude / Codex 显示 `[只读]` 而不是 `[进入]`**
   - 这是正常的安全机制：直接运行在普通 SSH / VS Code 终端中的会话不在专用 `tmux -L ccdash` 内，CCDash 禁止强行接管或通过 `resume` 伪造跳转。
   - 如需在看板一键直达并与 VS Code 多端共享，请在工程目录使用 `ccdash start claude` 或 `ccdash start codex` 启动。

3. **某个运行中的 Codex 显示 `[待关联]`**
   - Codex 在刚启动的欢迎界面尚未创建 `thread-writer-locks/*.lock` 文件，发出首条对话后 CCDash 会自动通过 `/proc/<pid>/fd` 完成精准绑定；CCDash 刻意禁止按工作目录或时间戳猜测匹配。

4. **Windows Terminal 中鼠标点击不生效**
   - 请确保使用 **Windows Terminal**（或支持 VT/SGR 鼠标协议的现代终端），不要开启旧版控制台的“快速编辑模式”拦截鼠标事件。

---

## 8. 安全卸载与回滚

卸载过程**严格保证不会终止任何正在运行的 Claude Code 或 Codex CLI 进程**：

### 远端 Linux 卸载
```bash
# 仅停止 Web 服务、关闭共享 DASH、移除 ~/.local/bin/ccdash*，默认保留已读数据库
bash ~/ccdash/scripts/uninstall-remote.sh

# 如需连同 SQLite 数据库与日志一并清理
bash ~/ccdash/scripts/uninstall-remote.sh --purge-data
```

### 本地 Windows 卸载
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -Uninstall
```
如需手动恢复安装前的 PowerShell 配置，直接将 `$PROFILE.ccdash.bak` 覆盖回 `$PROFILE` 即可。
