"""外部只读会话「接管」：身份核验 → 终止原进程 → 确认死亡 → 托管终端原生 resume。"""

from __future__ import annotations

import os
import signal
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from ..models import RuntimeStatus

if TYPE_CHECKING:
    from .service import CCDashService


@dataclass
class TakeoverResult:
    ok: bool
    provider: str
    session_id: str
    reason: str = ""
    killed_pid: Optional[int] = None
    tmux_session: Optional[str] = None
    tmux_pane: Optional[str] = None
    requires_force: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _wait_dead(
    service: "CCDashService",
    pid: int,
    proc_start: Optional[str],
    *,
    timeout_s: float,
    sleep_fn: Callable[[float], None],
    now_fn: Callable[[], float],
    poll_s: float = 0.1,
) -> bool:
    deadline = now_fn() + timeout_s
    while True:
        if service.verify_live_process(pid, proc_start) is None:
            return True
        if now_fn() >= deadline:
            return False
        sleep_fn(poll_s)


def _default_launch(config, provider: str, session_id: str, cwd: Optional[str]) -> tuple[str, str]:
    from ..tmux_ctrl.launcher import start_resumed_session

    use_cwd = cwd if (cwd and os.path.isdir(cwd)) else None
    return start_resumed_session(config, provider, session_id, cwd=use_cwd)


def takeover_external(
    service: "CCDashService",
    provider: str,
    session_id: str,
    *,
    force: bool = False,
    kill_fn: Callable[[int, int], None] = os.kill,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.monotonic,
    launcher: Optional[Callable[[Any, str, str, Optional[str]], tuple[str, str]]] = None,
    term_wait_s: float = 3.0,
    kill_wait_s: float = 2.0,
) -> TakeoverResult:
    """接管外部启动的只读会话。

    安全顺序：核验身份 → SIGTERM → 等待/超时 SIGKILL → 复核死亡 → 才启动 resume。
    任何一环失败都中止，绝不先起新进程制造双跑。
    """
    sessions = service.refresh(full_history=False)
    target = next((s for s in sessions if s.provider == provider and s.session_id == session_id), None)
    if target is None:
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason="未找到目标会话（可能已退出）")
    if not target.can_takeover or target.runtime is None:
        reason = target.takeover_reason or target.jump_reason or "该会话不满足接管条件（仅外部启动且已核验 Session ID 的在线进程可接管）"
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason=reason)
    if target.status == RuntimeStatus.WORKING and not force:
        return TakeoverResult(
            ok=False,
            provider=provider,
            session_id=session_id,
            reason="目标进程当前正在工作，接管可能丢失本轮未落盘输出；需要二次强确认（force）",
            requires_force=True,
        )

    rt = target.runtime
    pid = rt.pid
    live = service.verify_live_process(pid, rt.proc_start)
    if live is None:
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason="接管前核验失败：目标进程已退出或 PID 已复用")
    if provider not in (live.cmdline or "").lower():
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason="接管前核验失败：目标进程命令行与 provider 不一致")

    # 1) 优雅终止
    try:
        kill_fn(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason=f"无权限终止目标进程 PID={pid}: {exc}")
    except OSError as exc:
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason=f"发送 SIGTERM 失败: {exc}")

    dead = _wait_dead(service, pid, rt.proc_start, timeout_s=term_wait_s, sleep_fn=sleep_fn, now_fn=now_fn)
    if not dead:
        # 2) 超时强杀
        try:
            kill_fn(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason=f"无权限强杀目标进程 PID={pid}: {exc}")
        except OSError as exc:
            return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason=f"发送 SIGKILL 失败: {exc}")
        dead = _wait_dead(service, pid, rt.proc_start, timeout_s=kill_wait_s, sleep_fn=sleep_fn, now_fn=now_fn)

    if not dead:
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason=f"目标进程 PID={pid} 在 SIGKILL 后仍未退出，已中止接管")

    # 3) 复核确认死亡后才启动新的托管 resume 进程
    if service.verify_live_process(pid, rt.proc_start) is not None:
        return TakeoverResult(ok=False, provider=provider, session_id=session_id, reason=f"复核失败：PID={pid} 仍存活，已中止接管")

    launch = launcher or _default_launch
    try:
        tmux_session, tmux_pane = launch(service.config, provider, session_id, target.cwd)
    except Exception as exc:
        return TakeoverResult(
            ok=False,
            provider=provider,
            session_id=session_id,
            reason=f"原进程已终止，但托管 resume 启动失败: {exc}",
            killed_pid=pid,
        )
    return TakeoverResult(
        ok=True,
        provider=provider,
        session_id=session_id,
        reason="已终止外部原进程并在托管终端 resume 新会话",
        killed_pid=pid,
        tmux_session=tmux_session,
        tmux_pane=tmux_pane,
    )
