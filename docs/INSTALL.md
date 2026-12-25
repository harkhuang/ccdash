# CCDash V1.0 安装与运维手册

本手册指导你在 **远端 Linux 开发机（服务端）** 与 **本地 Windows（客户端）** 上从零部署、配置、验证及维护 CCDash。

---

## 1. 环境要求

### 远端 Linux 开发机（后端、TUI、Web 与会话均运行于此）
| 组件 | 最低要求 | 推荐版本 |
|---|---|---|
| 操作系统 | Ubuntu 22.04 / Debian 12 / 任意主流 Linux | Ubuntu 24.04 LTS |
| Python | 3.11+（含 `venv` 与 `sqlite3`） | Python 3.12+（推荐安装 `uv`） |
| tmux | 3.2+（透明托管环境变量透传依赖 `new-session -e`；缺失或过低时安装脚本可无 root 引导安装） | tmux 3.4+ |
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
2. 在 `~/.local/bin/` 安装用户级可执行入口（**绝不覆盖系统 `/bin/dash`**）：`ccdash`（主命令行与共享终端工作台入口）；自动清理旧版 `ccstart` / `cxstart` / `agystart` 包装；
3. 校验 tmux 版本 ≥ 3.2；若缺失或过低：可交互时询问确认，或传 `--bootstrap-tmux`，脚本会无 root 下载带 SHA256 校验的固定版本 micromamba 到 ccdash 自有 `tools/` 目录，再用 conda-forge 安装 `tmux=3.4`（不污染系统 PATH；`--no-bootstrap-tmux` 可禁用引导）；
4. 向 `~/.bashrc` / `~/.zshrc`（及对应的 `_aliases`）注入带起止标记的 shell 透明托管钩子；若检测到已有 `claude`/`codex` alias 或函数定义则拒绝覆盖并提示，确认冲突可用 `bash scripts/install-remote.sh --force-hook` 或 `ccdash hooks install --force-hook`；
5. 在 `~/ccdash/web` 执行 `npm install && npm run build` 构建 Web 前端静态资源；
6. 启动仅监听本机回环地址 `127.0.0.1:18799` 的 FastAPI Web 服务。

> 透明托管钩子只影响**新敲的** `claude` / `codex`：交互式 TTY、非 `-p/--print`/查询参数、非交互子命令、非用户自有 tmux 内才会转交 `ccdash start --transparent`，其余一律直跑原生二进制。已有旧 shell 窗口需重新打开或 `source` rc 后生效；改造前已在运行的进程保持只读，可用「接管」处理。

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
| `CCDASH_TMUX_BIN` | 未设置 | 显式指定 tmux 可执行文件；解析优先级：`CCDASH_TMUX_BIN` > `$CCDASH_DATA_DIR/tools/tmux/bin/tmux` > `PATH` |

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
- 每个在线实例的关联依据与跳转资格（外部启动的只读会话会标 `[可接管]`/`[只读]`，无需重启即可阅读）；
- tmux 路径、版本（要求 ≥ 3.2）与 shell 透明托管钩子安装状态。

### 5.2 日常高频命令

| 场景 | 命令 | 位置 |
|---|---|---|
| 打开共享终端总控工作台 (TUI) | `dash` | Windows PowerShell |
| 打开浏览器 Web 总控工作台 | `dash -Web` | Windows PowerShell |
| 查看运行与进程发现自检 | `dash -Doctor` | Windows PowerShell |
| 在任意交互终端直接启动可精准直达的 Claude | `claude`（自动透明托管；显式入口 `ccdash start claude`） | 远端 Linux / VS Code 交互终端 |
| 在任意交互终端直接启动可精准直达的 Codex | `codex`（自动透明托管；显式入口 `ccdash start codex`） | 远端 Linux / VS Code 交互终端 |
| 管理透明托管钩子 | `ccdash hooks install / uninstall / status` | 远端 Linux |
| 接管外部只读会话（终止旧进程 + 托管 resume） | TUI/Web「接管」按钮，或 `ccdash takeover <provider> <sid> [--force]` | TUI / Web / 远端 Linux |
| 从任意 AI 会话独立返回共享看板 | 按 `F12` | 终端内 |
| 仅关闭共享看板（不终止任何 AI） | 在看板按 `Q` | 终端内 |

---

## 5.5 总控 Bot：任务编排与调度（`ccdash orch` + Web Orchestration 页面）

CCDash 内置任务 DAG 调度器，用于指挥多个原生 Claude/Codex agent 协作完成有关联性的开发任务。

### 工作方式
- **任务来源**：① 自然语言目标 → 总控规划器调用原生 provider headless 拆成 JSON DAG，先存为 `draft` 草稿，**检查后手动 activate 才执行**；② 直接提供声明式 JSON/YAML 任务图（`ccdash orch create <file>`）。
- **执行方式**：每个任务在专用 tmux 中启动原生 `claude`/`codex` 交互会话（可随时在 DASH 中 `[进入]` 接管、回复审批），调度器通过 tmux 缓冲粘贴注入自包含任务提示词并追加完成契约：
  - 完成后最后单独一行输出 `CCDASH_TASK_DONE`
  - 无法完成输出 `CCDASH_TASK_FAIL: <原因>`
