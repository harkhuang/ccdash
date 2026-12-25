"""受管原始 AI 会话启动器：`ccdash start claude|codex|agy [args...]`。

特性：
- 在专用 `tmux -L ccdash` 中启动原生 claude、codex 或 agy（AGY 不提供任何危险权限跳过入口），完整保留参数、当前工作目录和终端环境。
- 不修改 tmux 的 `detach-on-destroy`；AI 正常退出后按原生 shell 行为回到交互 shell。
- 自动记录托管登记信息，便于 CCDash 精准关联并启用绿色 [进入] 按钮。
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import time
from pathlib import Path
from typing import Optional

from ..config import CCDashConfig
from ..core.proc_scan import scan_user_processes
from ..core.registry import ManagedRecord, ManagedRegistry
from .server import TmuxController, TmuxError


def _sanitize_session_token(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-")
    return (cleaned[:20] or "work").lower()


def start_managed_session(
    config: CCDashConfig,
    provider: str,
    extra_args: list[str],
    *,
    cwd: Optional[str] = None,
    detach: bool = False,
    binary_override: Optional[str] = None,
    session_name_override: Optional[str] = None,
) -> tuple[str, str]:
    """在专用 tmux server 中创建可共享的原始 AI 会话。

    返回 (tmux_session_name, pane_id)。当 detach=False 时直接 attach/switch 进入交互会话。
    """
    if provider not in ("claude", "codex", "agy"):
        raise ValueError(f"不支持的 Provider: {provider}（仅支持 claude、codex 或 agy）")

    work_dir = os.path.abspath(cwd or os.getcwd())
    binary = binary_override or shutil.which(provider)
    if not binary:
        raise TmuxError(f"未在 PATH 中找到 `{provider}` 命令，请先确认已安装")

    ctrl = TmuxController(config)
    config.ensure_dirs()

    proj = _sanitize_session_token(os.path.basename(work_dir.rstrip("/\\")) or "root")
    prefix = {"claude": "cc", "codex": "cx", "agy": "ag"}[provider]
    ts_suffix = time.strftime("%H%M%S") + f"-{os.getpid() % 1000:03d}"
    sess_name = session_name_override or f"{prefix}-{proj}-{ts_suffix}"

    # 构建原生命令：AGY 不再提供任何危险权限跳过入口；即使调用方显式传入 --dangerously-skip-permissions 也会被移除。执行完 AI 后回落到用户默认登录 shell
    shell_bin = os.environ.get("SHELL") or "/bin/bash"
    effective_args = list(extra_args)
    if provider == "agy":
        effective_args = [a for a in effective_args if a != "--dangerously-skip-permissions"]
    cmd_argv = [binary] + effective_args
    quoted_cmd = " ".join(shlex.quote(a) for a in cmd_argv)
    inner_cmd = f"{quoted_cmd}; exec {shlex.quote(shell_bin)} -l"

    proc = ctrl.run(
        [
            "new-session",
            "-d",
            "-s",
            sess_name,
            "-c",
            work_dir,
            "-n",
            provider,
            shell_bin,
            "-lc",
            inner_cmd,
        ]
    )
    if proc.returncode != 0:
        raise TmuxError((proc.stderr or proc.stdout or "创建托管会话失败").strip())

    # 确保服务器级 F12 与守卫绑定生效（不影响已有会话）
    ctrl.configure_server_bindings()

    # 获取刚创建的 pane 信息并登记（若进程尚未 exec 完成则短轮询最多 1.5s）
    pane_info = None
    for p in ctrl.list_panes():
        if p.session_name == sess_name:
            pane_info = p
            break

    if pane_info:
        reg = ManagedRegistry(config.managed_dir)
        started_ms = int(time.time() * 1000)
        target_pid = pane_info.pane_pid
        target_start = ""
        for _ in range(15):
            procs = scan_user_processes()
            # 寻找该 pane_tty 上的目标 AI 进程
            candidates = [
                pr
                for pr in procs
                if pr.tty == pane_info.pane_tty
                and (provider in pr.cmdline.lower() or pr.pid == pane_info.pane_pid)
            ]
            ai_cands = [pr for pr in candidates if provider in os.path.basename(pr.argv[0]).lower() or provider in pr.cmdline.lower()]
            chosen = ai_cands[-1] if ai_cands else (candidates[-1] if candidates else None)
            if chosen:
                target_pid = chosen.pid
                target_start = chosen.proc_start
                if provider in chosen.cmdline.lower():
                    break
            time.sleep(0.1)

        if target_start:
            reg.write(
                ManagedRecord(
                    provider=provider,
                    pid=target_pid,
                    proc_start=target_start,
                    tmux_socket=config.tmux_socket,
                    tmux_session=pane_info.session_name,
                    tmux_window=pane_info.window_index,
                    tmux_pane=pane_info.pane_id,
                    pane_tty=pane_info.pane_tty,
                    cwd=work_dir,
                    started_at_ms=started_ms,
                )
            )

    if not detach:
        if ctrl.is_inside_same_server():
            ctrl.run(["switch-client", "-t", f"={sess_name}"], check=True)
        else:
            attach_cmd = ctrl._base_cmd() + ["attach-session", "-t", f"={sess_name}"]
            os.execvp(attach_cmd[0], attach_cmd)

    return sess_name, pane_info.pane_id if pane_info else ""
