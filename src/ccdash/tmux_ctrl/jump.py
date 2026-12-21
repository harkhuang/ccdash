"""统一精准跳转引擎：`execute_jump(service, provider, session_id, source_client)`。

严格执行 8 环核验：
界面选中对象 -> Provider -> 完整 Session/Thread ID -> 实际进程及 proc_start
-> TTY -> tmux pane -> 发起操作的 client -> 实际切换后回读校验。

任何一环不确定即拒绝跳转，不猜测相邻行、不自动试跳其他目标、不推进已读。
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from ..core.proc_scan import verify_process_identity
from ..models import JumpResult
from .server import TmuxController

if TYPE_CHECKING:
    from ..core.service import CCDashService


def _redact_sid(sid: str) -> str:
    if len(sid) <= 12:
        return sid
    return f"{sid[:8]}…{sid[-4:]}"


def log_jump_event(
    log_path: Path,
    *,
    action: str,
    page: str,
    provider: str,
    session_id: str,
    source_client: str,
    target_pane: Optional[str],
    actual_pane: Optional[str],
    ok: bool,
    reason: str,
) -> None:
    """最小一行式脱敏诊断日志（绝不记录正文、凭据、环境变量或用户输入）。"""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        line = (
            f"{ts} action={action} page={page} ok={'1' if ok else '0'} "
            f"provider={provider} sid={_redact_sid(session_id)} "
            f"src={source_client or '-'} target={target_pane or '-'} "
            f"actual={actual_pane or '-'} reason={reason.replace(chr(10), ' ')}\n"
        )
        with log_path.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        # 日志写入失败不能影响正常读写与跳转
        pass


def execute_jump(
    service: "CCDashService",
    *,
    provider: str,
    session_id: str,
    source_client: str,
    action: str = "jump",
    page: str = "home",
    tmux: Optional[TmuxController] = None,
) -> JumpResult:
    """将唯一发起终端 `source_client` 定向切换到已核验的原始 AI 会话 pane。"""
    ctrl = tmux or TmuxController(service.config)
    log_path = service.config.jump_log_path

    def _fail(reason: str, target_session: Optional[str] = None, target_pane: Optional[str] = None,
              actual_session: Optional[str] = None, actual_pane: Optional[str] = None) -> JumpResult:
        log_jump_event(
            log_path,
            action=action,
            page=page,
            provider=provider,
            session_id=session_id,
            source_client=source_client,
            target_pane=target_pane,
            actual_pane=actual_pane,
            ok=False,
            reason=reason,
        )
        return JumpResult(
            ok=False,
            provider=provider,
            session_id=session_id,
            source_client=source_client,
            target_session=target_session,
            target_pane=target_pane,
            actual_session=actual_session,
            actual_pane=actual_pane,
            reason=reason,
        )

    # 1. 校验发起客户端来源（禁止猜测、禁止回退到“第一条 client”或“最近活跃”）
    src = (source_client or "").strip()
    if not src:
        return _fail("缺少发起终端来源 (source_client)，已拒绝猜测跳转")

    clients_before = ctrl.list_clients()
    src_info = clients_before.get(src)
    if src_info is None:
        return _fail(f"发起终端 {src} 不在当前 tmux({ctrl.socket}) 活跃客户端列表中（可能已断开或过期）")

    # 2. 按完整 (provider, session_id) 实时刷新并查找唯一目标
    sessions = service.refresh(full_history=False)
    matches = [s for s in sessions if s.provider == provider and s.session_id == session_id]
    if not matches:
        return _fail(f"未找到目标会话 {provider}:{_redact_sid(session_id)}（可能已消失）")
    if len(matches) > 1:
        return _fail(f"目标会话存在歧义（命中 {len(matches)} 条），拒绝跳转")

    target = matches[0]
    if target.is_unlinked:
        return _fail("目标进程尚处于待关联状态，未核验完整 Session ID，拒绝跳转")
    if not target.can_jump or not target.terminal.can_jump:
        return _fail(target.jump_reason or target.terminal.reason or "目标会话当前为只读状态")
    if target.runtime is None:
        return _fail("目标会话缺少活跃运行实例信息，拒绝跳转")

    # 3. 跳转前保存“最后一条已完成回复”的水位快照（跳转期间/之后新到的回复必须保持未读）
    pre_msg_id = target.latest_completed_msg_id
    pre_msg_ts = target.latest_completed_msg_ts_ms
    pre_msg_ord = target.latest_completed_msg_ordinal

    # 4. 切换前最后复核：PID + procStart + TTY + tmux pane 一致性
    expected_pane = target.terminal.tmux_pane
    expected_sess = target.terminal.tmux_session
    expected_tty = target.terminal.pane_tty
    if not expected_pane or not expected_sess or not expected_tty:
        return _fail("目标终端绑定不完整（缺少 tmux session/pane/tty）")

    if target.terminal.tmux_socket and target.terminal.tmux_socket != ctrl.socket:
        return _fail(
            f"目标位于不同 tmux socket ({target.terminal.tmux_socket} != {ctrl.socket})，拒绝跨实例跳转",
            target_session=expected_sess,
            target_pane=expected_pane,
        )

    # 实时检查 OS 进程身份（若运行在真实 Linux /proc 上；支持注入的 proc_scanner 测试）
    live_proc = service.verify_live_process(target.runtime.pid, target.runtime.proc_start)
    if live_proc is None:
        return _fail(
            f"切换前复核失败：目标进程 PID={target.runtime.pid} 已退出或 procStart 发生复用变化",
            target_session=expected_sess,
            target_pane=expected_pane,
        )
    if live_proc.tty and live_proc.tty != expected_tty:
        return _fail(
            f"切换前复核失败：目标进程 TTY({live_proc.tty}) 与目标 pane TTY({expected_tty}) 不一致",
            target_session=expected_sess,
            target_pane=expected_pane,
        )

    panes = ctrl.list_panes()
    pane_map = {p.pane_id: p for p in panes}
    pinfo = pane_map.get(expected_pane)
    if pinfo is None or pinfo.session_name != expected_sess or pinfo.pane_tty != expected_tty:
        return _fail(
            f"切换前复核失败：目标 tmux pane {expected_pane} 不存在或已变化",
            target_session=expected_sess,
            target_pane=expected_pane,
        )

    # 5. 只对发起 client 执行定向切换（显式 -c <src> -t <pane_id>）
    proc = ctrl.run(["switch-client", "-c", src, "-t", expected_pane])
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"switch-client 退出码 {proc.returncode}").strip()
        return _fail(
            f"tmux 定向切换失败: {err}",
            target_session=expected_sess,
            target_pane=expected_pane,
        )

    # 6. 切换后回读校验（仅返回码为 0 不算成功！）
    clients_after = ctrl.list_clients()
    c_after = clients_after.get(src)
    if c_after is None:
        return _fail(
            f"回读校验失败：发起终端 {src} 在切换后不可见",
            target_session=expected_sess,
            target_pane=expected_pane,
        )
    if c_after.client_session != expected_sess or c_after.pane_id != expected_pane:
        # 尝试安全恢复到原会话
        ctrl.run(["switch-client", "-c", src, "-t", f"={src_info.client_session}"])
        return _fail(
            f"回读校验失败：实际落点 ({c_after.client_session}/{c_after.pane_id}) 与预期 ({expected_sess}/{expected_pane}) 不一致",
            target_session=expected_sess,
            target_pane=expected_pane,
            actual_session=c_after.client_session,
            actual_pane=c_after.pane_id,
        )

    # 再次复核目标进程仍在预期 pane 上存活
    live_proc_after = service.verify_live_process(target.runtime.pid, target.runtime.proc_start)
    if live_proc_after is None:
        ctrl.run(["switch-client", "-c", src, "-t", f"={src_info.client_session}"])
        return _fail(
            f"回读校验失败：目标进程 PID={target.runtime.pid} 在切换瞬间退出",
            target_session=expected_sess,
            target_pane=expected_pane,
            actual_session=c_after.client_session,
            actual_pane=c_after.pane_id,
        )

    # 7. 核验完全通过：按跳转前保存的位置单调推进已读
    marked_id: Optional[str] = None
    if pre_msg_id and pre_msg_ts > 0:
        rs = service.read_state_mgr.mark_read_up_to(
            provider,
            session_id,
            message_id=pre_msg_id,
            timestamp_ms=pre_msg_ts,
            ordinal=pre_msg_ord,
            source=f"jump:{action}",
        )
        if rs:
            marked_id = rs.read_message_id

    log_jump_event(
        log_path,
        action=action,
        page=page,
        provider=provider,
        session_id=session_id,
        source_client=src,
        target_pane=expected_pane,
        actual_pane=c_after.pane_id,
        ok=True,
        reason="ok",
    )
    return JumpResult(
        ok=True,
        provider=provider,
        session_id=session_id,
        source_client=src,
        target_session=expected_sess,
        target_pane=expected_pane,
        actual_session=c_after.client_session,
        actual_pane=c_after.pane_id,
        reason="核验通过，已精准切入原始会话",
        marked_read_msg_id=marked_id,
    )
