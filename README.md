# CCDash — Claude Code 多端原生同步工作台

CCDash 让**命令行终端**与 **Web 浏览器**共享同一个原生的 **Claude Code (`claude`)** 对话框。

你在自己最习惯的 Terminal 终端里直接敲 `claude`，打开浏览器点进该会话，看到的是一模一样的原生 Claude 交互终端——两边毫秒级双向实时同步，零学习成本、开机即用。

> 完整部署、开机自启与日常操作请阅读：**[使用手册 (docs/USER_GUIDE.md)](docs/USER_GUIDE.md)**  
> 技术原理与数据口径请阅读：**[架构说明 (docs/architecture.md)](docs/architecture.md)**

---

## 功能演示

### 1. 命令行与 Web 1:1 原生实时同步
在终端直接敲 `claude`，浏览器点开即为完全一致的原生交互终端，两端输入与流式输出毫秒级双向同步：

![命令行与 Web 1:1 原生实时同步](docs/assets/demo-sync.gif)

### 2. 文件夹拖拽分组、原地重命名与两层回收站
按住对话直接拖放新建文件夹归组、双击重命名、点击即标为已读，并支持回收站恢复与二次确认彻底删除：

![文件夹拖拽分组、重命名与两层回收站](docs/assets/demo-manage.gif)

### 3. Claude Code 流量与 Token 统计
今日 24 小时 / 近 7 日交互式趋势图，支持按文件夹分组独立核算每一类需求的 Token 消耗：

![Claude Code 流量与 Token 统计](docs/assets/demo-usage.gif)

---

## 核心特性

- **命令行与 Web 1:1 原生实时同步**
  - 保持原有习惯，在任意终端直接运行 `claude` 即可自动共享，无需记忆额外启动命令；
  - 浏览器点开在线会话直接进入同一个原生 Claude 终端（欢迎栏、额度状态栏、权限审批选择、`Shift+Tab` 模式切换、`Ctrl+C`/`Esc` 快捷键、中文输入法与多行粘贴完全一致）；
  - 点开已关闭的历史会话时，后台自动在原工程目录以 `claude --resume` 无感恢复为原生对话框；命令行执行 `claude --resume <id>` 也会自动接入同一运行中终端，避免重复副本。
- **文件夹拖拽分组与对话管理**
  - 像桌面文件夹一样新建文件夹、按住对话直接**拖拽归组 / 拖到投放区新建文件夹 / 拖出分组**，支持折叠合并；
  - 对话与文件夹均支持双击或一键原地重命名；
  - **点击即标为已读**：点击任意对话瞬间消除未读状态；
  - **两层删除管理**：支持一键移入**回收站**（随时一键恢复），以及回收站内二次确认**彻底删除 / 清空回收站**（同步清理原日志与进程，保留历史流量账单）。
- **纯粹的 Claude Code 流量与 Token 统计**
  - 4 张核心流量指标卡（今日总流量、输入/输出构成、缓存命中率、近 7 日累计）；
  - 带即时悬浮数值提示的今日 24 小时 / 近 7 日趋势图；
  - 支持按**文件夹分组**、工程、对话排行与模型明细查看消耗，点击排行对话直接跳转。
- **开机即用与多人隔离**
  - 通过 Linux `systemd --user` + `loginctl enable-linger` 自动注册开机自启服务，服务器重启后无需登录 SSH 自动运行；
  - 支持自定义**启动端口**与**访问密码**，同一台服务器多位成员可各自运行独立端口与独立密码的实例，互不干扰。

---

## 快速开始

### 1. 一键安装并开启开机自启（Linux 主机）

```bash
git clone https://github.com/harkhuang/ccdash.git ~/ccdash
cd ~/ccdash
# 默认无密码监听 18799 端口
bash scripts/install-remote.sh

# 推荐（多人共用服务器时）：指定独立端口与启动密码
bash scripts/install-remote.sh --port 18800 --password 你的密码
```

脚本自动完成：创建 Python 环境 → 安装 `ccdash` 命令与 `claude` 无感共享 shim（写入 `~/.bashrc` / `~/.zshrc`）→ 构建 Web 前端 → 注册并启动 `systemd --user` 开机自启服务（默认监听 `0.0.0.0:18799`，密码以 `0600` 权限写入用户服务配置，不在进程参数中明文暴露）。

### 2. 日常使用

- **新开一个终端窗口**，照常直接敲 `claude` 开始工作；
- 浏览器访问 `http://<服务器IP>:18799`（或本机 `http://127.0.0.1:18799`）；
- 左侧固定导航栏在三个视图间随时切换：
  1. **会话管理**：按文件夹拖拽分组、重命名对话、一键移入回收站或进入回收站恢复/彻底删除；
  2. **对话终端**：点开任意会话即刻进入与命令行完全一致的原生 Claude 终端（可切“文本记录”便于长文复制）；
  3. **流量统计**：查看今日/7 日趋势、各文件夹分组流量占比与对话消耗排行。

---

## 常用命令

| 命令 | 说明 |
|---|---|
| `claude` | 原生启动 Claude Code（交互终端自动多端同步；`-p`/管道/子命令原样直通） |
| `ccdash ls` | 查看当前正在运行的共享 Claude 会话 |
| `ccdash attach [名称]` | 在另一个命令行终端加入同一个运行中的 Claude 会话（`Ctrl-b d` 脱离） |
| `CCDASH_BYPASS=1 claude` | 单次临时绕过共享，纯独立运行 |
| `bash scripts/ccdash-service.sh restart --port 18800 --password 密码` | 修改监听端口与访问密码并重启开机自启服务 |
| `ccdash web --port 18800 --password 密码` | 前台手动指定端口与密码启动 Web 服务 |
| `bash scripts/ccdash-service.sh status` | 查看开机自启与 Web 服务状态（支持 `start/stop/restart/logs`） |
| `bash scripts/uninstall-remote.sh` | 安全卸载服务与 shim（不终止正在运行的 Claude 会话） |
