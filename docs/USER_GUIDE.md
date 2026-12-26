# CCDash 安装、开机自启与使用手册

本手册基于 CCDash V2（Claude Code 专用原生同步版）编写，涵盖环境安装、开机即用配置、日常工作流、会话与文件夹管理及运维排障。

---

## 1. 环境要求

- **操作系统**：Linux（推荐 Ubuntu 22.04 / 24.04 或 Debian 12+，支持 `systemd --user`）
- **Python**：3.11+（支持 `venv` 或 `uv`）
- **tmux**：3.2+（用于底层多端共享会话，默认隔离在专用 `-L ccdash` socket，不修改用户 `~/.tmux.conf`）
- **Node.js**：20+（仅构建 Web 前端时需要）
- **Claude Code CLI**：已安装且 `claude` 在 `PATH` 中可执行

> 若目标机器无法联网安装高版本 tmux，仓库 `tarpackage/` 目录内置了 `tmux 3.8a` 离线包。

---

## 2. 安装与开机即用

### 2.1 一键安装

```bash
git clone https://github.com/harkhuang/ccdash.git ~/ccdash
cd ~/ccdash

# 默认无密码监听 18799 端口
bash scripts/install-remote.sh

# 多人使用推荐：指定独立端口与访问密码
bash scripts/install-remote.sh --port 18800 --password 你的密码
```

安装脚本依次执行：
1. 在 `~/ccdash/.venv` 安装 Python 依赖，生成 `~/.local/bin/ccdash`；
2. 执行 `ccdash setup`，在 `~/.local/share/ccdash/shims/claude` 安装共享 shim，并幂等写入 `~/.bashrc`（若 `.bashrc` 内含 `exec zsh`，自动插入在其之前）与 `~/.zshrc`；
3. 构建 `web/dist` 前端静态资源；
4. 安装并启用 `systemd --user` 单元 `~/.config/systemd/user/ccdash-web.service`（权限 `0600`，安全保存密码环境变量），同时开启用户级 `loginctl enable-linger`，立即启动 Web 服务（默认监听 `0.0.0.0:18799`）。

### 2.2 验证开机即用状态

安装完成后运行：

```bash
bash ~/ccdash/scripts/ccdash-service.sh status
```

正常输出应包含：
- `开机自启: enabled`
- `服务状态: active`
- `{"ok":true,"version":"2.0.0",...}`

验证用户 `linger`（确保机器重启后即使未登录 SSH 也会自动拉起服务）：

```bash
loginctl show-user "$USER" -p Linger
# 预期输出：Linger=yes
```

> 若系统提示权限不足无法自动设置 linger，可执行一次 `sudo loginctl enable-linger "$USER"`。

### 2.3 Windows 客户端快捷入口（可选）

如果习惯在 Windows PowerShell 中快速打开网页或接入远端终端：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -RemoteHost "<user>@<linux-host>"
```

安装后：
- `dash -Web`：自动建立隧道并在浏览器打开 Web 页面；
- `dash`：直接 SSH 接入远端正在运行的 Claude 会话。

（若服务器与本地在同一局域网，也可直接在浏览器访问 `http://<服务器IP>:18799`，无需额外隧道。）

---

## 3. 日常使用指南

### 3.1 命令行与网页 1:1 实时同步

1. **打开一个新终端**（或执行 `source ~/.zshrc` / `source ~/.bashrc` 让 shim 生效）；
2. 像往常一样在任意工程目录直接输入 `claude`；
3. 打开浏览器 `http://<服务器IP>:18799`，点击该对话——页面立刻呈现与命令行完全一致的原生 Claude 界面：
   - 终端输入的内容网页实时出现，网页输入的文字、权限审批选择、`Shift+Tab`、`Esc`、`Ctrl+C` 终端也实时同步；
   - 两端窗口尺寸不同时自动贴合**当前正在操作的那一端**（切回网页点击即铺满网页宽度，切回终端敲字即贴合终端宽度）；
   - 复制/粘贴与原生终端一致：选中文本按 `Ctrl+C` 复制，未选中时按 `Ctrl+C` 发送中断信号；`Ctrl+V` 支持多行安全粘贴。
4. **打开历史已退出对话**：在网页直接点击任何历史对话，后台会自动在原工程目录以 `claude --resume` 恢复为原生终端对话框；若随后你在命令行执行 `claude --resume <id>`，也会自动接入这同一个终端。
5. **非交互调用零干扰**：`claude -p "..."`、`claude --version`、`claude mcp ...` 或管道脚本调用均自动原样直通，不进入共享封装。

### 3.2 文件夹拖拽分组与对话重命名

