"""多端共享的唯一入口：在用户原有终端里“原生”启动 claude，并让 Web 与其他终端实时同步同一个原生会话。

用法（用户无需记任何 ccdash 命令）：
    claude            # 与原来完全一样地使用；背后跑在专用 tmux(-L ccdash) 里，Web 页面即刻打开一模一样的同步终端
    ccdash ls         # 列出所有共享中的 Claude 会话
    ccdash attach     # 在另一个终端加入同一个会话（Ctrl-b d 脱离，会话不结束）
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from ..config import CCDashConfig
from ..core.proc_scan import scan_user_processes
from .server import TmuxController, TmuxError

PROVIDERS = ("claude",)
SHIM_MARKER = "# ccdash-shim"
_PREFIX = {"claude": "cc"}

# 非交互/管理类调用：原样直通，绝不放进 tmux（否则 `claude -p`、管道、脚本都会被破坏）
_PASSTHROUGH_FLAGS = {"-p", "--print", "-h", "--help", "-v", "-V", "--version"}
_SUBCOMMANDS = {
    "claude": {
        "accept-program", "agents", "attach", "auth", "auto-mode", "doctor", "gateway", "import",
        "install", "logs", "mcp", "plugin", "plugins", "purge", "setup-token", "update", "upgrade",
        "migrate-installer", "config", "project", "help", "stop", "kill", "respawn", "rm", "ps",
    },
}


def shim_dir(config: CCDashConfig) -> Path:
    return config.data_dir / "shims"


def _is_shim(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return SHIM_MARKER.encode() in fh.read(512)
    except OSError:
        return False


def resolve_real_binary(provider: str, config: CCDashConfig) -> Optional[str]:
    """在 PATH 中找到真实可执行文件（跳过 ccdash 自己的 shim 目录）。"""
    sdir = os.path.realpath(str(shim_dir(config)))
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or os.path.realpath(entry) == sdir:
            continue
        cand = os.path.join(entry, provider)
        if os.path.isfile(cand) and os.access(cand, os.X_OK) and not _is_shim(cand):
            return cand
    return None


def passthrough_reason(config: CCDashConfig, provider: str, args: list[str]) -> Optional[str]:
    """返回需要原样直通的原因；None 表示应当共享启动。"""
    if os.environ.get("CCDASH_BYPASS"):
        return "CCDASH_BYPASS"
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return "non-interactive"
    if TmuxController(config).is_inside_same_server():
        return "already-shared"
    if not shutil.which("tmux"):
        return "no-tmux"
    if any(a in _PASSTHROUGH_FLAGS for a in args):
        return "flag"
    if args and args[0] in _SUBCOMMANDS.get(provider, set()):
        return "subcommand"
    return None


def _session_name(provider: str, cwd: str) -> str:
    proj = re.sub(r"[^a-zA-Z0-9_-]+", "-", os.path.basename(cwd.rstrip("/")) or "root").strip("-")[:20] or "work"
    return f"{_PREFIX[provider]}-{proj.lower()}-{time.strftime('%H%M%S')}{random.randint(0, 99):02d}"


def _term_size() -> tuple[int, int]:
    try:
        sz = os.get_terminal_size(sys.stdout.fileno())
        return max(sz.columns, 20), max(sz.lines, 5)
    except OSError:
        return 120, 36


def _attach(ctrl: TmuxController, name: str) -> int:
    """在当前终端接入会话；若当前已在别的 tmux 中则嵌套（清掉 TMUX 变量）。"""
    if ctrl.is_inside_same_server():
        return ctrl.run(["switch-client", "-t", f"={name}"]).returncode
    env = {k: v for k, v in os.environ.items() if k != "TMUX"}
    return subprocess.call(ctrl._base_cmd() + ["attach-session", "-t", f"={name}"], env=env)


def _extract_resume_target(args: list[str]) -> Optional[str]:
    """若命令行包含 `--resume <sid>` 或 `-r <sid>`，提取目标 session_id（无值时返回 None）。"""
    for idx, tok in enumerate(args):
        if tok in ("--resume", "-r") and idx + 1 < len(args):
            val = args[idx + 1].strip()
            if val and not val.startswith("-"):
                return val
        if tok.startswith("--resume="):
            val = tok.split("=", 1)[1].strip()
            if val:
                return val
    return None


def find_running_tmux_session_for_sid(config: CCDashConfig, target_sid: str) -> Optional[str]:
    """若指定 Claude session_id 已在专用 tmux 中在线运行，直接返回其 tmux_session 名称，避免启动重复副本。"""
    sessions_dir = config.claude_dir / "sessions"
    if not sessions_dir.is_dir():
        return None
    ctrl = TmuxController(config)
    panes = ctrl.list_panes()
    if not panes:
        return None
    panes_by_tty = {p.pane_tty: p for p in panes if p.pane_tty}
    live_by_pid = {p.pid: p for p in scan_user_processes()}

    for reg_file in sessions_dir.glob("*.json"):
        try:
            data = json.loads(reg_file.read_text(encoding="utf-8"))
            sid = str(data.get("sessionId") or "")
            pid = int(data.get("pid") or 0)
            pstart = str(data.get("procStart") or "")
        except Exception:
            continue
        if not sid or pid <= 0:
            continue
        if sid != target_sid and not sid.startswith(target_sid):
            continue
        proc = live_by_pid.get(pid)
        if not proc or (pstart and str(proc.proc_start) != pstart) or not proc.tty:
            continue
        pane = panes_by_tty.get(proc.tty)
        if pane:
            return pane.session_name
    return None


def _prune_idle_auto_resumed(ctrl: TmuxController, max_keep: int = 3) -> None:
    """回收超出数量上限、且当前无任何终端/网页客户端附着的后台自动唤醒会话，防止资源堆积。"""
    fmt = "#{session_name}\t#{session_attached}\t#{session_created}"
    proc = ctrl.run(["list-sessions", "-F", fmt])
    if proc.returncode != 0:
        return
    detached_auto: list[tuple[int, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        sname, attached, created = parts[0], parts[1], parts[2]
        if sname.startswith("ccr-") and attached == "0":
            try:
                detached_auto.append((int(created), sname))
            except ValueError:
                detached_auto.append((0, sname))
    detached_auto.sort()
    while len(detached_auto) > max_keep:
        _, victim = detached_auto.pop(0)
        ctrl.run(["kill-session", "-t", f"={victim}"])


def start_background_claude_session(
    config: CCDashConfig,
    args: list[str],
    *,
    cwd: Optional[str] = None,
    cols: int = 120,
    rows: int = 36,
) -> Optional[str]:
    """由 Web 端无感唤醒历史 Claude 会话（后台启动于专用 tmux 中，两端可随时共同操作）。"""
    real = resolve_real_binary("claude", config) or shutil.which("claude")
    if not real:
        return None
    ctrl = TmuxController(config)
    _prune_idle_auto_resumed(ctrl, max_keep=3)

    work_dir = cwd if (cwd and os.path.isdir(cwd)) else str(config.home_dir)
    proj = re.sub(r"[^a-zA-Z0-9_-]+", "-", os.path.basename(work_dir.rstrip("/")) or "root").strip("-")[:20] or "work"
    name = f"ccr-{proj.lower()}-{time.strftime('%H%M%S')}{random.randint(0, 99):02d}"

    env_flags: list[str] = []
    for k, v in os.environ.items():
        if k in ("TMUX", "TMUX_PANE") or "\n" in v or "=" in k or not k:
            continue
        env_flags += ["-e", f"{k}={v}"]
    env_flags += ["-e", "CCDASH_SHARED=1"]

    safe_cols = max(20, min(int(cols or 120), 500))
    safe_rows = max(5, min(int(rows or 36), 250))
    proc = ctrl.run(
        [
            "new-session",
            "-d",
            "-x",
            str(safe_cols),
            "-y",
            str(safe_rows),
            "-s",
            name,
            "-c",
            work_dir,
            *env_flags,
            "--",
            real,
            *args,
        ],
        timeout=15,
    )
    if proc.returncode != 0:
        return None
    ctrl.configure_server()
    return name


def run_agent(config: CCDashConfig, provider: str, args: list[str]) -> int:
    """`ccdash run claude [args...]`：原生启动 claude，并默认共享给 Web 与其他终端。"""
    if provider not in PROVIDERS:
        print(f"ccdash: 仅支持 claude（不支持 {provider}）", file=sys.stderr)
        return 2
    real = resolve_real_binary(provider, config)
    if not real:
        print(f"ccdash: 未找到真实的 `{provider}` 命令（PATH 中除 ccdash shim 外没有）", file=sys.stderr)
        return 127

    if passthrough_reason(config, provider, args) is not None:
        os.execv(real, [real, *args])

    ctrl = TmuxController(config)

    # 若用户执行 `claude --resume <sid>` 且该会话此刻已在共享 tmux 中运行，直接无缝接入同一对话框
    resume_sid = _extract_resume_target(args)
    if resume_sid:
        existing_tmux = find_running_tmux_session_for_sid(config, resume_sid)
        if existing_tmux:
            ctrl.configure_server()
            return _attach(ctrl, existing_tmux)

    cwd = os.getcwd()
    name = _session_name(provider, cwd)
    cols, rows = _term_size()
    env_flags: list[str] = []
    for k, v in os.environ.items():
        if k in ("TMUX", "TMUX_PANE") or "\n" in v or "=" in k or not k:
            continue
        env_flags += ["-e", f"{k}={v}"]
    env_flags += ["-e", "CCDASH_SHARED=1"]

    try:
        proc = ctrl.run(
            ["new-session", "-d", "-x", str(cols), "-y", str(rows), "-s", name, "-c", cwd, *env_flags, "--", real, *args],
            timeout=15,
        )
        if proc.returncode != 0:
            raise TmuxError((proc.stderr or proc.stdout or "new-session 失败").strip())
        ctrl.configure_server()
    except TmuxError as exc:
        print(f"ccdash: 共享启动失败（{exc}），改为原样启动（网页将看不到此会话）", file=sys.stderr)
        os.execv(real, [real, *args])

    _attach(ctrl, name)
    if ctrl.has_session(name)[0]:
        print(f"[ccdash] 已脱离，claude 仍在后台运行。重新接入: ccdash attach {name}", file=sys.stderr)
    return 0


def list_sessions(config: CCDashConfig) -> list[dict[str, str]]:
    ctrl = TmuxController(config)
    fmt = "#{session_name}\t#{session_attached}\t#{session_created}\t#{pane_current_path}\t#{pane_dead}"
    proc = ctrl.run(["list-panes", "-a", "-F", fmt])
    out: list[dict[str, str]] = []
    if proc.returncode != 0:
        return out
    for line in proc.stdout.splitlines():
        p = line.split("\t")
        if len(p) < 5 or not (p[0].startswith("cc-") or p[0].startswith("ccr-")):
            continue
        out.append({"name": p[0], "provider": "claude", "clients": p[1], "created": p[2], "cwd": p[3]})
    return out


def _fmt_sessions(rows: list[dict[str, str]]) -> str:
    lines = [f"{'NAME':<30} {'终端数':<5} CWD"]
    for r in rows:
        lines.append(f"{r['name']:<30} {r['clients']:<6} {r['cwd']}")
    return "\n".join(lines)


def cmd_ls(config: CCDashConfig) -> int:
    rows = list_sessions(config)
    if not rows:
        print("当前没有共享中的 Claude 会话。直接运行 claude 即可创建（需先执行一次 ccdash setup）。")
        return 0
    print(_fmt_sessions(rows))
    return 0


def cmd_attach(config: CCDashConfig, query: Optional[str]) -> int:
    rows = list_sessions(config)
    if not rows:
        print("当前没有可接入的共享 Claude 会话。", file=sys.stderr)
        return 1
    if query:
        exact = [r for r in rows if r["name"] == query]
        hits = exact or [r for r in rows if query in r["name"] or query in r["cwd"] or query == r["provider"]]
    else:
        hits = rows
    if not hits:
        print(f"没有匹配 `{query}` 的会话：\n{_fmt_sessions(rows)}", file=sys.stderr)
        return 1
    if len(hits) > 1:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(f"匹配到多个会话，请指定名称：\n{_fmt_sessions(hits)}", file=sys.stderr)
            return 2
        for i, r in enumerate(hits, 1):
            print(f"  {i}. {r['name']:<30} {r['cwd']}")
        try:
            idx = int(input("接入哪个？序号: ").strip()) - 1
            target = hits[idx]
        except (ValueError, IndexError, EOFError):
            return 2
    else:
        target = hits[0]
    return _attach(TmuxController(config), target["name"])


# ---------------------------------------------------------------- setup / uninstall

_RC_START = "# >>> ccdash shims >>>"
_RC_END = "# <<< ccdash shims <<<"
_EXEC_ZSH_RE = re.compile(r"^([ \t]*if\b[^\n]*zsh[^\n]*\n(?:.*\n)*?[ \t]*exec[ \t]+\S*zsh\b)", re.M)


def _rc_files(config: CCDashConfig) -> list[Path]:
    return [config.home_dir / ".bashrc", config.home_dir / ".zshrc"]


def _strip_block(text: str) -> str:
    return re.sub(rf"\n?{re.escape(_RC_START)}.*?{re.escape(_RC_END)}\n?", "\n", text, flags=re.S)


def _inject_block(rc_path: Path, old_text: str, block: str) -> str:
    cleaned = _strip_block(old_text)
    if rc_path.name == ".bashrc":
        # 若 .bashrc 在交互模式下直接 exec zsh，必须把 PATH 放在 exec zsh 之前，否则 bash->zsh 切换前不生效
        m = _EXEC_ZSH_RE.search(cleaned)
        if m:
            pos = m.start()
            return cleaned[:pos].rstrip() + "\n\n" + block + "\n" + cleaned[pos:].lstrip("\n")
    return cleaned.rstrip() + ("\n\n" if cleaned.strip() else "") + block


def setup(config: CCDashConfig, uninstall: bool = False) -> int:
    sdir = shim_dir(config)
    rcs = [p for p in _rc_files(config) if p.exists() or p.name == ".bashrc"]
    if uninstall:
        shutil.rmtree(sdir, ignore_errors=True)
        for rc in rcs:
            if rc.exists():
                rc.write_text(_strip_block(rc.read_text(encoding="utf-8")).rstrip() + "\n", encoding="utf-8")
        print("已移除 claude 共享 shim 与 shell 配置（正在运行的会话不受影响）。")
        return 0

    sdir.mkdir(parents=True, exist_ok=True)
    # 清理旧版本遗留的非 claude shim
    for obsolete in ("codex", "agy"):
        obs_path = sdir / obsolete
        if obs_path.exists():
            obs_path.unlink()

    if not resolve_real_binary("claude", config):
        print("未在 PATH 中找到 claude，未安装 shim。", file=sys.stderr)
        return 1

    shim = sdir / "claude"
    shim.write_text(
        f'#!/bin/sh\n{SHIM_MARKER}\nexec "{sys.executable}" -m ccdash.cli run claude "$@"\n', encoding="utf-8"
    )
    shim.chmod(0o755)

    block = f'{_RC_START}\nexport PATH="{sdir}:$PATH"\n{_RC_END}\n'
    for rc in rcs:
        old = rc.read_text(encoding="utf-8") if rc.exists() else ""
        rc.write_text(_inject_block(rc, old, block), encoding="utf-8")
    print(f"已为 claude 安装共享 shim（{sdir}）并写入 shell 配置。")
    print("打开新终端（或重新加载 shell）后，直接运行 claude 即可在终端与 Web 页面实时同步。")
    return 0
