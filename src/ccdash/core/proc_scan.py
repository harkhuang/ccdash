"""Linux /proc 进程扫描与身份核验（仅读取当前用户权限范围内的进程元数据，不读取凭据与环境变量）。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class ProcInfo:
    pid: int
    ppid: int
    state: str
    proc_start: str            # /proc/<pid>/stat 第 22 字段 (starttime in clock ticks)
    tty: Optional[str]         # 如 /dev/pts/1
    cwd: Optional[str]
    cmdline: str
    argv: list[str] = field(default_factory=list)
    open_fds: list[str] = field(default_factory=list)  # 仅保留锁文件/jsonl/tty 路径

    @property
    def is_zombie(self) -> bool:
        return self.state == "Z"


def _read_proc_stat(pid: int, proc_root: Path) -> Optional[tuple[int, str, str]]:
    """返回 (ppid, state, proc_start)。"""
    try:
        raw = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        rparen = raw.rfind(")")
        if rparen < 0:
            return None
        fields = raw[rparen + 2 :].split()
        # fields[0] = state (field 3), fields[1] = ppid (field 4), fields[19] = starttime (field 22)
        if len(fields) < 20:
            return None
        return int(fields[1]), fields[0], fields[19]
    except Exception:
        return None


def _read_cmdline(pid: int, proc_root: Path) -> tuple[str, list[str]]:
    try:
        raw = (proc_root / str(pid) / "cmdline").read_bytes()
        if not raw:
            return "", []
        parts = [p.decode("utf-8", errors="replace") for p in raw.split(b"\x00") if p]
        return " ".join(parts), parts
    except Exception:
        return "", []


def _read_cwd(pid: int, proc_root: Path) -> Optional[str]:
    try:
        return os.readlink(proc_root / str(pid) / "cwd")
    except Exception:
        return None


def _read_interesting_fds(pid: int, proc_root: Path) -> tuple[Optional[str], list[str]]:
    """返回 (tty, interesting_fd_targets)。仅收集 tty、锁文件与 jsonl 路径。"""
    fd_dir = proc_root / str(pid) / "fd"
    tty: Optional[str] = None
    targets: list[str] = []
    try:
        entries = os.listdir(fd_dir)
    except Exception:
        return None, []
    for name in entries:
        try:
            target = os.readlink(fd_dir / name)
        except Exception:
            continue
        if target.startswith("/dev/pts/") or (target.startswith("/dev/tty") and target != "/dev/tty"):
            if name in ("0", "1", "2") or tty is None:
                tty = target
        elif (
            "thread-writer-locks" in target
            or target.endswith(".jsonl")
            or ("/.claude/" in target and target.endswith(".json"))
            or ("/antigravity-cli/presence/" in target and target.endswith(".lock"))
            or ("/antigravity-cli/conversations/" in target and target.endswith(".db"))
        ):
            targets.append(target)
    return tty, targets


def scan_user_processes(proc_root: Path = Path("/proc"), uid: Optional[int] = None) -> list[ProcInfo]:
    """扫描当前用户拥有的所有非僵尸进程。"""
    if not proc_root.is_dir():
        return []
    if uid is None and hasattr(os, "getuid"):
        uid = os.getuid()

    results: list[ProcInfo] = []
    try:
        names = os.listdir(proc_root)
    except Exception:
        return []

    for name in names:
        if not name.isdigit():
            continue
        pid = int(name)
        pdir = proc_root / name
        if uid is not None:
            try:
                if pdir.stat().st_uid != uid:
                    continue
            except Exception:
                continue
        stat = _read_proc_stat(pid, proc_root)
        if not stat:
            continue
        ppid, state, proc_start = stat
        if state == "Z":
            continue
        cmdline, argv = _read_cmdline(pid, proc_root)
        if not cmdline:
            continue
        cwd = _read_cwd(pid, proc_root)
        # 仅为潜在的 claude / codex / agy 进程读取 fd，降低 /proc 扫描开销
        low = cmdline.lower()
        exe = os.path.basename(argv[0]).lower() if argv else ""
        if "claude" in low or "codex" in low or exe in ("agy", "agy.exe") or "antigravity" in low:
            tty, fds = _read_interesting_fds(pid, proc_root)
        else:
            tty, fds = None, []
        results.append(
            ProcInfo(
                pid=pid,
                ppid=ppid,
                state=state,
                proc_start=proc_start,
                tty=tty,
                cwd=cwd,
                cmdline=cmdline,
                argv=argv,
                open_fds=fds,
            )
        )
    return results


def verify_process_identity(
    pid: int,
    expected_proc_start: Optional[str],
    proc_root: Path = Path("/proc"),
) -> Optional[ProcInfo]:
    """实时核验指定 PID 存活且 proc_start 匹配（防御 PID 复用）。"""
    stat = _read_proc_stat(pid, proc_root)
    if not stat:
        return None
    ppid, state, proc_start = stat
    if state == "Z":
        return None
    if expected_proc_start and str(proc_start) != str(expected_proc_start):
        return None
    cmdline, argv = _read_cmdline(pid, proc_root)
    cwd = _read_cwd(pid, proc_root)
    tty, fds = _read_interesting_fds(pid, proc_root)
    return ProcInfo(
        pid=pid,
        ppid=ppid,
        state=state,
        proc_start=proc_start,
        tty=tty,
        cwd=cwd,
        cmdline=cmdline,
        argv=argv,
        open_fds=fds,
    )