- **新建文件夹**：
  - 点击顶部 **`新建文件夹`** 按钮输入名称回车即可；
  - 或**直接按住任意对话拖拽**，松手到顶部浮现的虚线框 **`拖到此处新建文件夹`**，一步完成新建并归组。
- **拖拽归组与合并**：
  - 在「会话管理」或「对话终端」左侧栏，按住任意对话拖放到目标文件夹即可归组；拖回「未分组对话」即可移出；
  - 点击文件夹可折叠或展开合并组内对话；
  - 悬停对话右侧也可点击文件夹图标通过菜单快速移动。
- **重命名**：
  - **重命名对话**：双击对话名称、点击悬停铅笔图标，或直接在打开的对话框顶部点击标题原地修改；
  - **重命名文件夹**：双击文件夹名称或点击铅笔图标原地修改。
  - 删除文件夹时，内部对话会自动安全退回「未分组对话」，不会丢失。

### 3.3 已读感知与两层删除管理

- **点击即已读**：在列表或侧栏点击任意对话的瞬间，立即标记为已读并消除未读提示；当该对话在后台完成新一轮回复时才会重新提示「新回复」。
- **第一层（移入回收站）**：悬停任意对话点击垃圾桶图标，立即移入回收站（若为在线共享终端会顺带结束对应会话释放资源，原对话日志、名称与文件夹归属均保留）。
- **第二层（回收站恢复 / 彻底删除）**：在「会话管理」顶部点击 **`回收站`** 切换视图：
  - 点击 **恢复**：一键还原到原文件夹与原名称；
  - 点击 **彻底删除**（或 **清空回收站**）：原地二次确认后，终止在线进程（如有）并删除 `~/.claude` 下的原 JSONL 日志与本地缓存，同时**保留历史 Token 流量统计账单**。

### 3.4 流量统计

点击左侧导航栏 **`流量统计`**，可查看：
- **核心指标卡**：今日总流量、输入/输出占比、缓存命中率、近 7 日累计流量；
- **交互式趋势图**：鼠标移到 24 小时或近 7 日任意柱状图上，即时显示该时段精确 Token、请求轮次与占比；
- **文件夹分组流量占比**：点击任意文件夹卡片可单独筛选该类需求消耗的全部流量；
- **对话流量排行**：按今日消耗或累计消耗排序，点击任意对话可直接打开。

---

## 4. 运维与排障

### 4.1 服务管理与多人端口/密码配置

```bash
# 查看状态与健康检查
bash ~/ccdash/scripts/ccdash-service.sh status

# 启动 / 停止 / 重启服务
bash ~/ccdash/scripts/ccdash-service.sh start
bash ~/ccdash/scripts/ccdash-service.sh stop
bash ~/ccdash/scripts/ccdash-service.sh restart

# 查看最近 50 行运行日志
bash ~/ccdash/scripts/ccdash-service.sh logs
```

**修改端口与设置/更改启动密码（立即生效并持久化到开机自启）**：

```bash
# 设置独立端口与启动密码（多人共用同一台服务器时，每位用户分配不同端口与密码即可）
bash ~/ccdash/scripts/ccdash-service.sh restart --port 18800 --password 你的访问密码

# 取消密码保护（恢复无密码模式）
bash ~/ccdash/scripts/ccdash-service.sh restart --port 18800 --password ""

# 前台临时调试启动
ccdash web --host 0.0.0.0 --port 18800 --password 你的访问密码
```

> 启用密码后，所有 `/api/*` 接口、实时事件流与终端 WebSocket 连接均会强制校验密码会话 Cookie；浏览器首次打开会弹出简洁的密码解锁界面，登录状态默认保持 30 天，左侧导航栏底部可随时点击 **退出** 锁定。密码变更后旧浏览器的登录态会自动失效。

### 4.2 常见问题

- **新终端运行 `claude` 后网页看不到原生实时同步？**  
  在终端执行 `which claude`，正常应为 `~/.local/share/ccdash/shims/claude`。若仍指向旧路径，说明当前终端是在安装前打开的，新开终端窗口或执行 `source ~/.zshrc`（bash 为 `source ~/.bashrc`）即可。
- **安装前已打开的旧终端窗口怎么变成实时同步？**  
  旧窗口里已在运行的进程无法热迁移，关闭后在新终端直接重新运行 `claude`（或 `claude --resume`）即可。
- **代码更新后如何升级？**  
  在 `~/ccdash` 目录拉取最新代码后重新执行 `bash scripts/install-remote.sh` 即可（不会中断正在运行的 Claude 会话）。

### 4.3 安全卸载

```bash
bash ~/ccdash/scripts/uninstall-remote.sh          # 卸载服务与 shim，保留数据
bash ~/ccdash/scripts/uninstall-remote.sh --purge-data  # 同时清理 ~/.local/share/ccdash 数据
```
