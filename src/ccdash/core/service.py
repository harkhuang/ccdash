"""CCDash 核心统一服务：全量发现、增量同步、终端绑定核验、已读同步、统计趋势与 Doctor 自检。"""

from __future__ import annotations

import os
import time
from datetime import datetime
from typing import Any, Callable, Optional

from ..config import CCDashConfig
from ..db import CCDashDB
from ..models import (
    Message,
    Project,
    Provider,
    RuntimeInstance,
    RuntimeStatus,
    Session,
    TerminalBinding,
    TokenUsage,
)
from ..providers.agy import AgyProvider, _is_agy_interactive_process
from ..providers.base import ParsedSessionData, normalize_project_key
from ..providers.claude import ClaudeProvider
from ..providers.codex import CodexProvider
from ..tmux_ctrl.server import TmuxController, TmuxPaneInfo
from .analytics import aggregate_projects, build_overview_and_trends, local_day_start_ms
from .proc_scan import ProcInfo, scan_user_processes, verify_process_identity
from .read_state import ReadStateManager, compute_unread
from .registry import ManagedRecord, ManagedRegistry
from .sender import SessionSender


class CCDashService:
    """被 TUI、Web API 和 CLI 共同使用的统一数据核心。"""

    def __init__(
        self,
        config: Optional[CCDashConfig] = None,
        *,
        proc_scanner: Optional[Callable[[], list[ProcInfo]]] = None,
        proc_verifier: Optional[Callable[[int, Optional[str]], Optional[ProcInfo]]] = None,
        tmux_controller: Optional[TmuxController] = None,
    ):
        self.config = config or CCDashConfig.from_env()
        self.config.ensure_dirs()
        self.db = CCDashDB(self.config.db_path)
        self.read_state_mgr = ReadStateManager(self.db)
        self.registry = ManagedRegistry(self.config.managed_dir)
        self.claude = ClaudeProvider(self.config.claude_dir)
        self.codex = CodexProvider(self.config.codex_dir)
        self.agy = AgyProvider(self.config.agy_dir)
        self.tmux = tmux_controller or TmuxController(self.config)
        self._proc_scanner = proc_scanner or scan_user_processes
        self._proc_verifier = proc_verifier or (lambda pid, ps: verify_process_identity(pid, ps))
        self._last_sessions: list[Session] = []
        self._last_projects: list[Project] = []
        self._last_analytics: dict[str, Any] = {}
        self._last_refresh_ms: int = 0
        self.sender = SessionSender(self)

    def verify_live_process(self, pid: int, expected_proc_start: Optional[str]) -> Optional[ProcInfo]:
        return self._proc_verifier(pid, expected_proc_start)

    def _bind_terminal(
        self,
        inst: RuntimeInstance,
        panes_by_tty: dict[str, TmuxPaneInfo],
        managed_by_pid: dict[tuple[int, str], ManagedRecord],
    ) -> TerminalBinding:
        """实时核验运行实例是否绑定到专用 tmux socket 的有效 pane。"""
        if not inst.tty:
            return TerminalBinding(
                can_jump=False,
                reason="后台无 TTY 进程，无法交互进入（仅支持只读阅读）",
                source_kind="non_tmux",
            )

        pane = panes_by_tty.get(inst.tty)
        mrec = managed_by_pid.get((inst.pid, inst.proc_start))

        if pane is None:
            if mrec is not None:
                return TerminalBinding(
                    can_jump=False,
                    reason=f"曾由 ccdash 托管，但 tmux({self.config.tmux_socket}) 中未找到 TTY {inst.tty} 对应 pane",
                    managed=True,
                    source_kind="non_tmux",
                )
            return TerminalBinding(
                can_jump=False,
                reason=f"运行在普通 SSH / VS Code 终端 ({inst.tty})，不在专用 tmux({self.config.tmux_socket}) 中（如需进入请使用 ccdash start {inst.provider}）",
                source_kind="non_tmux",
            )

        if pane.session_name == self.config.desk_session_name:
            return TerminalBinding(
                can_jump=False,
                reason="进程位于共享看板本身 pane，拒绝自跳",
                source_kind="unknown",
            )

        if mrec is not None:
            if mrec.tmux_pane != pane.pane_id or mrec.pane_tty != pane.pane_tty:
                return TerminalBinding(
                    can_jump=False,
                    reason="托管登记 pane/tty 与实时 tmux 核验冲突，拒绝跳转",
                    managed=True,
                    source_kind="unknown",
                )

        if inst.association_state != "verified" or not inst.session_id:
            reason = (
                "绑定中：等待 AI 会话完成登记"
                if inst.association_state == "binding"
                else f"待关联（{inst.association_reason or '尚未确认完整 Session ID'}），暂不允许精准跳转"
            )
            return TerminalBinding(
                can_jump=False,
                reason=reason,
                tmux_socket=self.config.tmux_socket,
                tmux_session=pane.session_name,
                tmux_window=pane.window_index,
                tmux_pane=pane.pane_id,
                pane_tty=pane.pane_tty,
                pane_pid=pane.pane_pid,
                managed=mrec is not None,
                source_kind="managed_tmux" if mrec else "direct_tmux",
            )

        return TerminalBinding(
            can_jump=True,
            reason=f"已核验：tmux({self.config.tmux_socket}) {pane.session_name}/{pane.pane_id} ({pane.pane_tty})",
            tmux_socket=self.config.tmux_socket,
            tmux_session=pane.session_name,
            tmux_window=pane.window_index,
            tmux_pane=pane.pane_id,
            pane_tty=pane.pane_tty,
            pane_pid=pane.pane_pid,
            managed=mrec is not None,
            source_kind="managed_tmux" if mrec else "direct_tmux",
        )

    def refresh(self, *, full_history: bool = True, now_ts: Optional[float] = None) -> list[Session]:
        """全量融合：进程扫描 + 双 Provider 增量日志 + tmux 实时核验 + 已读状态 + Token 统计。"""
        now_s = now_ts if now_ts is not None else time.time()
        today_start_ms = local_day_start_ms(now_s)

        # 1. 扫描进程与 tmux pane
        procs = self._proc_scanner()
        live_by_pid = {p.pid: p for p in procs}
        managed_records = self.registry.load_all(live_by_pid)
        managed_by_pid = {(r.pid, r.proc_start): r for r in managed_records}

        panes = self.tmux.list_panes()
        panes_by_tty = {p.pane_tty: p for p in panes if p.pane_tty}

        # 2. 发现多 Provider 运行实例
        runtime_instances: list[RuntimeInstance] = []
        runtime_instances.extend(self.claude.discover_runtime_instances(procs))
        runtime_instances.extend(self.codex.discover_runtime_instances(procs))
        runtime_instances.extend(self.agy.discover_runtime_instances(procs))

        runtime_by_key: dict[tuple[str, str], RuntimeInstance] = {}
        unlinked_instances: list[RuntimeInstance] = []

        for inst in runtime_instances:
            inst.terminal = self._bind_terminal(inst, panes_by_tty, managed_by_pid)
            if inst.session_id and inst.association_state == "verified":
                key = (inst.provider, inst.session_id)
                if key in runtime_by_key:
                    # 同 sid 多进程冲突时，优先保留可跳且较新的实例，但标明诊断
                    prev = runtime_by_key[key]
                    if inst.terminal.can_jump and not prev.terminal.can_jump:
                        runtime_by_key[key] = inst
                else:
                    runtime_by_key[key] = inst
            else:
                unlinked_instances.append(inst)

        # 3. 增量同步各 Provider 磁盘日志与历史索引
        parsed_claude = self.claude.sync_sessions(self.db, full_history=full_history)
        parsed_codex = self.codex.sync_sessions(self.db, full_history=full_history)
        parsed_agy = self.agy.sync_sessions(self.db, full_history=full_history)
        parsed_all: dict[tuple[str, str], ParsedSessionData] = {}
        for sid, p in parsed_claude.items():
            parsed_all[(Provider.CLAUDE.value, sid)] = p
        for sid, p in parsed_codex.items():
            parsed_all[(Provider.CODEX.value, sid)] = p
        for sid, p in parsed_agy.items():
            parsed_all[(Provider.AGY.value, sid)] = p

        # 4. 加载全部持久化已读水位
        read_states = self.read_state_mgr.get_all()

        # 5. 合并日志会话与活跃运行实例（按完整 (provider, session_id) 合并，不重复计数）
        all_keys = set(parsed_all.keys()) | set(runtime_by_key.keys())
        sessions: list[Session] = []

        for key in all_keys:
            prov, sid = key
            parsed = parsed_all.get(key)
            rt = runtime_by_key.get(key)
            rs = read_states.get(key)

            cwd = (rt.cwd if rt and rt.cwd else None) or (parsed.cwd if parsed else None) or "unknown"
            proj_key, proj_name = normalize_project_key(cwd)

            # 计算运行状态（严格独立于未读状态！）
            if rt is not None:
                is_online = True
                status = rt.status
                status_reason = rt.status_reason
                # Codex / Agy 运行状态结合最新生命周期事件 / summaries 状态细分
                if prov in (Provider.CODEX.value, Provider.AGY.value) and parsed and parsed.inferred_live_status:
                    st_map = {
                        "working": RuntimeStatus.WORKING,
                        "waiting": RuntimeStatus.WAITING,
                        "idle": RuntimeStatus.IDLE,
                    }
                    status = st_map.get(parsed.inferred_live_status, status)
                    status_reason = parsed.inferred_live_reason or status_reason
                terminal = rt.terminal
                can_jump = terminal.can_jump
                jump_reason = terminal.reason
            else:
                is_online = False
                status = RuntimeStatus.CLOSED
                status_reason = "对应进程未在当前主机运行（历史会话）"
                terminal = TerminalBinding(
                    can_jump=False,
                    reason="会话进程已退出，仅可阅读历史消息",
                    source_kind="exited",
                )
                can_jump = False
                jump_reason = terminal.reason

            created_ms = min(
                [
                    t
                    for t in (
                        (parsed.created_at_ms or 0) if parsed else 0,
                        (rt.started_at_ms or 0) if rt else 0,
                    )
                    if t > 0
                ]
                or [0]
            )
            last_act_ms = max(
                (parsed.last_activity_ms or 0) if parsed else 0,
                (rt.status_updated_at_ms or 0) if rt else 0,
                (rt.started_at_ms or 0) if rt else 0,
            )

            latest_comp_id = parsed.latest_completed_msg_id if parsed else None
            latest_comp_ts = parsed.latest_completed_msg_ts_ms if parsed else 0
            latest_comp_ord = parsed.latest_completed_msg_ordinal if parsed else 0
            latest_user_ts = parsed.latest_real_user_ts_ms if parsed else 0

            is_unread = compute_unread(
                latest_completed_msg_id=latest_comp_id,
                latest_completed_msg_ts_ms=latest_comp_ts,
                latest_completed_msg_ordinal=latest_comp_ord,
                latest_real_user_ts_ms=latest_user_ts,
                read_state=rs,
            )

            started_today = created_ms >= today_start_ms
            has_today_activity = (
                last_act_ms >= today_start_ms
                or latest_user_ts >= today_start_ms
                or latest_comp_ts >= today_start_ms
            )

            needs_attention = ""
            if status == RuntimeStatus.WAITING:
                needs_attention = status_reason or "等待人工确认或权限审批"
            elif is_unread:
                needs_attention = "AI 已完成新回复，尚未阅读"
            elif status == RuntimeStatus.UNKNOWN:
                needs_attention = status_reason

            away_summary = ""
            if is_unread and parsed and parsed.latest_summary:
                away_summary = f"最新回复：{parsed.latest_summary}"
            elif status == RuntimeStatus.WAITING:
                away_summary = status_reason

            sess = Session(
                provider=prov,
                session_id=sid,
                project_key=proj_key,
                project_name=proj_name,
                cwd=cwd,
                git_branch=parsed.git_branch if parsed else None,
                title=(parsed.title if parsed and parsed.title else f"{prov} 会话 {sid[:8]}"),
                latest_summary=(
                    parsed.latest_summary
                    if parsed and parsed.latest_summary
                    else ("在线运行中，尚无对话记录（零 Token）" if is_online else "无摘要")
                ),
                model=parsed.model if parsed else None,
                source_path=parsed.source_path if parsed else None,
                history_backend=parsed.history_backend if parsed else "none",
                can_discover=True,
                can_read=parsed.can_read if parsed else False,
                read_reason=(
                    parsed.read_reason
                    if parsed
                    else "会话刚启动，尚未生成对话日志（零 Token）"
                ),
                can_jump=can_jump,
                jump_reason=jump_reason,
                status=status,
                status_reason=status_reason,
                is_online=is_online,
                is_unlinked=False,
                is_unread=is_unread,
                unread_count=1 if is_unread else 0,
                latest_completed_msg_id=latest_comp_id,
                latest_completed_msg_ts_ms=latest_comp_ts,
                latest_completed_msg_ordinal=latest_comp_ord,
                latest_real_user_ts_ms=latest_user_ts,
                message_count=parsed.message_count if parsed else 0,
                read_state=rs,
                created_at_ms=created_ms,
                last_activity_ms=last_act_ms,
                has_today_activity=has_today_activity,
                started_today=started_today,
                usage=parsed.usage if parsed else TokenUsage(total_tokens=0, requests=0, accounting_note="零 Token 在线会话"),
                runtime=rt,
                terminal=terminal,
                tool_stats=dict(parsed.tool_stats) if parsed else {},
                file_reads=dict(parsed.file_reads) if parsed else {},
                anomalies=list(parsed.anomalies) if parsed else [],
                needs_attention_reason=needs_attention,
                what_happened_while_away=away_summary,
            )
            sessions.append(sess)

        # 6. 加入无法可靠关联 Session ID 的活跃进程（显式标为“待关联”，禁止错误匹配）
        for inst in unlinked_instances:
            cwd = inst.cwd or "unknown"
            proj_key, proj_name = normalize_project_key(cwd)
            unlinked_sid = f"unlinked:{inst.provider}:{inst.pid}:{inst.proc_start}"
            now_ms = int(now_s * 1000)
            sessions.append(
                Session(
                    provider=inst.provider,
                    session_id=unlinked_sid,
                    project_key=proj_key,
                    project_name=proj_name,
                    cwd=cwd,
                    title=f"[待关联] {inst.provider} PID {inst.pid}",
                    latest_summary=inst.association_reason,
                    can_discover=True,
                    can_read=False,
                    read_reason="待关联进程：尚未确认完整 Session ID，无法打开对应日志",
                    can_jump=False,
                    jump_reason=inst.terminal.reason,
                    status=RuntimeStatus.UNKNOWN,
                    status_reason=inst.status_reason or inst.association_reason,
                    is_online=True,
                    is_unlinked=True,
                    is_unread=False,
                    created_at_ms=inst.started_at_ms or now_ms,
                    last_activity_ms=inst.started_at_ms or now_ms,
                    has_today_activity=True,
                    started_today=True,
                    usage=TokenUsage(accounting_note="待关联进程：未关联到日志，Token 数据不可用"),
                    runtime=inst,
                    terminal=inst.terminal,
                    needs_attention_reason=inst.association_reason,
                )
            )

        # 7. 回填今日 Token 用量与近 5 分钟消耗（统计隔离：来源于去重 token_events）
        analytics = build_overview_and_trends(self.db, sessions, now_ts=now_s)
        today_by_s = analytics["today_by_session"]
        r5m_by_s = analytics["recent5m_by_session"]
        for s in sessions:
            sk = (s.provider, s.session_id)
            tb = today_by_s.get(sk)
            if tb:
                s.today_usage = TokenUsage(
                    input_tokens=tb["input"],
                    output_tokens=tb["output"],
                    cache_read_tokens=tb["cache_read"],
                    cache_write_tokens=tb["cache_write"],
                    total_tokens=tb["total"],
                    requests=tb["requests"],
                    model=s.model,
                )
                s.has_today_activity = True
            else:
                s.today_usage = TokenUsage(
                    input_tokens=0,
                    output_tokens=0,
                    cache_read_tokens=0,
                    cache_write_tokens=0,
                    total_tokens=0,
                    requests=0,
                    model=s.model,
                )
            s.recent_5m_tokens = r5m_by_s.get(sk, 0)

        # 默认稳定排序：等待 > 工作 > 未读 > 在线 > 最近活动
        status_rank = {
            RuntimeStatus.WAITING: 0,
            RuntimeStatus.WORKING: 1,
            RuntimeStatus.IDLE: 2,
            RuntimeStatus.UNKNOWN: 3,
            RuntimeStatus.CLOSED: 4,
        }
        sessions.sort(
            key=lambda s: (
                0 if s.status == RuntimeStatus.WAITING else 1,
                0 if s.is_unread else 1,
                0 if s.is_online else 1,
                status_rank.get(s.status, 9),
                -s.last_activity_ms,
                s.stable_key,
            )
        )

        self._last_sessions = sessions
        self._last_projects = aggregate_projects(sessions)
        self._last_analytics = analytics
        self._last_refresh_ms = int(now_s * 1000)
        return sessions

    def partition_home_sessions(
        self,
        sessions: list[Session],
        *,
        include_folded: bool = False,
    ) -> tuple[list[Session], list[Session]]:
        """首页收录规则：
        默认展示：今日发生真实活动 / 今日新启动（含零 Token） / 工作中 / 等待确认 / 有未读回复。
        更早的长期空闲已读在线会话默认折叠为 [展开其他在线 N]。
        历史已关闭且非今日、无未读会话默认不挤占首页主列表（可在全部会话/搜索/项目详情查看）。
        """
        primary: list[Session] = []
        folded_online: list[Session] = []

        for s in sessions:
            is_active_priority = (
                s.status in (RuntimeStatus.WORKING, RuntimeStatus.WAITING)
                or s.is_unread
                or s.has_today_activity
                or s.started_today
                or s.is_unlinked
            )
            if is_active_priority:
                primary.append(s)
            elif s.is_online:
                folded_online.append(s)

        if include_folded:
            return primary + folded_online, folded_online
        return primary, folded_online

    def get_session(self, provider: str, session_id: str) -> Optional[Session]:
        if not self._last_sessions:
            self.refresh()
        for s in self._last_sessions:
            if s.provider == provider and s.session_id == session_id:
                return s
        return None

    def get_messages(
        self,
        provider: str,
        session_id: str,
        *,
        limit: int = 200,
        before_ordinal: Optional[int] = None,
    ) -> tuple[list[Message], dict[str, Any]]:
        sess = self.get_session(provider, session_id)
        source_path = sess.source_path if sess else None
        if provider == Provider.CLAUDE.value:
            msgs, meta = self.claude.load_messages(
                session_id, source_path, limit=limit, before_ordinal=before_ordinal
            )
        elif provider == Provider.CODEX.value:
            msgs, meta = self.codex.load_messages(
                session_id, source_path, limit=limit, before_ordinal=before_ordinal
            )
        elif provider == Provider.AGY.value:
            msgs, meta = self.agy.load_messages(
                session_id, source_path, limit=limit, before_ordinal=before_ordinal
            )
        else:
            return [], {"has_more": False}

        # 实时刷新状态信息（独立于首页慢刷新）
        live_status = sess.status.value if sess else RuntimeStatus.CLOSED.value
        live_reason = sess.status_reason if sess else ""
        if provider == Provider.CLAUDE.value and sess and sess.runtime:
            regs = self.claude._load_session_registrations()
            reg = regs.get(sess.runtime.pid)
            if reg:
                from ..providers.claude import _map_claude_status
                st, rs = _map_claude_status(reg.get("status"))
                live_status, live_reason = st.value, rs
        elif provider == Provider.AGY.value and sess and sess.is_online:
            st_s, rs_s = self.agy.get_live_status(session_id)
            if st_s:
                live_status, live_reason = st_s, rs_s

        rs_obj = self.read_state_mgr.get(provider, session_id)
        meta["status"] = live_status
        meta["status_reason"] = live_reason
        meta["read_state"] = rs_obj.to_dict() if rs_obj else None
        return msgs, meta

    def get_analytics(
        self,
        *,
        project_key: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> dict[str, Any]:
        if not self._last_sessions:
            self.refresh()
        data = build_overview_and_trends(
            self.db,
            self._last_sessions,
            project_key=project_key,
            provider=provider,
        )
        # 移除内部辅助映射，仅返回可序列化结构
        return {
            "overview": data["overview"],
            "hourly": data["hourly"],
            "daily_7d": data["daily_7d"],
            "by_model": data["by_model"],
            "accounting_notes": data["accounting_notes"],
        }

    def doctor(self) -> dict[str, Any]:
        """运行自检：核对 OS 实际运行进程与看板发现结果、tmux socket 状态、双 Provider 存储健康度。"""
        procs = self._proc_scanner()
        sessions = self.refresh(full_history=True)
        panes = self.tmux.list_panes()
        clients = self.tmux.list_clients()
        desk_exists, desk_err = self.tmux.has_session(self.config.desk_session_name)

        claude_instances = self.claude.discover_runtime_instances(procs)
        codex_instances = self.codex.discover_runtime_instances(procs)
        agy_instances = self.agy.discover_runtime_instances(procs)
        claude_raw_procs = [p for p in procs if "claude" in p.cmdline.lower() and "ccdash" not in p.cmdline.lower()]
        codex_raw_procs = [p for p in procs if "codex" in p.cmdline.lower() and "ccdash" not in p.cmdline.lower()]
        agy_raw_procs = [p for p in procs if _is_agy_interactive_process(p)]
        codex_daemon_procs = [
            p for p in codex_raw_procs
            if "app-server" in p.cmdline.lower() or "code-mode-host" in p.cmdline.lower() or "pid-update-loop" in p.cmdline.lower()
        ]

        online_sessions = [s for s in sessions if s.is_online]
        unlinked = [s for s in online_sessions if s.is_unlinked]
        jumpable = [s for s in online_sessions if s.can_jump]
        readonly_online = [s for s in online_sessions if not s.can_jump]
        claude_all = [s for s in sessions if s.provider == Provider.CLAUDE.value]
        codex_all = [s for s in sessions if s.provider == Provider.CODEX.value]
        agy_all = [s for s in sessions if s.provider == Provider.AGY.value]

        issues: list[dict[str, str]] = []
        for s in unlinked:
            issues.append(
                {
                    "severity": "warning",
                    "scope": f"{s.provider}:{s.runtime.pid if s.runtime else '?'}",
                    "message": f"待关联进程：{s.status_reason}",
                }
            )
        for s in readonly_online:
            if not s.is_unlinked:
                issues.append(
                    {
                        "severity": "info",
                        "scope": s.stable_key,
                        "message": f"在线但只读：{s.jump_reason}",
                    }
                )
        if desk_err:
            issues.append({"severity": "error", "scope": "tmux", "message": desk_err})

        return {
            "checked_at": datetime.now().isoformat(timespec="seconds"),
            "config": {
                "data_dir": str(self.config.data_dir),
                "db_path": str(self.config.db_path),
                "claude_dir": str(self.config.claude_dir),
                "codex_dir": str(self.config.codex_dir),
                "agy_dir": str(self.config.agy_dir),
                "tmux_socket": self.config.tmux_socket,
                "desk_session": self.config.desk_session_name,
            },
            "storage": {
                "claude_dir_exists": self.config.claude_dir.is_dir(),
                "claude_sessions_dir_exists": (self.config.claude_dir / "sessions").is_dir(),
                "codex_dir_exists": self.config.codex_dir.is_dir(),
                "codex_state_sqlite_exists": (self.config.codex_dir / "state_5.sqlite").is_file(),
                "codex_history_sqlite_exists": (self.config.codex_dir / "thread_history_1.sqlite").is_file(),
                "agy_dir_exists": self.config.agy_dir.is_dir(),
                "agy_summaries_db_exists": (self.config.agy_dir / "conversation_summaries.db").is_file(),
            },
            "tmux": {
                "socket": self.config.tmux_socket,
                "server_running": self.tmux.server_running(),
                "desk_exists": desk_exists,
                "desk_error": desk_err,
                "pane_count": len(panes),
                "client_count": len(clients),
                "clients": [c.__dict__ for c in clients.values()],
            },
            "discovery": {
                "os_claude_procs": len(claude_raw_procs),
                "os_claude_logical_instances": len(claude_instances),
                "os_codex_interactive_procs": len(codex_raw_procs) - len(codex_daemon_procs),
                "os_codex_logical_instances": len(codex_instances),
                "os_codex_daemon_procs_ignored": len(codex_daemon_procs),
                "os_agy_procs": len(agy_raw_procs),
                "os_agy_logical_instances": len(agy_instances),
                "total_discovered_sessions": len(sessions),
                "claude_sessions": len(claude_all),
                "claude_online": sum(1 for s in claude_all if s.is_online),
                "claude_readable": sum(1 for s in claude_all if s.can_read),
                "claude_jumpable": sum(1 for s in claude_all if s.can_jump),
                "codex_sessions": len(codex_all),
                "codex_online": sum(1 for s in codex_all if s.is_online),
                "codex_readable": sum(1 for s in codex_all if s.can_read),
                "codex_jumpable": sum(1 for s in codex_all if s.can_jump),
                "agy_sessions": len(agy_all),
                "agy_online": sum(1 for s in agy_all if s.is_online),
                "agy_readable": sum(1 for s in agy_all if s.can_read),
                "agy_jumpable": sum(1 for s in agy_all if s.can_jump),
                "online_sessions": len(online_sessions),
                "jumpable_sessions": len(jumpable),
                "readonly_online_sessions": len(readonly_online),
                "unlinked_processes": len(unlinked),
            },
            "online_details": [
                {
                    "stable_key": s.stable_key,
                    "provider": s.provider,
                    "pid": s.runtime.pid if s.runtime else None,
                    "tty": s.runtime.tty if s.runtime else None,
                    "status": s.status.value,
                    "is_unlinked": s.is_unlinked,
                    "can_read": s.can_read,
                    "can_jump": s.can_jump,
                    "jump_reason": s.jump_reason,
                    "association_reason": s.runtime.association_reason if s.runtime else "",
                }
                for s in online_sessions
            ],
            "issues": issues,
        }
