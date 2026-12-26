"""tmux 控制平面：专用 socket `-L ccdash`，供命令行与 Web 共享同一个原生 agent 终端。"""

from __future__ import annotations

import os
import shutil
import subprocess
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

    def _resolve_tmux_bin(self) -> str:
        home = self.config.home_dir
        for cand in (
            home / ".local" / "tmux" / "bin" / "tmux",
            home / ".local" / "bin" / "tmux",
        ):
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        return shutil.which("tmux") or "tmux"

    def build_client_env(self, base: Optional[dict[str, str]] = None) -> dict[str, str]:
        """构造包含离线 bundle231 tmux 所需 TERMINFO 与 LD_LIBRARY_PATH 的自愈运行环境。"""
        env = dict(os.environ if base is None else base)
        home = self.config.home_dir
        tinfo = home / ".local" / "tmux" / "share" / "terminfo"
        tlib = home / ".local" / "tmux" / "lib"
        if (tinfo / "x" / "xterm-256color").is_file():
            env.setdefault("TERMINFO", str(tinfo))
            env.setdefault("TERMINFO_DIRS", f"{tinfo}:/usr/share/terminfo:/lib/terminfo")
        if tlib.is_dir():
            cur_ld = env.get("LD_LIBRARY_PATH", "")
            parts = [p for p in cur_ld.split(":") if p]
            if str(tlib) not in parts:
                env["LD_LIBRARY_PATH"] = ":".join([str(tlib), *parts])
        return env

    def _base_cmd(self) -> list[str]:
        tmux_bin = self._resolve_tmux_bin()
        return [tmux_bin, "-u", "-L", self.socket, "-f", "/dev/null"]

    def run(self, args: list[str], *, check: bool = False, timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
        cmd = self._base_cmd() + args
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self.build_client_env(),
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

    def configure_server(self) -> None:
        """对专用 server 设置“完全原生”的选项（只作用于 -L <socket>，不碰用户全局 tmux）。"""
        for opt in (
            ["set-option", "-g", "status", "off"],
            ["set-option", "-g", "mouse", "on"],
            ["set-option", "-g", "window-size", "latest"],
            ["set-window-option", "-g", "aggressive-resize", "on"],
            ["set-option", "-g", "escape-time", "10"],
            ["set-option", "-g", "focus-events", "on"],
            ["set-option", "-g", "allow-passthrough", "on"],
            ["set-option", "-g", "history-limit", "50000"],
            ["set-option", "-g", "extended-keys", "on"],
            ["set-option", "-ga", "terminal-features", ",*:RGB"],
        ):
            self.run(opt)
        # 确保移除旧版本可能残留在常驻 server 中的拦截键位
        self.run(["unbind-key", "-n", "F12"])
        for key in ("J", "N"):
            self.run(["unbind-key", "-T", "root", key])

    def is_inside_same_server(self) -> bool:
        tmux_env = os.environ.get("TMUX", "")
        if not tmux_env:
            return False
        return os.path.basename(tmux_env.split(",")[0]) == self.socket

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
                env=self.build_client_env(),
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
