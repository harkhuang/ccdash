"""CCDash 核心统一服务：全量发现、增量同步、终端绑定核验、已读同步与统计趋势。"""

from __future__ import annotations

import os
import signal
import time
from datetime import datetime
from pathlib import Path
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
from ..providers.base import ParsedSessionData, normalize_project_key
from ..providers.claude import ClaudeProvider
from ..tmux_ctrl.server import TmuxController, TmuxPaneInfo
from .analytics import aggregate_projects, build_overview_and_trends, local_day_start_ms
from .proc_scan import ProcInfo, scan_user_processes, verify_process_identity
from .read_state import ReadStateManager, compute_unread
from .sender import SessionSender


class CCDashService:
    """被 Web API 和 CLI 共同使用的统一数据核心。"""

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
        self.claude = ClaudeProvider(self.config.claude_dir)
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
    ) -> TerminalBinding:
        """实时核验运行实例是否绑定到专用 tmux socket 的有效 pane。"""
        if not inst.tty:
            return TerminalBinding(
                can_jump=False,
                reason="后台无 TTY 进程，无法交互进入（仅支持只读阅读）",
                source_kind="non_tmux",
            )

        pane = panes_by_tty.get(inst.tty)

        if pane is None:
            return TerminalBinding(
                can_jump=False,
                reason=f"运行在普通 SSH / VS Code 终端 ({inst.tty})，不在 ccdash 共享 tmux 中（请在新终端直接运行 {inst.provider} 即自动共享）",
                source_kind="non_tmux",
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
                source_kind="managed_tmux",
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
            source_kind="managed_tmux",
        )

    def refresh(self, *, full_history: bool = True, now_ts: Optional[float] = None) -> list[Session]:
        """全量融合：进程扫描 + 双 Provider 增量日志 + tmux 实时核验 + 已读状态 + Token 统计。"""
        now_s = now_ts if now_ts is not None else time.time()
        today_start_ms = local_day_start_ms(now_s)

        # 1. 扫描进程与 tmux pane
        procs = self._proc_scanner()

        panes = self.tmux.list_panes()
        panes_by_tty = {p.pane_tty: p for p in panes if p.pane_tty}

        # 2. 发现 Claude Code 运行实例
        runtime_instances: list[RuntimeInstance] = self.claude.discover_runtime_instances(procs)

        runtime_by_key: dict[tuple[str, str], RuntimeInstance] = {}
        unlinked_instances: list[RuntimeInstance] = []

        for inst in runtime_instances:
            inst.terminal = self._bind_terminal(inst, panes_by_tty)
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

        # 3. 增量同步 Claude Code 磁盘日志与历史索引
        parsed_claude = self.claude.sync_sessions(self.db, full_history=full_history)
        parsed_all: dict[tuple[str, str], ParsedSessionData] = {
            (Provider.CLAUDE.value, sid): p for sid, p in parsed_claude.items()
        }

        # 4. 加载全部持久化已读水位、文件夹与对话自定义命名
        read_states = self.read_state_mgr.get_all()
        valid_folder_ids = {f["folder_id"] for f in self.db.list_folders()}
        session_prefs = self.db.get_all_session_preferences()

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

            raw_title = parsed.title if parsed and parsed.title else ""
            pref = session_prefs.get(key) or {}
            custom_title = str(pref.get("custom_title") or "").strip()
            raw_folder = pref.get("folder_id")
            folder_id = raw_folder if (raw_folder and raw_folder in valid_folder_ids) else None
            trashed_at_ms = int(pref.get("trashed_at_ms") or 0)
            is_trashed = trashed_at_ms > 0

            if custom_title:
                display_name = custom_title
            elif raw_title and not raw_title.startswith(f"{prov} 会话"):
                display_name = raw_title
            else:
                display_name = f"{proj_name} 对话"

            sess = Session(
                provider=prov,
                session_id=sid,
                project_key=proj_key,
                project_name=proj_name,
                cwd=cwd,
                git_branch=parsed.git_branch if parsed else None,
                title=(raw_title if raw_title else f"{proj_name} 对话"),
                custom_title=custom_title,
                display_name=display_name,
                folder_id=folder_id,
                trashed_at_ms=trashed_at_ms,
                is_trashed=is_trashed,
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
                    display_name=f"{proj_name} (启动中)",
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
        if provider != Provider.CLAUDE.value:
            return [], {"has_more": False}
        msgs, meta = self.claude.load_messages(
            session_id, source_path, limit=limit, before_ordinal=before_ordinal
        )

        # 实时刷新状态信息（独立于首页慢刷新）
        live_status = sess.status.value if sess else RuntimeStatus.CLOSED.value
        live_reason = sess.status_reason if sess else ""
        if sess and sess.runtime:
            regs = self.claude._load_session_registrations()
            reg = regs.get(sess.runtime.pid)
            if reg:
                from ..providers.claude import _map_claude_status
                st, rs = _map_claude_status(reg.get("status"))
                live_status, live_reason = st.value, rs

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
        folder_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if not self._last_sessions:
            self.refresh()
        allowed_sids: Optional[frozenset[str]] = None
        if folder_id == "__unfiled__":
            allowed_sids = frozenset(s.session_id for s in self._last_sessions if not s.folder_id)
        elif folder_id:
            allowed_sids = frozenset(s.session_id for s in self._last_sessions if s.folder_id == folder_id)
        data = build_overview_and_trends(
            self.db,
            self._last_sessions,
            project_key=project_key,
            provider=provider,
            allowed_session_ids=allowed_sids,
        )
        # 移除内部辅助映射，仅返回可序列化结构
        return {
            "overview": data["overview"],
            "hourly": data["hourly"],
            "daily_7d": data["daily_7d"],
            "by_model": data["by_model"],
            "accounting_notes": data["accounting_notes"],
        }

    def trash_session(self, provider: str, session_id: str) -> dict[str, Any]:
        """软删除：移入回收站；若该会话正在专用 tmux 中运行，一并结束该终端会话释放资源。"""
        s = self.get_session(provider, session_id)
        if s is None:
            self.refresh(full_history=True)
            s = self.get_session(provider, session_id)

        if s and s.is_online and s.can_jump and s.terminal.tmux_session:
            self.tmux.run(["kill-session", "-t", f"={s.terminal.tmux_session}"])

        now_ms = int(time.time() * 1000)
        pref = self.db.upsert_session_preference(provider, session_id, trashed_at_ms=now_ms)
        if s and (s.latest_completed_msg_id or s.latest_completed_msg_ts_ms > 0):
            self.read_state_mgr.mark_read_up_to(
                provider,
                session_id,
                message_id=s.latest_completed_msg_id,
                timestamp_ms=s.latest_completed_msg_ts_ms,
                ordinal=s.latest_completed_msg_ordinal,
                source="web:trash",
            )
        return pref

    def restore_session(self, provider: str, session_id: str) -> dict[str, Any]:
        """从回收站恢复对话（原自定义名称与原文件夹分组自动保留）。"""
        return self.db.upsert_session_preference(provider, session_id, trashed_at_ms=0)

    def delete_session_permanently(self, provider: str, session_id: str) -> dict[str, Any]:
        """彻底删除：结束在线进程（如有）+ 删除磁盘原 JSONL 日志 + 清理 SQLite 会话缓存。"""
        s = self.get_session(provider, session_id)
        if s is None:
            self.refresh(full_history=True)
            s = self.get_session(provider, session_id)

        killed_process = False
        if s and s.is_online:
            if s.can_jump and s.terminal.tmux_session:
                self.tmux.run(["kill-session", "-t", f"={s.terminal.tmux_session}"])
                killed_process = True
            if s.runtime and s.runtime.pid > 0:
                live = self.verify_live_process(s.runtime.pid, s.runtime.proc_start)
                if live is not None:
                    try:
                        os.kill(live.pid, signal.SIGTERM)
                        killed_process = True
                    except OSError:
                        pass
                reg_file = self.claude.sessions_dir / f"{s.runtime.pid}.json"
                try:
                    if reg_file.is_file():
                        reg_file.unlink()
                except OSError:
                    pass

        deleted_files: list[str] = []
        candidates: list[Path] = []
        if s and s.source_path:
            candidates.append(Path(s.source_path))
        found = self.claude._find_session_jsonl(session_id)
        if found and found not in candidates:
            candidates.append(found)

        for p in candidates:
            try:
                if p.is_file():
                    p.unlink()
                    deleted_files.append(str(p))
            except OSError:
                pass
            self.claude._mem_cache.pop(str(p), None)

        self.db.purge_session_records(
            provider,
            session_id,
            source_path=s.source_path if s else None,
        )
        return {
            "ok": True,
            "provider": provider,
            "session_id": session_id,
            "killed_process": killed_process,
            "deleted_files": deleted_files,
        }

    def empty_trash(self) -> dict[str, Any]:
        """清空回收站：批量彻底删除当前回收站内所有对话。"""
        self.refresh(full_history=True)
        trashed = [s for s in self._last_sessions if s.is_trashed]
        deleted_ids: list[str] = []
        for s in trashed:
            self.delete_session_permanently(s.provider, s.session_id)
            deleted_ids.append(s.session_id)
        return {"ok": True, "deleted_count": len(deleted_ids), "deleted_session_ids": deleted_ids}
