"""tmux 控制平面（专用 socket `-L ccdash`，隔离共享 DASH、来源随事件传递、独立 F12 返回）。"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Optional

from ..config import CCDashConfig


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

    def _base_cmd(self) -> list[str]:
        tmux_bin = shutil.which("tmux") or "tmux"
        return [tmux_bin, "-L", self.socket]

    def run(self, args: list[str], *, check: bool = False, timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
        cmd = self._base_cmd() + args
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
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
        desk = self.desk_session
        py = shlex.quote(sys.executable)
        sock_env = f"CCDASH_TMUX_SOCKET={shlex.quote(self.socket)} CCDASH_DESK_SESSION={shlex.quote(desk)}"
        if os.environ.get("CCDASH_DATA_DIR"):
            sock_env += f" CCDASH_DATA_DIR={shlex.quote(os.environ['CCDASH_DATA_DIR'])}"
        if os.environ.get("CCDASH_CLAUDE_DIR"):
            sock_env += f" CCDASH_CLAUDE_DIR={shlex.quote(os.environ['CCDASH_CLAUDE_DIR'])}"
        if os.environ.get("CCDASH_CODEX_DIR"):
            sock_env += f" CCDASH_CODEX_DIR={shlex.quote(os.environ['CCDASH_CODEX_DIR'])}"
        if os.environ.get("CCDASH_AGY_DIR"):
            sock_env += f" CCDASH_AGY_DIR={shlex.quote(os.environ['CCDASH_AGY_DIR'])}"

        # 基础服务器选项（不修改 detach-on-destroy）
        for opt in (
            ["set-option", "-g", "mouse", "on"],
            ["set-option", "-g", "escape-time", "10"],
            ["set-option", "-g", "focus-events", "on"],
            ["set-option", "-g", "allow-passthrough", "on"],
            ["set-option", "-g", "status-style", "bg=#0f172a,fg=#94a3b8"],
            ["set-option", "-g", "status-left", "#[bg=#10b981,fg=#020617,bold] CCDash #[default] #S "],
            ["set-option", "-g", "status-right", " F12 返回共享看板 | %H:%M "],
        ):
            self.run(opt)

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
            "CCDASH_AGY_DIR",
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

    def attach_or_switch_desk(self) -> int:
        """进入共享 DASH：在同 server 内仅切换当前 client，否则 attach 到共享 DASH。"""
        self.ensure_desk_session()
        if self.is_inside_same_server():
            proc = self.run(["switch-client", "-t", f"={self.desk_session}"])
            if proc.returncode != 0:
                raise TmuxError((proc.stderr or proc.stdout or "switch-client 失败").strip())
            return 0
        cmd = self._base_cmd() + ["attach-session", "-t", f"={self.desk_session}"]
        os.execvp(cmd[0], cmd)
        return 0  # unreachable

    def return_client_to_desk(self, client_tty: str) -> tuple[bool, str]:
        """F12 独立返回：仅将发起的 client_tty 切回共享 DASH，不影响其他终端。"""
        client_tty = (client_tty or "").strip()
        if not client_tty:
            return False, "缺少发起终端标识 (client_tty)"
        clients = self.list_clients()
        if client_tty not in clients:
            return False, f"发起终端 {client_tty} 未连接到当前 tmux({self.socket})"

        exists, err = self.has_session(self.desk_session)
        if err:
            self.display_message(client_tty, f"CCDash: 检查看板异常: {err}")
            return False, err
        if not exists:
            msg = f"CCDash: 共享看板未运行，请执行 ccdash 重新打开（不误切其他工程）"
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

    def capture_pane(self, pane_id: str, *, include_ansi: bool = True, lines: int = 40) -> Optional[str]:
        """抓取指定 pane 当前可见屏幕（含可选 ANSI 颜色序列，用于精确区分 placeholder 与未提交草稿）。"""
        args = ["capture-pane", "-p", "-t", pane_id]
        if include_ansi:
            args.insert(1, "-e")
        if lines > 0:
            args.extend(["-S", f"-{lines}"])
        proc = self.run(args)
        if proc.returncode != 0:
            return None
        return proc.stdout

    def get_pane_runtime_flags(self, pane_id: str) -> Optional[dict[str, object]]:
        """实时读取单个 pane 的运行标志（是否死亡、是否 copy-mode、光标位置、会话/TTY）。"""
        fmt = "#{session_name}\t#{pane_id}\t#{pane_tty}\t#{pane_pid}\t#{pane_dead}\t#{pane_in_mode}\t#{alternate_on}\t#{cursor_x}\t#{cursor_y}\t#{pane_current_command}"
        proc = self.run(["display-message", "-t", pane_id, "-p", fmt])
        if proc.returncode != 0:
            return None
        line = proc.stdout.strip()
        parts = line.split("\t")
        if len(parts) < 10:
            return None
        try:
            return {
                "session_name": parts[0],
                "pane_id": parts[1],
                "pane_tty": parts[2],
                "pane_pid": int(parts[3] or 0),
                "pane_dead": parts[4] == "1",
                "pane_in_mode": parts[5] == "1",
                "alternate_on": parts[6] == "1",
                "cursor_x": int(parts[7] or 0),
                "cursor_y": int(parts[8] or 0),
                "pane_current_command": parts[9],
            }
        except ValueError:
            return None

    def paste_text_to_pane(self, pane_id: str, text: str, buffer_name: str) -> tuple[bool, str]:
        """使用独立命名 buffer + bracketed paste (-p) 安全投递文本，不经 shell 转义，天然支持中文/多行/代码/特殊字符。"""
        cmd_load = self._base_cmd() + ["load-buffer", "-b", buffer_name, "-"]
        try:
            proc_load = subprocess.run(
                cmd_load,
                input=text,
                capture_output=True,
                text=True,
                timeout=5.0,
            )
        except Exception as exc:
            return False, f"tmux load-buffer 异常: {exc}"
        if proc_load.returncode != 0:
            err = (proc_load.stderr or proc_load.stdout or f"rc={proc_load.returncode}").strip()
            return False, f"tmux load-buffer 失败: {err}"

        proc_paste = self.run(["paste-buffer", "-d", "-p", "-b", buffer_name, "-t", pane_id])
        if proc_paste.returncode != 0:
            # 失败时清理临时 buffer，避免残留
            self.run(["delete-buffer", "-b", buffer_name])
            err = (proc_paste.stderr or proc_paste.stdout or f"rc={proc_paste.returncode}").strip()
            return False, f"tmux paste-buffer 失败: {err}"
        return True, "ok"

    def send_key_to_pane(self, pane_id: str, key: str) -> tuple[bool, str]:
        """向指定 pane 发送单个控制键（如 Enter / Escape）。"""
        proc = self.run(["send-keys", "-t", pane_id, key])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()
            return False, f"tmux send-keys {key} 失败: {err}"
        return True, "ok"