- **调度策略**：依赖全部成功才就绪；上游失败/取消会阻断取消下游；支持 `priority`、图级 `max_concurrency`、任务级 `max_retries`（重试会清理旧会话）、`timeout_s`（超时失败）、`approval: true` 审批门（先 `awaiting_approval`，人工 `approve`/`reject`）。
- **后台调度**：FastAPI Web 服务启动后自动每秒 tick（`CCDASH_ORCH_INTERVAL_MS`，默认 1000ms）；不跑 Web 时用 `ccdash orch run` 或手动 `ccdash orch tick`。同一任务库有跨进程文件锁，避免并发重复派发。
- **人工指挥**：随时可 `pause`/`resume`/`cancel` 任务图，`complete`/`fail`/`retry`/`approve`/`reject` 单个任务；取消/重试/人工完成会清理对应任务 tmux 会话。
- **任务关联性（上游结果自动传递）**：下游任务首次注入提示词时，调度器会自动收集其所有上游依赖任务的 `result_summary`（按依赖顺序、单条截断 3000 字、总预算 12000 字）拼入 `[上游依赖任务结果]` 段落，让下游 agent 在做之前就看到前置任务产出了什么。
- **对话式总控 Bot**：Web Orchestration 页面顶部「总控 Bot · 对话式指挥」面板与 CLI `ccdash bot` 提供自然语言指挥。流程：用户输入 → LLM 大脑（可按请求选择 claude/codex，环境变量 `CCDASH_BOT_PROVIDER` 设默认）产出 `{reply, actions}` → 确定性执行器白名单校验与预览（动作、影响、风险、当前状态是否有效） → 落库 `pending_confirm` → 用户点击「确认执行」/ `ccdash bot confirm <id>` 才真正调用调度器；取消则不变更状态。查询类直接在 reply 回答、不产生动作。LLM 不可用或输出非法时自动降级为本地规则解析（零 token 支持查询、暂停/恢复/激活/取消、批准/拒绝/重试/完成/失败、改优先级、改提示词、追加指令），并在响应中标记 `brain_source=rules`。
- **可用总控动作**：`activate_graph` / `pause_graph` / `resume_graph` / `cancel_graph`；`approve_task` / `reject_task` / `retry_task` / `complete_task` / `fail_task`；`set_priority`；`update_prompt`（仅未运行任务）；`send_instruction`（向运行中任务托管会话追加 `[总控补充指令]`）。所有动作均写入 `orch_events` 审计。

### 声明式任务图示例（JSON）
```json
{
  "name": "refund-feature",
  "goal": "给支付模块增加退款接口",
  "cwd": "/home/dev/projects/pay",
  "provider": "claude",
  "max_concurrency": 2,
  "default_timeout_s": 1800,
  "tasks": [
    {
      "key": "design",
      "title": "接口设计",
      "prompt": "阅读仓库，输出退款接口契约与需要修改的文件。",
      "depends_on": [],
      "priority": 10
    },
    {
      "key": "implement",
      "title": "实现退款接口",
      "prompt": "按现有风格实现退款接口与必要错误处理。",
      "depends_on": ["design"],
      "max_retries": 1,
      "timeout_s": 2400
    },
    {
      "key": "migrate",
      "title": "数据库迁移（需人工审批）",
      "prompt": "编写并执行数据库迁移脚本。",
      "depends_on": ["implement"],
      "approval": true
    },
    {
      "key": "test",
      "title": "补测试",
      "prompt": "为退款接口补充单元测试并运行。",
      "depends_on": ["implement"]
    }
  ]
}
```

### CLI 速查
```bash
ccdash orch plan "目标描述" [--provider claude|codex] [--cwd DIR] [--name NAME] [--activate]
ccdash orch create tasks.json [--draft]
ccdash orch list
ccdash orch show <graph_id>
ccdash orch tick
ccdash orch run --interval 1
ccdash orch activate|pause|resume|cancel <graph_id>
ccdash orch approve|reject <graph_id> <task_key> [--reason ...]
ccdash orch complete|fail <graph_id> <task_key> [--result ... | --reason ...]
ccdash orch retry <graph_id> <task_key>
ccdash bot ask "查看当前状态" [--graph <gid>] [--provider claude|codex] [--confirm] [--json]
ccdash bot chat [--graph <gid>] [--provider ...]
ccdash bot confirm <message_id> / cancel <message_id> / history
```
> Web 对话面板与 `ccdash bot` 中 LLM 大脑理解指令会调用 claude/codex 非交互模式产生少量 token；任何变更动作都要人工确认才执行，查询/规则降级零额外调度 token。规划器会调用 claude/codex 非交互模式产生 token 消耗（仅在你显式执行 `plan` / Web 生成草稿时）；调度器本身不调用模型，不产生额外 token。任务执行 agent 的 token 即原生会话自身消耗。
> `.yaml/.yml` 任务图需要 PyYAML（安装脚本已通过项目依赖自动安装）；JSON 零额外依赖。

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
   - 这是改造前/未走透明钩子的外部进程（普通 SSH / VS Code 终端或用户自有 tmux 内），不在专用 `tmux -L ccdash` 内；CCDash 不会伪造跳转。
   - 新开终端或 `source ~/.bashrc` / `~/.zshrc` 后直接敲 `claude` / `codex` 即自动托管。存量外部会话可点「接管」或运行 `ccdash takeover <provider> <sid>`：先身份核验并终止旧进程，再在托管终端原生 `resume`；`working` 状态需要二次强确认，杀不掉会中止不启动 resume。
   - 透传过程中如发现提示 `tmux 版本过低：当前 ... 需要 tmux >= 3.2`，可运行 `bash scripts/install-remote.sh --bootstrap-tmux` 无 root 安装用户级 tmux，或设置 `CCDASH_TMUX_BIN`。
   - 若安装钩子时提示已有 `claude`/`codex` alias 或函数冲突，CCDash 不会覆盖；请手动处理冲突后运行 `ccdash hooks install`（或确认后用 `--force-hook`）。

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
