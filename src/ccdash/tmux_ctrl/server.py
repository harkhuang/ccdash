"""tmux 控制平面（专用 socket `-L ccdash`，隔离共享 DASH、来源随事件传递、独立 F12 返回）。"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..config import CCDashConfig

MIN_TMUX_VERSION: tuple[int, int] = (3, 2)
TMUX_VERSION_RE = re.compile(r"tmux\s+(?:next-)?(\d+)\.(\d+)")


def parse_tmux_version(output: str) -> Optional[tuple[int, int]]:
    """解析 `tmux -V` 输出版本号，兼容 `tmux 3.4` / `tmux 3.2a` / `tmux next-3.4`。"""
    m = TMUX_VERSION_RE.search(output or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def resolve_tmux_binary(config: CCDashConfig) -> str:
    """tmux 可执行文件解析优先级：CCDASH_TMUX_BIN > ccdash tools 目录 > PATH。"""
    override = (os.environ.get("CCDASH_TMUX_BIN") or "").strip()
    if override:
        return override
    managed = config.data_dir / "tools" / "tmux" / "bin" / "tmux"
    if managed.is_file() and os.access(managed, os.X_OK):
        return str(managed)
    return shutil.which("tmux") or "tmux"


@dataclass
class TmuxPaneInfo:
    session_name: str
    window_index: str
    pane_id: str
    pane_tty: str
    pane_pid: int
    pane_current_command: str
    pane_current_path: str


@dataclass
class TmuxClientInfo:
    client_tty: str
    client_session: str
    client_window: str
    pane_id: str
    width: int
    height: int
    pid: int


class TmuxError(RuntimeError):
    pass


class TmuxController:
    """只操作专用 `-L <socket>` tmux 实例，严禁修改用户全局 tmux 配置或其他 socket。"""

    def __init__(self, config: CCDashConfig):
        self.config = config
        self.socket = config.tmux_socket
        self.desk_session = config.desk_session_name
        self.tmux_bin = resolve_tmux_binary(config)

    def _base_cmd(self) -> list[str]:
        return [self.tmux_bin, "-L", self.socket]

    def get_version(self) -> tuple[str, Optional[tuple[int, int]]]:
        """返回 (原始版本输出, (major, minor) 或 None)。"""
        proc = self.run(["-V"])
        raw = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0:
            return raw, None
        return raw, parse_tmux_version(raw)

    def ensure_min_version(self) -> tuple[int, int]:
        """校验 tmux >= 3.2（环境变量透传 `new-session -e` 等能力的最低要求）。"""
        raw, ver = self.get_version()
        if ver is None:
            raise TmuxError(f"无法识别 tmux 版本（{raw or '无输出'}），需要 tmux >= {MIN_TMUX_VERSION[0]}.{MIN_TMUX_VERSION[1]}")
        if ver < MIN_TMUX_VERSION:
            raise TmuxError(
                f"tmux 版本过低：当前 {raw}，需要 tmux >= {MIN_TMUX_VERSION[0]}.{MIN_TMUX_VERSION[1]}"
                "（可运行 install-remote.sh 自动安装用户级 tmux，或设置 CCDASH_TMUX_BIN）"
            )
        return ver

    def run(
        self,
        args: list[str],
        *,
        check: bool = False,
        timeout: float = 5.0,
        input_text: Optional[str] = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = self._base_cmd() + args
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                input=input_text,
            )
        except FileNotFoundError as exc:
            raise TmuxError("未找到 tmux 命令，请确认服务器已安装 tmux >= 3.0") from exc
        except subprocess.TimeoutExpired as exc:
            raise TmuxError(f"tmux 命令超时: {' '.join(args[:3])}") from exc

        if check and proc.returncode != 0:
            raise TmuxError((proc.stderr or proc.stdout or f"tmux 退出码 {proc.returncode}").strip())
        return proc

    def server_running(self) -> bool:
        proc = self.run(["list-sessions", "-F", "#{session_name}"])
        return proc.returncode == 0

    def has_session(self, session_name: str) -> tuple[bool, Optional[str]]:
        """精确区分会话存在、会话不存在与真实命令错误。

        返回 (exists, error_message_or_none)。
        """
        proc = self.run(["has-session", "-t", f"={session_name}"])
        if proc.returncode == 0:
            return True, None
        err = (proc.stderr or proc.stdout or "").strip()
        low = err.lower()
        if (
            "can't find session" in low
            or "no server running" in low
            or "no such file or directory" in low
            or "error connecting" in low
            or "session not found" in low
        ):
            return False, None
        return False, err or f"has-session 失败 (rc={proc.returncode})"

    def list_panes(self) -> list[TmuxPaneInfo]:
        fmt = "#{session_name}\t#{window_index}\t#{pane_id}\t#{pane_tty}\t#{pane_pid}\t#{pane_current_command}\t#{pane_current_path}"
        proc = self.run(["list-panes", "-a", "-F", fmt])
        if proc.returncode != 0:
            return []
        panes: list[TmuxPaneInfo] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            try:
                ppid = int(parts[4])
            except ValueError:
                ppid = 0
            panes.append(
                TmuxPaneInfo(
                    session_name=parts[0],
                    window_index=parts[1],
                    pane_id=parts[2],
                    pane_tty=parts[3],
                    pane_pid=ppid,
                    pane_current_command=parts[5],
                    pane_current_path=parts[6],
                )
            )
        return panes

    def list_clients(self) -> dict[str, TmuxClientInfo]:
        fmt = "#{client_tty}\t#{client_session}\t#{window_index}\t#{pane_id}\t#{client_width}\t#{client_height}\t#{client_pid}"
        proc = self.run(["list-clients", "-F", fmt])
        if proc.returncode != 0:
            return {}
        out: dict[str, TmuxClientInfo] = {}
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            try:
                w, h, pid = int(parts[4]), int(parts[5]), int(parts[6])
            except ValueError:
                w, h, pid = 0, 0, 0
            out[parts[0]] = TmuxClientInfo(
                client_tty=parts[0],
                client_session=parts[1],
                client_window=parts[2],
                pane_id=parts[3],
                width=w,
                height=h,
                pid=pid,
            )
        return out

    def configure_server_bindings(self) -> None:
        """在专用 `-L <socket>` server 内安装安全守卫绑定：
        1. 仅在 session == desk_session 时截获大写 J/N 与鼠标事件，并将 #{client_tty} 与坐标原子打包发送给 DASH。
        2. 非 DASH 会话（Claude/Codex/shell）保持 100% 原生输入，不注入控制序列、不截获 j/n/中文/多行/滚轮。
        3. F12 仅将发起按键的 #{client_tty} 切回共享 DASH，不影响其他终端。
        """
        self.ensure_min_version()
        desk = self.desk_session
        py = shlex.quote(sys.executable)
        sock_env = f"CCDASH_TMUX_SOCKET={shlex.quote(self.socket)} CCDASH_DESK_SESSION={shlex.quote(desk)}"
        if os.environ.get("CCDASH_DATA_DIR"):
            sock_env += f" CCDASH_DATA_DIR={shlex.quote(os.environ['CCDASH_DATA_DIR'])}"
        if os.environ.get("CCDASH_CLAUDE_DIR"):
            sock_env += f" CCDASH_CLAUDE_DIR={shlex.quote(os.environ['CCDASH_CLAUDE_DIR'])}"
        if os.environ.get("CCDASH_CODEX_DIR"):
            sock_env += f" CCDASH_CODEX_DIR={shlex.quote(os.environ['CCDASH_CODEX_DIR'])}"

        # 基础服务器选项（不修改 detach-on-destroy）
        for opt in (
            ["set-option", "-g", "mouse", "on"],
            ["set-option", "-g", "escape-time", "10"],
            ["set-option", "-g", "focus-events", "on"],
            ["set-option", "-g", "allow-passthrough", "on"],
            ["set-option", "-g", "history-limit", "50000"],
            # 多端（SSH 终端 + Web xterm.js）同时在线时，自动跟随最近操作端的窗口尺寸，消除虚线黑边
            ["set-option", "-g", "window-size", "latest"],
            ["set-option", "-gw", "aggressive-resize", "on"],
            # 原生体感：256 色终端、真彩、扩展键（Shift+Enter/Kitty 键盘协议等）、剪贴板（server 级选项）
            ["set-option", "-s", "default-terminal", "tmux-256color"],
            ["set-option", "-s", "set-clipboard", "on"],
            ["set-option", "-s", "extended-keys", "on"],
            ["set-option", "-g", "status-style", "bg=#0f172a,fg=#94a3b8"],
            ["set-option", "-g", "status-left", "#[bg=#10b981,fg=#020617,bold] CCDash #[default] #S "],
            ["set-option", "-g", "status-right", " F12 返回共享看板 | %H:%M "],
        ):
            self.run(opt)

        # terminal-features 追加（去重，避免每次 configure 重复堆积）
        cur_feat = (self.run(["show-options", "-s", "-v", "terminal-features"]).stdout or "")
        for feature in ("xterm*:RGB:extended-keys:clipboard", "tmux*:RGB:extended-keys:clipboard"):
            if feature not in cur_feat:
                self.run(["set-option", "-as", "terminal-features", feature])

        # F12：仅切回发起 client，不覆盖其他终端，DASH 缺失时明确提示
        f12_cmd = f"{sock_env} {py} -m ccdash.cli _tmux-return '#{{client_tty}}'"
        self.run(["bind-key", "-n", "F12", "run-shell", "-b", f12_cmd])

        # 守卫绑定：仅当 #{session_name} == desk 时向 DASH 发送原子来源+事件封包
        # 封包格式：\x1b]777;ccdash;<kind>;<client_tty>;<arg1>;<arg2>\x07
        cond = f"#{{==:#{{session_name}},{desk}}}"
        for key in ("J", "N"):
            self.run(
                [
                    "bind-key",
                    "-T",
                    "root",
                    key,
                    "if-shell",
                    "-F",
                    cond,
                    f"send-keys -l '\x1b]777;ccdash;k;#{{client_tty}};{key};0\x07'",
                    f"send-keys '{key}'",
                ]
            )

        # 鼠标按下/抬起/滚轮：直接内联 #{client_tty} + #{mouse_x} + #{mouse_y}，单条原子送达，彻底消除分步竞态！
        mouse_bindings = [
            ("MouseDown1Pane", "md", "select-pane -t = ; send-keys -M"),
            ("MouseUp1Pane", "mu", "send-keys -M"),
            ("WheelUpPane", "wu", "if-shell -F '#{mouse_any_flag}' 'send-keys -M' 'copy-mode -e; send-keys -M'"),
            ("WheelDownPane", "wd", "send-keys -M"),
        ]
        for tmux_ev, code, fallback in mouse_bindings:
            self.run(
                [
                    "bind-key",
                    "-T",
                    "root",
                    tmux_ev,
                    "if-shell",
                    "-F",
                    cond,
                    f"send-keys -l '\x1b]777;ccdash;{code};#{{client_tty}};#{{mouse_x}};#{{mouse_y}}\x07'",
                    fallback,
                ]
            )

    def _build_tui_command(self) -> str:
        py = shlex.quote(sys.executable)
        env_parts = [
            f"CCDASH_TMUX_SOCKET={shlex.quote(self.socket)}",
            f"CCDASH_DESK_SESSION={shlex.quote(self.desk_session)}",
            "TERM=xterm-256color",
        ]
        for key in (
            "CCDASH_USER_HOME",
            "CCDASH_DATA_DIR",
            "CCDASH_CLAUDE_DIR",
            "CCDASH_CODEX_DIR",
            "CCDASH_WEB_HOST",
            "CCDASH_WEB_PORT",
            "CCDASH_REFRESH_MS",
            "CCDASH_MESSAGE_POLL_MS",
            "PYTHONPATH",
        ):
            if os.environ.get(key):
                env_parts.append(f"{key}={shlex.quote(os.environ[key])}")
        return f"env {' '.join(env_parts)} {py} -m ccdash.cli tui"

    def ensure_desk_session(self, *, custom_command: Optional[str] = None) -> tuple[bool, str]:
        """幂等且并发安全地确保共享 DASH 会话存在，不重建工程会话。

        返回 (created_new, message)。
        """
        exists, err = self.has_session(self.desk_session)
        if err:
            raise TmuxError(f"检查共享看板失败: {err}")
        if exists:
            self.configure_server_bindings()
            return False, f"复用已有共享看板 {self.desk_session}"

        cmd = custom_command or self._build_tui_command()
        proc = self.run(
            ["new-session", "-d", "-s", self.desk_session, "-n", "DASH", cmd]
        )
        if proc.returncode != 0:
            stderr = (proc.stderr or proc.stdout or "").strip()
            # 并发创建竞态复查：若另一终端刚好创建了 duplicate session，则复核复用
            if "duplicate session" in stderr.lower():
                exists2, err2 = self.has_session(self.desk_session)
                if exists2:
                    self.configure_server_bindings()
                    return False, f"并发复查命中已有共享看板 {self.desk_session}"
                raise TmuxError(f"并发创建复查失败: {err2 or stderr}")
            raise TmuxError(f"创建共享看板失败: {stderr}")

        self.configure_server_bindings()
        return True, f"已创建共享看板 {self.desk_session}"

    def is_inside_same_server(self) -> bool:
        tmux_env = os.environ.get("TMUX", "")
        if not tmux_env:
            return False
        sock_path = tmux_env.split(",")[0]
        return os.path.basename(sock_path) == self.socket

    def _web_client_file(self, client_tty: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", client_tty.strip("/")) or "unknown"
        return self.config.resolved_web_clients_dir / f"{safe}.json"

    def register_web_client(
        self,
        client_tty: str,
        *,
        bridge_pid: int,
        target_session: str,
        readonly: bool = False,
        label: str = "web",
    ) -> Optional[Path]:
        if not client_tty:
            return None
        try:
            d = self.config.resolved_web_clients_dir
            d.mkdir(parents=True, exist_ok=True)
            p = self._web_client_file(client_tty)
            tmp = p.with_suffix(".json.tmp")
            payload = {
                "client_tty": client_tty,
                "bridge_pid": int(bridge_pid),
                "target_session": target_session,
                "readonly": bool(readonly),
                "label": label,
                "connected_at_ms": int(time.time() * 1000),
            }
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
            return p
        except Exception:
            return None

    def unregister_web_client(self, client_tty: str) -> None:
        if not client_tty:
            return
        try:
            self._web_client_file(client_tty).unlink(missing_ok=True)
        except Exception:
            pass

    def load_web_clients(self) -> dict[str, dict[str, Any]]:
        d = self.config.resolved_web_clients_dir
        if not d.is_dir():
            return {}
        out: dict[str, dict[str, Any]] = {}
        for p in d.glob("*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                tty = str(data.get("client_tty") or "").strip()
                bpid = int(data.get("bridge_pid") or 0)
                if not tty or bpid <= 0:
                    p.unlink(missing_ok=True)
                    continue
                try:
                    os.kill(bpid, 0)
                except ProcessLookupError:
                    p.unlink(missing_ok=True)
                    continue
                except PermissionError:
                    pass
                out[tty] = data
            except Exception:
                continue
        return out

    def is_web_client(self, client_tty: str) -> bool:
        return bool(client_tty) and (client_tty in self.load_web_clients())

    def attach_or_switch_desk(self) -> int:
        """进入共享 DASH：在同 server 内仅切换当前 client，否则 attach 到共享 DASH。"""
        self.ensure_desk_session()
        if self.is_inside_same_server():
            proc = self.run(["switch-client", "-t", f"={self.desk_session}"])
            if proc.returncode != 0:
                raise TmuxError((proc.stderr or proc.stdout or "switch-client 失败").strip())
            return 0
        if (os.environ.get("TERM") or "").strip() in ("", "dumb"):
            os.environ["TERM"] = "xterm-256color"
        cmd = self._base_cmd() + ["attach-session", "-t", f"={self.desk_session}"]
        os.execvp(cmd[0], cmd)
        return 0  # unreachable

    def attach_or_switch_session(self, session_name: str) -> int:
        """直接附着或切换到指定受管会话（支持 CLI 与 Web 双向互连）。"""
        target = (session_name or "").strip()
        if not target:
            raise TmuxError("缺少目标 tmux 会话名称")
        exists, err = self.has_session(target)
        if err:
            raise TmuxError(err)
        if not exists:
            raise TmuxError(f"未找到共享终端会话 `{target}`（可能已退出）")
        self.configure_server_bindings()
        if self.is_inside_same_server():
            proc = self.run(["switch-client", "-t", f"={target}"])
            if proc.returncode != 0:
                raise TmuxError((proc.stderr or proc.stdout or "switch-client 失败").strip())
            return 0
        if (os.environ.get("TERM") or "").strip() in ("", "dumb"):
            os.environ["TERM"] = "xterm-256color"
        cmd = self._base_cmd() + ["attach-session", "-t", f"={target}"]
        os.execvp(cmd[0], cmd)
        return 0

    def kill_managed_session(self, session_name: str) -> tuple[bool, str]:
        """终止指定受管 tmux 会话（拒绝终止共享看板本身，终止前把非 Web 客户端切回看板）。"""
        target = (session_name or "").strip()
        if not target:
            return False, "缺少会话名称"
        if target == self.desk_session:
            return False, "禁止通过终端接口关闭共享总控看板会话"
        exists, err = self.has_session(target)
        if err:
            return False, err
        if not exists:
            return False, f"会话 `{target}` 不存在或已退出"

        web_clients = self.load_web_clients()
        desk_ok, _ = self.has_session(self.desk_session)
        if desk_ok:
            for c in self.list_clients().values():
                if c.client_session == target and c.client_tty not in web_clients:
                    self.run(["switch-client", "-c", c.client_tty, "-t", f"={self.desk_session}"])

        proc = self.run(["kill-session", "-t", f"={target}"])
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or "kill-session 失败").strip()
        return True, f"已关闭共享终端会话 {target}"

    def return_client_to_desk(self, client_tty: str) -> tuple[bool, str]:
        """F12 独立返回：仅将发起的 client_tty 切回共享 DASH，不影响其他终端。"""
        client_tty = (client_tty or "").strip()
        if not client_tty:
            return False, "缺少发起终端标识 (client_tty)"
        web_info = self.load_web_clients().get(client_tty)
        if web_info and web_info.get("target_session") != self.desk_session:
            self.display_message(client_tty, "CCDash: 当前为网页独立终端标签，请在网页标签栏切换会话")
            return False, "网页独立终端标签已固定目标会话，跳过 F12 切回看板"
        clients = self.list_clients()
        if client_tty not in clients:
            return False, f"发起终端 {client_tty} 未连接到当前 tmux({self.socket})"

        exists, err = self.has_session(self.desk_session)
        if err:
            self.display_message(client_tty, f"CCDash: 检查看板异常: {err}")
            return False, err
        if not exists:
            # 懒创建共享 DASH：外部透明托管会话首次按 F12 即可直接进入看板
            try:
                self.ensure_desk_session()
            except TmuxError as exc:
                msg = f"CCDash: 创建共享看板失败: {exc}"
                self.display_message(client_tty, msg)
                return False, msg

        proc = self.run(["switch-client", "-c", client_tty, "-t", f"={self.desk_session}"])
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "switch-client 失败").strip()
            self.display_message(client_tty, f"CCDash: 返回看板失败: {err_msg}")
            return False, err_msg

        # 回读核验：仅验证该 client 确实回到 DASH
        clients_after = self.list_clients()
        cinfo = clients_after.get(client_tty)
        if not cinfo or cinfo.client_session != self.desk_session:
            msg = "CCDash: 返回看板回读核验未通过"
            self.display_message(client_tty, msg)
            return False, msg
        return True, f"{client_tty} 已返回共享看板 {self.desk_session}"

    def display_message(self, client_tty: str, message: str) -> None:
        self.run(["display-message", "-c", client_tty, message])

    def inject_text(self, pane_id: str, text: str, *, buffer_name: str = "ccdash-task") -> None:
        """通过 tmux 缓冲粘贴多行文本并向目标 pane 发送 Enter（任务提示词注入）。"""
        proc = self.run(["load-buffer", "-b", buffer_name, "-"], input_text=text)
        if proc.returncode != 0:
            raise TmuxError((proc.stderr or proc.stdout or "tmux load-buffer 失败").strip())
        proc = self.run(["paste-buffer", "-b", buffer_name, "-t", pane_id, "-d"])
        if proc.returncode != 0:
            raise TmuxError((proc.stderr or proc.stdout or "tmux paste-buffer 失败").strip())
        proc = self.run(["send-keys", "-t", pane_id, "Enter"])
        if proc.returncode != 0:
            raise TmuxError((proc.stderr or proc.stdout or "tmux send-keys Enter 失败").strip())

    def cleanup_after_pane_exit(self) -> None:
        """透明托管/接管会话退出后：把从 DASH 切入的 CLI client 切回 DASH；
        发起终端与 Web PTY 桥接客户端保持自然 detach（Web 端收到 EOF 显示会话结束）。"""
        pane = (os.environ.get("TMUX_PANE") or "").strip()
        if not pane:
            return
        proc = self.run(["display-message", "-p", "-t", pane, "#{session_name}"])
        if proc.returncode != 0:
            return
        sess = (proc.stdout or "").strip()
        if not sess:
            return
        clients = self.list_clients()
        web_clients = self.load_web_clients()
        launch_tty = (os.environ.get("CCDASH_LAUNCH_TTY") or "").strip()
        desk_ok, _ = self.has_session(self.desk_session)
        if not desk_ok:
            return
        for c in clients.values():
            if c.client_session != sess:
                continue
            if launch_tty and c.client_tty == launch_tty:
                continue
            if c.client_tty in web_clients:
                continue
            self.run(["switch-client", "-c", c.client_tty, "-t", f"={self.desk_session}"])
