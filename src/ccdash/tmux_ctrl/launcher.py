"""受管原始 AI 会话启动器。

- `ccdash start claude|codex [args...]`：显式在专用 tmux 中启动托管会话（保留退出后 shell）。
- 透明托管（透明 shell 钩子内部调用）：用户敲 `claude`/`codex` 后直接进入专用 tmux，
  完整透传调用方环境变量，退出后发起终端回到原 shell。
- 接管续跑（resume）：终止外部进程后，在专用 tmux 中启动原生 `--resume` 新会话。
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from ..config import CCDashConfig
from ..core.proc_scan import scan_user_processes
from ..core.registry import ManagedRecord, ManagedRegistry
from .server import TmuxController, TmuxError

_SUPPORTED_PROVIDERS = ("claude", "codex", "shell")


def _sanitize_session_token(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-")
    return (cleaned[:20] or "work").lower()


def _new_session_name(config: CCDashConfig, provider: str, work_dir: str, *, override: Optional[str] = None) -> str:
    if override:
        return override
    proj = _sanitize_session_token(os.path.basename(work_dir.rstrip("/\\")) or "root")
    prefix_map = {"claude": "cc", "codex": "cx", "shell": "sh"}
    prefix = prefix_map.get(provider, "sh")
    ts_suffix = time.strftime("%H%M%S") + f"-{os.getpid() % 1000:03d}"
    return f"{prefix}-{proj}-{ts_suffix}"


def _collect_pane_env(config: CCDashConfig, *, launch_tty: str = "") -> list[tuple[str, str]]:
    """完整透传发起 shell 环境，附加 ccdash 托管上下文（排除 TMUX/TMUX_PANE 防嵌套标识污染）。"""
    skip = {"TMUX", "TMUX_PANE", "CCDASH_MANAGED", "CCDASH_LAUNCH_TTY"}
    overrides = {
        "CCDASH_MANAGED": "1",
        "CCDASH_LAUNCH_TTY": launch_tty,
        "CCDASH_TMUX_SOCKET": config.tmux_socket,
        "CCDASH_DESK_SESSION": config.desk_session_name,
        "CCDASH_DATA_DIR": str(config.data_dir),
        "CCDASH_CLAUDE_DIR": str(config.claude_dir),
        "CCDASH_CODEX_DIR": str(config.codex_dir),
        "CCDASH_USER_HOME": str(config.home_dir),
    }
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        if not k or k in skip or k in overrides:
            continue
        env[k] = v
    env.update(overrides)
    return list(env.items())


def _build_inner_command(
    binary: str,
    extra_args: list[str],
    *,
    keep_shell: bool,
    cleanup_on_exit: bool,
    shell_bin: str,
    provider: str = "",
) -> str:
    if provider == "shell" and not extra_args:
        quoted_cmd = f"{shlex.quote(binary)} -l"
    else:
        quoted_cmd = " ".join(shlex.quote(a) for a in [binary] + list(extra_args))
    if cleanup_on_exit:
        py = shlex.quote(sys.executable)
        return f"{quoted_cmd}; __ccdash_rc=$?; {py} -m ccdash.cli _pane-exit --rc=$__ccdash_rc; exit $__ccdash_rc"
    if keep_shell and provider != "shell":
        return f"{quoted_cmd}; exec {shlex.quote(shell_bin)} -l"
    return quoted_cmd


def _create_session_pane(
    config: CCDashConfig,
    ctrl: TmuxController,
    *,
    provider: str,
    extra_args: list[str],
    work_dir: str,
    sess_name: str,
    binary: str,
    launch_tty: str,
    keep_shell: bool,
    cleanup_on_exit: bool,
) -> Optional[object]:
    ctrl.ensure_min_version()
    shell_bin = os.environ.get("SHELL") or "/bin/bash"
    if not os.path.isfile(shell_bin):
        shell_bin = shutil.which("bash") or "/bin/sh"
    inner_cmd = _build_inner_command(
        binary,
        extra_args,
        keep_shell=keep_shell,
        cleanup_on_exit=cleanup_on_exit,
        shell_bin=shell_bin,
        provider=provider,
    )

    cmd: list[str] = [
        "new-session",
        "-d",
        "-s",
        sess_name,
        "-c",
        work_dir,
        "-n",
        provider,
    ]
    for k, v in _collect_pane_env(config, launch_tty=launch_tty):
        cmd.extend(["-e", f"{k}={v}"])
    cmd.extend([shell_bin, "-lc", inner_cmd])

    proc = ctrl.run(cmd)
    if proc.returncode != 0:
        raise TmuxError((proc.stderr or proc.stdout or "创建托管会话失败").strip())

    ctrl.configure_server_bindings()

    pane_info = None
    for _ in range(20):
        for p in ctrl.list_panes():
            if p.session_name == sess_name:
                pane_info = p
                break
        if pane_info is not None:
            break
        time.sleep(0.05)
    return pane_info


def _write_managed_record(
    config: CCDashConfig,
    provider: str,
    ctrl: TmuxController,
    pane_info: object,
    work_dir: str,
    started_ms: int,
) -> None:
    if pane_info is None:
        return
    reg = ManagedRegistry(config.managed_dir)
    target_pid = getattr(pane_info, "pane_pid", 0)
    target_start = ""
    pane_tty = getattr(pane_info, "pane_tty", "")
    for _ in range(15):
        procs = scan_user_processes()
        candidates = [
            pr
            for pr in procs
            if pr.tty == pane_tty
            and (provider in pr.cmdline.lower() or pr.pid == getattr(pane_info, "pane_pid", 0))
        ]
        ai_cands = [pr for pr in candidates if provider in os.path.basename(pr.argv[0]).lower() or provider in pr.cmdline.lower()]
        chosen = ai_cands[-1] if ai_cands else (candidates[-1] if candidates else None)
        if chosen:
            target_pid = chosen.pid
            target_start = chosen.proc_start
            if provider in chosen.cmdline.lower():
                break
        time.sleep(0.1)

    if not target_start:
        return
    try:
        reg.write(
            ManagedRecord(
                provider=provider,
                pid=target_pid,
                proc_start=target_start,
                tmux_socket=config.tmux_socket,
                tmux_session=getattr(pane_info, "session_name", ""),
                tmux_window=str(getattr(pane_info, "window_index", "0")),
                tmux_pane=getattr(pane_info, "pane_id", ""),
                pane_tty=pane_tty,
                cwd=work_dir,
                started_at_ms=started_ms,
            )
        )
    except Exception:
        # 登记仅是诊断增强，失败不得影响会话本身
        pass


def _write_managed_record_async(
    config: CCDashConfig,
    provider: str,
    ctrl: TmuxController,
    pane_info: object,
    work_dir: str,
    started_ms: int,
) -> None:
    t = threading.Thread(
        target=_write_managed_record,
        args=(config, provider, ctrl, pane_info, work_dir, started_ms),
        daemon=True,
    )
    t.start()


def _resolve_binary(provider: str, binary_override: Optional[str]) -> str:
    if provider not in _SUPPORTED_PROVIDERS:
        raise ValueError(f"不支持的 Provider: {provider}（仅支持 claude、codex 或 shell）")
    if provider == "shell":
        if binary_override:
            return binary_override
        env_sh = (os.environ.get("SHELL") or "").strip()
        if env_sh and os.path.isfile(env_sh) and os.access(env_sh, os.X_OK):
            return env_sh
        return shutil.which("bash") or shutil.which("zsh") or shutil.which("sh") or "/bin/bash"
    binary = binary_override or shutil.which(provider)
    if not binary:
        raise TmuxError(f"未在 PATH 中找到 `{provider}` 命令，请先确认已安装")
    return binary


def _attach_env() -> dict[str, str]:
    env = dict(os.environ)
    if (env.get("TERM") or "").strip() in ("", "dumb"):
        env["TERM"] = "xterm-256color"
    return env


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
    """在专用 tmux server 中创建可共享的原始 AI 或 Shell 会话（显式 `ccdash start` / Web 新建路径）。"""
    if provider not in _SUPPORTED_PROVIDERS:
        raise ValueError(f"不支持的 Provider: {provider}（仅支持 claude、codex 或 shell）")

    work_dir = os.path.abspath(cwd or os.getcwd())
    if not os.path.isdir(work_dir):
        raise TmuxError(f"工作目录不存在: {work_dir}")
    binary = _resolve_binary(provider, binary_override)
    ctrl = TmuxController(config)
    config.ensure_dirs()
    sess_name = _new_session_name(config, provider, work_dir, override=session_name_override)

    is_shell = provider == "shell"
    pane_info = _create_session_pane(
        config,
        ctrl,
        provider=provider,
        extra_args=list(extra_args),
        work_dir=work_dir,
        sess_name=sess_name,
        binary=binary,
        launch_tty="",
        keep_shell=not is_shell,
        cleanup_on_exit=is_shell,
    )

    if pane_info:
        started_ms = int(time.time() * 1000)
        _write_managed_record_async(config, provider, ctrl, pane_info, work_dir, started_ms)

    if not detach:
        if ctrl.is_inside_same_server():
            ctrl.run(["switch-client", "-t", f"={sess_name}"], check=True)
        else:
            if (os.environ.get("TERM") or "").strip() in ("", "dumb"):
                os.environ["TERM"] = "xterm-256color"
            attach_cmd = ctrl._base_cmd() + ["attach-session", "-t", f"={sess_name}"]
            os.execvp(attach_cmd[0], attach_cmd)

    return sess_name, getattr(pane_info, "pane_id", "") if pane_info else ""


def start_transparent_session(
    config: CCDashConfig,
    provider: str,
    extra_args: list[str],
    *,
    cwd: Optional[str] = None,
    binary_override: Optional[str] = None,
    session_name_override: Optional[str] = None,
) -> tuple[str, str, int]:
    """透明托管启动：原生二进制或交互 Shell 直接运行，退出后发起终端回到原 shell。

    返回 (tmux_session_name, pane_id, tmux attach 退出码)。
    """
    if provider not in _SUPPORTED_PROVIDERS:
        raise ValueError(f"不支持的 Provider: {provider}（仅支持 claude、codex 或 shell）")
    if not sys.stdin.isatty():
        raise TmuxError("透明托管需要在交互式 TTY 终端中运行")
    launch_tty = os.ttyname(sys.stdin.fileno())

    work_dir = os.path.abspath(cwd or os.getcwd())
    if not os.path.isdir(work_dir):
        raise TmuxError(f"工作目录不存在: {work_dir}")
    binary = _resolve_binary(provider, binary_override)
    ctrl = TmuxController(config)
    if ctrl.is_inside_same_server():
        raise TmuxError("已在 ccdash 专用 tmux 内，请直接运行原生命令")
    config.ensure_dirs()
    sess_name = _new_session_name(config, provider, work_dir, override=session_name_override)

    pane_info = _create_session_pane(
        config,
        ctrl,
        provider=provider,
        extra_args=list(extra_args),
        work_dir=work_dir,
        sess_name=sess_name,
        binary=binary,
        launch_tty=launch_tty,
        keep_shell=False,
        cleanup_on_exit=True,
    )

    started_ms = int(time.time() * 1000)
    if pane_info:
        _write_managed_record_async(config, provider, ctrl, pane_info, work_dir, started_ms)

    attach_cmd = ctrl._base_cmd() + ["attach-session", "-t", f"={sess_name}"]
    proc = subprocess.run(attach_cmd, env=_attach_env())
    return sess_name, getattr(pane_info, "pane_id", "") if pane_info else "", proc.returncode


def start_task_session(
    config: CCDashConfig,
    provider: str,
    *,
    cwd: Optional[str] = None,
    extra_args: Optional[list[str]] = None,
    binary_override: Optional[str] = None,
    session_name_override: Optional[str] = None,
) -> tuple[str, str]:
    """为编排任务启动 detached 托管原生 AI 会话（保留交互能力，可随时 [进入] 接管）。"""
    if provider not in _SUPPORTED_PROVIDERS:
        raise ValueError(f"不支持的 Provider: {provider}（仅支持 claude 或 codex）")
    work_dir = os.path.abspath(cwd or os.getcwd())
    binary = _resolve_binary(provider, binary_override)
    ctrl = TmuxController(config)
    config.ensure_dirs()
    sess_name = _new_session_name(config, provider, work_dir, override=session_name_override)

    pane_info = _create_session_pane(
        config,
        ctrl,
        provider=provider,
        extra_args=list(extra_args or []),
        work_dir=work_dir,
        sess_name=sess_name,
        binary=binary,
        launch_tty="",
        keep_shell=False,
        cleanup_on_exit=True,
    )
    started_ms = int(time.time() * 1000)
    if pane_info:
        _write_managed_record_async(config, provider, ctrl, pane_info, work_dir, started_ms)
    return sess_name, getattr(pane_info, "pane_id", "") if pane_info else ""


def resume_args(provider: str, session_id: str) -> list[str]:
    if provider == "claude":
        return ["--resume", session_id]
    if provider == "codex":
        return ["resume", session_id]
    raise ValueError(f"不支持的 Provider: {provider}")


def start_resumed_session(
    config: CCDashConfig,
    provider: str,
    session_id: str,
    *,
    cwd: Optional[str] = None,
    binary_override: Optional[str] = None,
    session_name_override: Optional[str] = None,
) -> tuple[str, str]:
    """在专用 tmux 中启动原生 resume 新会话（detached，供接管流程使用）。"""
    if provider not in _SUPPORTED_PROVIDERS:
        raise ValueError(f"不支持的 Provider: {provider}（仅支持 claude 或 codex）")
    work_dir = os.path.abspath(cwd or os.getcwd())
    binary = _resolve_binary(provider, binary_override)
    ctrl = TmuxController(config)
    config.ensure_dirs()
    sess_name = _new_session_name(config, provider, work_dir, override=session_name_override)

    pane_info = _create_session_pane(
        config,
        ctrl,
        provider=provider,
        extra_args=resume_args(provider, session_id),
        work_dir=work_dir,
        sess_name=sess_name,
        binary=binary,
        launch_tty="",
        keep_shell=False,
        cleanup_on_exit=True,
    )
    started_ms = int(time.time() * 1000)
    if pane_info:
        _write_managed_record_async(config, provider, ctrl, pane_info, work_dir, started_ms)
    return sess_name, getattr(pane_info, "pane_id", "") if pane_info else ""
