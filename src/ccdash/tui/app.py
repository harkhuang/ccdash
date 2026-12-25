"""CCDash 终端工作台主事件循环（全鼠标+键盘支持、500ms 实时消息追尾、多终端共享与精准跳转）。"""

from __future__ import annotations

import os
import select
import shutil
import signal
import sys
import time
from typing import Any, Optional

from ..core.service import CCDashService
from ..core.takeover import takeover_external
from ..models import Message, Project, RuntimeStatus, Session
from ..tmux_ctrl.jump import execute_jump
from .input_parser import ClickArbitrator, InputEvent, StreamInputParser
from .renderer import HitMap, HitRegion, RenderState, TUIRenderer


class CCDashTUI:
    """共享终端工作台核心控制器，可运行在真实 PTY/tmux 或无头测试模式。"""

    def __init__(self, service: CCDashService):
        self.service = service
        self.renderer = TUIRenderer()
        self.parser = StreamInputParser()
        self.clicks = ClickArbitrator(double_click_window_s=0.30)
        self.state = RenderState()
        self.hitmap = HitMap()
        self._running = False
        self._sessions: list[Session] = []
        self._home_sessions: list[Session] = []
        self._folded_online: list[Session] = []
        self._projects: list[Project] = []
        self._analytics: dict[str, Any] = {}
        self._messages: list[Message] = []
        self._message_meta: dict[str, Any] = {}
        self._doctor_report: dict[str, Any] = {}
        self._last_msg_count: int = 0
        self._last_refresh_ts: float = 0.0
        self._last_msg_poll_ts: float = 0.0
        self._needs_redraw: bool = True

    def refresh_data(self, *, full_history: bool = True) -> None:
        self._sessions = self.service.refresh(full_history=full_history)
        self._projects = list(self.service._last_projects)
        self._analytics = self.service.get_analytics(
            project_key=self.state.active_project_key if self.state.page == "project_detail" else None,
            provider=self.state.provider_filter,
        )
        self._apply_filters_and_sorting()
        self._sync_selection_by_stable_key()
        self._last_refresh_ts = time.monotonic()
        self._needs_redraw = True

    def _apply_filters_and_sorting(self) -> None:
        q = self.state.search_query.strip().lower()
        prov = self.state.provider_filter

        def _match(s: Session) -> bool:
            if prov and s.provider != prov:
                return False
            if q:
                hay = f"{s.project_name} {s.cwd} {s.session_id} {s.title} {s.latest_summary} {s.git_branch or ''} {s.provider}".lower()
                if q not in hay:
                    return False
            return True

        filtered = [s for s in self._sessions if _match(s)]
        if q or self.state.show_all_history:
            primary = filtered
            folded: list[Session] = []
        else:
            primary, folded = self.service.partition_home_sessions(
                filtered, include_folded=self.state.fold_expanded
            )

        if self.state.sort_mode == "tokens":
            primary.sort(key=lambda s: (-(s.today_usage.total_tokens or 0), -(s.usage.total_tokens or 0), s.stable_key))
        elif self.state.sort_mode == "recent":
            primary.sort(key=lambda s: (-s.last_activity_ms, s.stable_key))

        self._home_sessions = primary
        self._folded_online = folded

    def _sync_selection_by_stable_key(self) -> None:
        """刷新、排序、过滤、展开后按稳定键维持选择，绝不悄悄跳错相邻行。"""
        if self._projects:
            pkeys = [p.project_key for p in self._projects]
            if self.state.selected_project_key not in pkeys:
                self.state.selected_project_key = pkeys[0]
        else:
            self.state.selected_project_key = None

        cur_list = self._current_session_list()
        if cur_list:
            skeys = [s.stable_key for s in cur_list]
            if self.state.selected_session_key not in skeys:
                self.state.selected_session_key = skeys[0]
        else:
            self.state.selected_session_key = None

    def _current_session_list(self) -> list[Session]:
        if self.state.page == "project_detail" and self.state.active_project_key:
            return [s for s in self._sessions if s.project_key == self.state.active_project_key]
        return self._home_sessions

    def _poll_messages(self) -> None:
        if self.state.page != "messages" or not self.state.active_session_key:
            return
        prov, sid = self.state.active_session_key.split(":", 1)
        msgs, meta = self.service.get_messages(prov, sid, limit=250)
        prev_len = len(self._messages)
        if len(msgs) > prev_len and self.state.message_scroll_from_bottom > 0:
            self.state.message_has_new_below = True
        self._messages = msgs
        self._message_meta = meta
        self._last_msg_poll_ts = time.monotonic()
        self._needs_redraw = True

    def _confirm_viewed_on_leave_messages(self) -> None:
        """离开消息页时，仅确认视野中实际展示到末尾的最后一条已完成回复。"""
        if self.state.page != "messages" or not self.state.active_session_key:
            return
        seen = self.state.last_visible_completed_msg
        if not seen:
            return
        msg_id, ts_ms, ordinal = seen
        prov, sid = self.state.active_session_key.split(":", 1)
        self.service.read_state_mgr.mark_read_up_to(
            prov,
            sid,
            message_id=msg_id,
            timestamp_ms=ts_ms,
            ordinal=ordinal,
            source="tui:view",
        )

    def _set_banner(self, msg: str, *, is_error: bool = False) -> None:
        self.state.status_banner = msg
        self.state.status_banner_is_error = is_error
        self._needs_redraw = True

    def _open_messages(self, provider: str, session_id: str) -> None:
        if self.state.page == "messages":
            self._confirm_viewed_on_leave_messages()
        self.state.active_session_key = f"{provider}:{session_id}"
        self.state.selected_session_key = self.state.active_session_key
        self.state.page = "messages"
        self.state.message_scroll_from_bottom = 0
        self.state.message_has_new_below = False
        self.state.last_visible_completed_msg = None
        self._messages = []
        self._poll_messages()

    def _open_session_detail(self, provider: str, session_id: str) -> None:
        if self.state.page == "messages":
            self._confirm_viewed_on_leave_messages()
        self.state.active_session_key = f"{provider}:{session_id}"
        self.state.selected_session_key = self.state.active_session_key
        self.state.page = "session_detail"
        self._needs_redraw = True

    def _open_project_detail(self, project_key: str) -> None:
        if self.state.page == "messages":
            self._confirm_viewed_on_leave_messages()
        self.state.active_project_key = project_key
        self.state.selected_project_key = project_key
        self.state.page = "project_detail"
        self.state.session_scroll = 0
        self._sync_selection_by_stable_key()
        self._needs_redraw = True

    def _trigger_jump_session(
        self,
        provider: str,
        session_id: str,
        source_client: str,
        *,
        action: str,
    ) -> None:
        res = execute_jump(
            self.service,
            provider=provider,
            session_id=session_id,
            source_client=source_client,
            action=action,
            page=self.state.page,
        )
        if res.ok:
            self._set_banner(f"已将 {source_client} 切入 {provider}:{session_id[:8]} ({res.actual_pane})")
            self.refresh_data(full_history=False)
        else:
            self._set_banner(f"无法进入: {res.reason}", is_error=True)

    def _trigger_jump_project(self, project_key: str, source_client: str, *, action: str) -> None:
        """项目双击或项目行按 J：按该项目未经过显示过滤和折叠的完整候选集判断！"""
        candidates = [s for s in self._sessions if s.project_key == project_key]
        if len(candidates) == 0:
            self._set_banner("该项目下暂无会话", is_error=True)
            return
        if len(candidates) > 1:
            # 即使只有一条可跳也不能代选，先进入项目列表由用户明确选择
            self._open_project_detail(project_key)
            self._set_banner(f"该项目共有 {len(candidates)} 个会话，请明确选择具体会话")
            return
        only = candidates[0]
        if not only.can_jump:
            self._set_banner(f"该项目唯一会话不可进入：{only.jump_reason}", is_error=True)
            return
        self._trigger_jump_session(only.provider, only.session_id, source_client, action=action)

    def _open_takeover_confirm(self, provider: str, session_id: str) -> None:
        s = next((x for x in self._sessions if x.provider == provider and x.session_id == session_id), None)
        if not s:
            self._set_banner("未找到目标会话", is_error=True)
            return
        if not s.can_takeover:
            self._set_banner(f"该会话不可接管：{s.takeover_reason or s.jump_reason}", is_error=True)
            return
        if self.state.page in ("home", "project_detail", "session_detail", "messages"):
            self.state.takeover_return_page = self.state.page
        else:
            self.state.takeover_return_page = "home"
        self.state.pending_takeover_key = s.stable_key
        self.state.takeover_confirm_stage = 1
        self.state.page = "takeover_confirm"
        self._needs_redraw = True

    def _cancel_takeover_confirm(self) -> None:
        ret = self.state.takeover_return_page or "home"
        self.state.page = ret
        self.state.pending_takeover_key = None
        self.state.takeover_confirm_stage = 1
        self._needs_redraw = True

    def _confirm_takeover(self) -> None:
        key = self.state.pending_takeover_key
        if not key:
            self._cancel_takeover_confirm()
            return
        prov, sid = key.split(":", 1)
        s = next((x for x in self._sessions if x.stable_key == key), None)
        if not s:
            self._set_banner("目标会话已消失，取消接管", is_error=True)
            self._cancel_takeover_confirm()
            return
        stage = max(1, self.state.takeover_confirm_stage)
        if s.takeover_requires_strong_confirm and stage < 2:
            self.state.takeover_confirm_stage = 2
            self._needs_redraw = True
            return
        force = stage >= 2
        res = takeover_external(self.service, prov, sid, force=force)
        self.state.pending_takeover_key = None
        self.state.takeover_confirm_stage = 1
        self.state.page = self.state.takeover_return_page or "home"
        if res.ok:
            self._set_banner(f"接管成功: 原 PID={res.killed_pid} 已终止，托管 resume -> {res.tmux_session}/{res.tmux_pane}")
        else:
            self._set_banner(f"接管失败: {res.reason}", is_error=True)
        self.refresh_data(full_history=False)

    def handle_event(self, ev: InputEvent, *, now: Optional[float] = None) -> bool:
        """处理单条输入事件，返回 False 表示请求退出 TUI。"""
        if ev.kind == "invalid":
            self._set_banner(f"已拒绝异常输入序列: {ev.raw_error}", is_error=True)
            return True

        # 搜索输入模式：所有普通按键（包括 J/N/j/n/中文）均作为搜索文本，不触发跳转！
        if self.state.search_mode and ev.kind == "key":
            if ev.key in ("ESC", "ENTER"):
                self.state.search_mode = False
                if ev.key == "ESC":
                    self.state.search_query = ""
                self._apply_filters_and_sorting()
                self._sync_selection_by_stable_key()
                self._needs_redraw = True
                return True
            if ev.key == "BACKSPACE":
                self.state.search_query = self.state.search_query[:-1]
            elif len(ev.key) == 1:
                self.state.search_query += ev.key
            self._apply_filters_and_sorting()
            self._sync_selection_by_stable_key()
            self._needs_redraw = True
            return True

        if ev.kind == "key":
            return self._handle_key(ev)
        if ev.kind in ("mouse_down", "mouse_up", "wheel_up", "wheel_down"):
            self._handle_mouse(ev, now=now)
        return True

    def _handle_key(self, ev: InputEvent) -> bool:
        k = ev.key
        if k in ("Q", "CTRL_C"):
            if self.state.page == "messages":
                self._confirm_viewed_on_leave_messages()
            return False

        if k == "ESC":
            if self.state.page == "takeover_confirm":
                self._cancel_takeover_confirm()
                return True
            if self.state.page == "messages":
                self._confirm_viewed_on_leave_messages()
                self.state.page = "home"
                self.refresh_data(full_history=False)
            elif self.state.page != "home":
                self.state.page = "home"
                self._sync_selection_by_stable_key()
                self._needs_redraw = True
            elif self.state.search_query:
                self.state.search_query = ""
                self._apply_filters_and_sorting()
                self._sync_selection_by_stable_key()
                self._needs_redraw = True
            return True

        if k == "/":
            self.state.search_mode = True
            self._needs_redraw = True
            return True

        if k == "TAB" and self.state.page == "home":
            self.state.focus_section = "projects" if self.state.focus_section == "sessions" else "sessions"
            self._needs_redraw = True
            return True

        if k == "TAB" and self.state.page == "messages":
            # 消息页 Tab 跳转下一未读会话
            unreads = [s for s in self._sessions if s.is_unread and s.stable_key != self.state.active_session_key]
            if unreads:
                self._open_messages(unreads[0].provider, unreads[0].session_id)
            else:
                self._set_banner("没有其他未读会话")
            return True

        if k == "s":
            order = ["default", "tokens", "recent"]
            self.state.sort_mode = order[(order.index(self.state.sort_mode) + 1) % len(order)]
            self._apply_filters_and_sorting()
            self._sync_selection_by_stable_key()
            self._set_banner(f"排序方式已切换为: {self.state.sort_mode}")
            return True

        if k == "f":
            order = [None, "claude", "codex", "shell"]
            cur = self.state.provider_filter if self.state.provider_filter in order else None
            self.state.provider_filter = order[(order.index(cur) + 1) % len(order)]
            self.refresh_data(full_history=False)
            self._set_banner(f"类型筛选: {self.state.provider_filter or '全部'}")
            return True

        if k == "t":
            self.state.trend_mode = "daily" if self.state.trend_mode == "hourly" else "hourly"
            self._needs_redraw = True
            return True

        if k == "D":
            if self.state.page == "messages":
                self._confirm_viewed_on_leave_messages()
            self._doctor_report = self.service.doctor()
            self.state.page = "doctor"
            self._needs_redraw = True
            return True

        # 列表上下选择（注意小写 j/n 不作为跳转键！）
        if k in ("UP", "DOWN"):
            delta = -1 if k == "UP" else 1
            if self.state.page == "messages":
                self._scroll_messages(-delta * 3)
            elif self.state.page == "home" and self.state.focus_section == "projects":
                self._move_project_selection(delta)
            else:
                self._move_session_selection(delta)
            return True

        if k in ("PGUP", "PGDN", "HOME", "END") and self.state.page == "messages":
            if k == "PGUP":
                self._scroll_messages(12)
            elif k == "PGDN":
                self._scroll_messages(-12)
            elif k == "HOME":
                self._scroll_messages(10_000)
            elif k == "END":
                self.state.message_scroll_from_bottom = 0
                self.state.message_has_new_below = False
                self._needs_redraw = True
            return True

        if k == "ENTER":
            if self.state.page == "takeover_confirm":
                self._confirm_takeover()
                return True
            if self.state.page == "home" and self.state.focus_section == "projects":
                if self.state.selected_project_key:
                    self._open_project_detail(self.state.selected_project_key)
            elif self.state.page in ("home", "project_detail"):
                if self.state.selected_session_key:
                    prov, sid = self.state.selected_session_key.split(":", 1)
                    self._open_session_detail(prov, sid)
            return True

        if k == "R":
            target_key = (
                self.state.active_session_key
                if self.state.page == "session_detail"
                else self.state.selected_session_key
            )
            if target_key:
                prov, sid = target_key.split(":", 1)
                self._open_messages(prov, sid)
            return True

        if k == "M":
            target_key = (
                self.state.active_session_key
                if self.state.page in ("messages", "session_detail")
                else self.state.selected_session_key
            )
            if target_key:
                s = next((x for x in self._sessions if x.stable_key == target_key), None)
                if s and s.latest_completed_msg_id:
                    self.service.read_state_mgr.mark_read_up_to(
                        s.provider,
                        s.session_id,
                        message_id=s.latest_completed_msg_id,
                        timestamp_ms=s.latest_completed_msg_ts_ms,
                        ordinal=s.latest_completed_msg_ordinal,
                        source="tui:manual_M",
                    )
                    self.refresh_data(full_history=False)
                    self._set_banner(f"已手动标记已读: {s.provider}:{s.session_id[:8]}")
            return True

        # 大写 T：对外部只读会话发起「接管」（杀旧 + 托管 resume）确认流程
        if k == "T":
            if self.state.page in ("messages", "session_detail") and self.state.active_session_key:
                prov, sid = self.state.active_session_key.split(":", 1)
                self._open_takeover_confirm(prov, sid)
            elif self.state.page in ("home", "project_detail") and self.state.selected_session_key:
                prov, sid = self.state.selected_session_key.split(":", 1)
                self._open_takeover_confirm(prov, sid)
            return True

        # 大写 J：精准进入当前明确选中的目标（跨所有页面共用同一跳转通路）
        if k == "J":
            if self.state.page in ("messages", "session_detail") and self.state.active_session_key:
                prov, sid = self.state.active_session_key.split(":", 1)
                self._trigger_jump_session(prov, sid, ev.source_client, action="key_J")
            elif self.state.page == "home" and self.state.focus_section == "projects":
                if self.state.selected_project_key:
                    self._trigger_jump_project(self.state.selected_project_key, ev.source_client, action="key_J_project")
            elif self.state.selected_session_key:
                prov, sid = self.state.selected_session_key.split(":", 1)
                self._trigger_jump_session(prov, sid, ev.source_client, action="key_J")
            return True

        # 大写 N：定位下一条“等待确认”会话（严禁把未读当等待）
        if k == "N":
            waiting = [s for s in self._sessions if s.status == RuntimeStatus.WAITING]
            if not waiting:
                self._set_banner("当前没有处于【等待确认】状态的会话")
                return True
            keys = [s.stable_key for s in waiting]
            if self.state.selected_session_key in keys:
                nxt = waiting[(keys.index(self.state.selected_session_key) + 1) % len(waiting)]
            else:
                nxt = waiting[0]
            self.state.page = "home"
            self.state.focus_section = "sessions"
            self.state.selected_session_key = nxt.stable_key
            self._set_banner(f"已定位等待会话: {nxt.provider} {nxt.project_name} ({nxt.needs_attention_reason})")
            return True

        return True

    def _handle_mouse(self, ev: InputEvent, *, now: Optional[float] = None) -> None:
        if ev.kind in ("wheel_up", "wheel_down"):
            delta = 1 if ev.kind == "wheel_up" else -1
            if self.state.page == "messages":
                self._scroll_messages(delta * 3)
            elif self.state.page == "home" and self.state.focus_section == "projects":
                self._move_project_selection(-delta)
            else:
                self._move_session_selection(-delta)
            return

        hit: Optional[HitRegion] = self.hitmap.hit_test(ev.x, ev.y)
        if hit is None:
            return

        # 即时按钮与状态标签：单击立即触发，绝不参与正文双击！
        instant_kinds = {
            "enter_btn",
            "readonly_btn",
            "status_badge",
            "unread_badge",
            "fold_toggle",
            "trend_toggle",
            "back_btn",
            "open_messages_btn",
            "mark_read_btn",
            "doctor_btn",
            "filter_btn",
            "sort_btn",
            "takeover_btn",
            "takeover_confirm_btn",
            "takeover_cancel_btn",
        }
        if hit.kind in instant_kinds:
            if ev.kind != "mouse_down":
                return
            self.clicks.cancel_client(ev.source_client)
            self._dispatch_instant_hit(hit, ev.source_client)
            return

        # 只有 body 和 project_row 需要区分单击与双击
        if hit.kind in ("body", "project_row"):
            if ev.kind == "mouse_down":
                self.clicks.record_down(ev.source_client, hit.page, hit.kind, hit.target_key)
                if hit.kind == "project_row":
                    self.state.focus_section = "projects"
                    self.state.selected_project_key = hit.project_key
                else:
                    self.state.focus_section = "sessions"
                    self.state.selected_session_key = hit.target_key
                self._needs_redraw = True
            elif ev.kind == "mouse_up":
                resolved = self.clicks.handle_up(
                    source_client=ev.source_client,
                    page=hit.page,
                    region_kind=hit.kind,
                    target_key=hit.target_key,
                    provider=hit.provider,
                    session_id=hit.session_id,
                    project_key=hit.project_key,
                    now=now,
                )
                if resolved and resolved.action_type == "double_click":
                    self._dispatch_resolved_click(resolved)

    def _dispatch_instant_hit(self, hit: HitRegion, source_client: str) -> None:
        if hit.kind == "enter_btn":
            self._trigger_jump_session(hit.provider, hit.session_id, source_client, action="click_enter")
        elif hit.kind == "readonly_btn":
            self._open_messages(hit.provider, hit.session_id)
        elif hit.kind == "status_badge":
            # 单击运行状态 -> 进入会话详情和诊断，绝不标已读！
            self._open_session_detail(hit.provider, hit.session_id)
        elif hit.kind == "unread_badge":
            self._open_messages(hit.provider, hit.session_id)
        elif hit.kind == "fold_toggle":
            self.state.fold_expanded = not self.state.fold_expanded
            self._apply_filters_and_sorting()
            self._sync_selection_by_stable_key()
            self._needs_redraw = True
        elif hit.kind == "trend_toggle":
            self.state.trend_mode = "daily" if self.state.trend_mode == "hourly" else "hourly"
            self._needs_redraw = True
        elif hit.kind == "back_btn":
            self._handle_key(InputEvent(kind="key", key="ESC", source_client=source_client))
        elif hit.kind == "open_messages_btn":
            self._open_messages(hit.provider, hit.session_id)
        elif hit.kind == "mark_read_btn":
            self._handle_key(InputEvent(kind="key", key="M", source_client=source_client))
        elif hit.kind == "doctor_btn":
            self._handle_key(InputEvent(kind="key", key="D", source_client=source_client))
        elif hit.kind == "filter_btn":
            self._handle_key(InputEvent(kind="key", key="f", source_client=source_client))
        elif hit.kind == "sort_btn":
            self._handle_key(InputEvent(kind="key", key="s", source_client=source_client))
        elif hit.kind == "takeover_btn":
            self._open_takeover_confirm(hit.provider, hit.session_id)
        elif hit.kind == "takeover_confirm_btn":
            self._confirm_takeover()
        elif hit.kind == "takeover_cancel_btn":
            self._cancel_takeover_confirm()

    def _dispatch_resolved_click(self, act) -> None:
        if act.region_kind == "body":
            if act.action_type == "single_click":
                self._open_messages(act.provider, act.session_id)
            elif act.action_type == "double_click":
                s = self.service.get_session(act.provider, act.session_id)
                if s and s.can_jump:
                    self._trigger_jump_session(act.provider, act.session_id, act.source_client, action="dblclick_body")
                else:
                    reason = s.jump_reason if s else "会话不存在或不可进入"
                    self._set_banner(f"不可进入（{reason}），可单击正文或按 R 阅读消息", is_error=True)
        elif act.region_kind == "project_row":
            if act.action_type == "single_click":
                self._open_project_detail(act.project_key)
            elif act.action_type == "double_click":
                self._trigger_jump_project(act.project_key, act.source_client, action="dblclick_project")

    def flush_click_timers(self, now: Optional[float] = None) -> None:
        for act in self.clicks.flush_due(now=now):
            self._dispatch_resolved_click(act)

    def _move_project_selection(self, delta: int) -> None:
        if not self._projects:
            return
        keys = [p.project_key for p in self._projects]
        idx = keys.index(self.state.selected_project_key) if self.state.selected_project_key in keys else 0
        nxt = max(0, min(len(keys) - 1, idx + delta))
        self.state.selected_project_key = keys[nxt]
        self._needs_redraw = True

    def _move_session_selection(self, delta: int) -> None:
        cur = self._current_session_list()
        if not cur:
            return
        keys = [s.stable_key for s in cur]
        idx = keys.index(self.state.selected_session_key) if self.state.selected_session_key in keys else 0
        nxt = max(0, min(len(keys) - 1, idx + delta))
        self.state.selected_session_key = keys[nxt]
        self._needs_redraw = True

    def _scroll_messages(self, delta_from_bottom: int) -> None:
        self.state.message_scroll_from_bottom = max(0, self.state.message_scroll_from_bottom + delta_from_bottom)
        if self.state.message_scroll_from_bottom == 0:
            self.state.message_has_new_below = False
        self._needs_redraw = True

    def render_once(self, width: int = 120, height: int = 36) -> str:
        frame, hitmap = self.renderer.render(
            width=width,
            height=height,
            state=self.state,
            overview=self._analytics.get("overview") or {},
            projects=self._projects,
            home_sessions=self._home_sessions,
            folded_online_count=len(self._folded_online),
            all_sessions=self._sessions,
            analytics=self._analytics,
            messages=self._messages,
            message_meta=self._message_meta,
            doctor_report=self._doctor_report,
        )
        self.hitmap = hitmap
        self._needs_redraw = False
        return frame

    def run(self) -> int:
        import termios
        import tty

        fd = sys.stdin.fileno()
        old_termios = termios.tcgetattr(fd)
        self._running = True

        def _on_winch(_signum, _frame):
            self._needs_redraw = True

        prev_winch = signal.signal(signal.SIGWINCH, _on_winch)

        try:
            tty.setraw(fd)
            # 开启备选屏幕、隐藏光标、开启 SGR 鼠标（tmux 下仍由 tmux 守卫转发，直连时 SGR 兜底）
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
            sys.stdout.flush()

            self.refresh_data(full_history=True)
            refresh_s = max(0.5, self.service.config.refresh_interval_ms / 1000.0)
            msg_poll_s = max(0.2, self.service.config.message_poll_ms / 1000.0)

            while self._running:
                if self._needs_redraw:
                    sz = shutil.get_terminal_size((120, 36))
                    frame = self.render_once(sz.columns, sz.lines)
                    sys.stdout.write(frame)
                    sys.stdout.flush()

                rlist, _, _ = select.select([fd], [], [], 0.08)
                now = time.monotonic()
                if rlist:
                    data = os.read(fd, 4096)
                    if not data:
                        break
                    for ev in self.parser.feed(data):
                        if not self.handle_event(ev, now=now):
                            self._running = False
                            break
                else:
                    for ev in self.parser.flush_pending_escape():
                        if not self.handle_event(ev, now=now):
                            self._running = False
                            break

                self.flush_click_timers(now=now)

                if self.state.page == "messages" and (now - self._last_msg_poll_ts) >= msg_poll_s:
                    self._poll_messages()
                if (now - self._last_refresh_ts) >= refresh_s:
                    self.refresh_data(full_history=False)

            return 0
        finally:
            signal.signal(signal.SIGWINCH, prev_winch)
            try:
                sys.stdout.write("\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")
                sys.stdout.flush()
            except Exception:
                pass
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_termios)
            except Exception:
                pass
