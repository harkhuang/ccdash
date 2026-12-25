"""CCDash TUI 高密度深色渲染器与精准 CJK 宽度 HitMap。

核心保证：
1. 渲染与命中映射同源：每个可点击区域在写入画布时即按 wcwidth 计算精确视觉列 [x1, x2]。
2. 中文、窄屏、窗口缩放下按钮列纵向对齐，先收缩摘要正文，绝不发生按钮错位。
3. 按钮 [进入] 使用绿底黑粗体；[只读] 灰色；工作绿、等待亮黄、空闲蓝、关闭灰、未读橙。
4. 首页严格按 全局概览 -> PROJECTS -> SESSIONS -> TOKEN TREND 顺序呈现。
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Any, Optional

from wcwidth import wcwidth, wcswidth

from ..models import (
    Message,
    Project,
    RuntimeStatus,
    STATUS_LABELS_ZH,
    Session,
)

# 24-bit ANSI 深色开发者主题色板
RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"

BG_BASE = "\x1b[48;2;11;15;25m"
BG_PANEL = "\x1b[48;2;17;24;39m"
BG_SEL = "\x1b[48;2;30;41;59m"
BG_HEADER = "\x1b[48;2;15;23;42m"

FG_TEXT = "\x1b[38;2;226;232;240m"
FG_MUTED = "\x1b[38;2;148;163;184m"
FG_SUBTLE = "\x1b[38;2;100;116;139m"
FG_CYAN = "\x1b[38;2;56;189;248m"
FG_INDIGO = "\x1b[38;2;129;140;248m"
FG_GREEN = "\x1b[38;2;34;197;94m"
FG_YELLOW = "\x1b[38;2;250;204;21m"
FG_BLUE = "\x1b[38;2;96;165;250m"
FG_ORANGE = "\x1b[38;2;251;146;60m"
FG_RED = "\x1b[38;2;248;113;113m"
FG_PURPLE = "\x1b[38;2;192;132;252m"

# 绿色背景 + 黑色粗体 [进入] 按钮
BTN_ENTER_STYLE = "\x1b[48;2;34;197;94m\x1b[38;2;2;6;23m\x1b[1m"
# 灰色 [只读] 按钮
BTN_READONLY_STYLE = "\x1b[48;2;51;65;85m\x1b[38;2;203;213;225m"
# 未读醒目橙色标签
BADGE_UNREAD_STYLE = "\x1b[48;2;154;52;18m\x1b[38;2;255;237;213m\x1b[1m"
# 接管按钮（琥珀色）
BTN_TAKEOVER_STYLE = "\x1b[48;2;217;119;6m\x1b[38;2;2;6;23m\x1b[1m"


def display_width(text: str) -> int:
    w = wcswidth(text)
    if w >= 0:
        return w
    total = 0
    for ch in text:
        cw = wcwidth(ch)
        if cw > 0:
            total += cw
    return total


def truncate_width(text: str, max_w: int, ellipsis: str = "…") -> str:
    """按终端实际显示列宽安全截断（准确处理中文双宽字符）。"""
    if max_w <= 0:
        return ""
    if display_width(text) <= max_w:
        return text
    ew = display_width(ellipsis)
    limit = max(0, max_w - ew)
    out: list[str] = []
    cur = 0
    for ch in text:
        cw = wcwidth(ch)
        if cw < 0:
            continue
        if cur + cw > limit:
            break
        out.append(ch)
        cur += cw
    return "".join(out) + (ellipsis if max_w >= ew else "")


def pad_width(text: str, target_w: int, align: str = "left") -> str:
    clipped = truncate_width(text, target_w)
    w = display_width(clipped)
    gap = max(0, target_w - w)
    if align == "right":
        return (" " * gap) + clipped
    if align == "center":
        left = gap // 2
        return (" " * left) + clipped + (" " * (gap - left))
    return clipped + (" " * gap)


def fmt_tokens(n: Optional[int]) -> str:
    if n is None:
        return "不可用"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def fmt_age(ts_ms: int, now_ms: Optional[int] = None) -> str:
    if not ts_ms:
        return "-"
    cur = now_ms if now_ms is not None else int(datetime.datetime.now().timestamp() * 1000)
    diff = max(0, int((cur - ts_ms) / 1000))
    if diff < 60:
        return f"{diff}s前"
    if diff < 3600:
        return f"{diff // 60}m前"
    if diff < 86400:
        return f"{diff // 3600}h前"
    return f"{diff // 86400}d前"


def status_style(status: RuntimeStatus) -> str:
    if status == RuntimeStatus.WORKING:
        return FG_GREEN + BOLD
    if status == RuntimeStatus.WAITING:
        return FG_YELLOW + BOLD
    if status == RuntimeStatus.IDLE:
        return FG_BLUE
    if status == RuntimeStatus.CLOSED:
        return FG_SUBTLE
    return FG_PURPLE + BOLD


@dataclass
class HitRegion:
    y: int
    x1: int                   # inclusive 0-based visual column
    x2: int                   # inclusive 0-based visual column
    page: str
    section: str              # "projects" | "sessions" | "header" | "detail" | "messages" | "trend"
    kind: str                 # "enter_btn" | "readonly_btn" | "status_badge" | "unread_badge" | "body" | "project_row" | "fold_toggle" | "trend_toggle" | "mark_read_btn" | "back_btn" | "open_messages_btn" | "doctor_btn"
    target_key: str           # stable_key (provider:full_sid) 或 project_key 或 按钮标识
    provider: str = ""
    session_id: str = ""
    project_key: str = ""


class HitMap:
    """单帧精确命中表，由渲染器同步生成，键盘和鼠标共用。"""

    def __init__(self) -> None:
        self.regions: list[HitRegion] = []

    def add(self, region: HitRegion) -> None:
        if region.x2 >= region.x1:
            self.regions.append(region)

    def hit_test(self, x: int, y: int) -> Optional[HitRegion]:
        # 后添加的更精细区域优先（如按钮优先于整行）
        for r in reversed(self.regions):
            if r.y == y and r.x1 <= x <= r.x2:
                return r
        return None


class _LineBuilder:
    """按精确显示列宽拼装单行并同步登记 HitRegion。"""

    def __init__(self, y: int, width: int, page: str, hitmap: HitMap, bg: str = BG_BASE):
        self.y = y
        self.width = width
        self.page = page
        self.hitmap = hitmap
        self.bg = bg
        self.col = 0
        self.parts: list[str] = [bg]

    def put(
        self,
        text: str,
        style: str = FG_TEXT,
        *,
        hit_section: Optional[str] = None,
        hit_kind: Optional[str] = None,
        target_key: str = "",
        provider: str = "",
        session_id: str = "",
        project_key: str = "",
    ) -> None:
        rem = self.width - self.col
        if rem <= 0 or not text:
            return
        clipped = truncate_width(text, rem, ellipsis="…")
        w = display_width(clipped)
        if w <= 0:
            return
        x1 = self.col
        x2 = self.col + w - 1
        self.parts.append(f"{style}{clipped}{RESET}{self.bg}")
        self.col += w
        if hit_kind:
            self.hitmap.add(
                HitRegion(
                    y=self.y,
                    x1=x1,
                    x2=x2,
                    page=self.page,
                    section=hit_section or "",
                    kind=hit_kind,
                    target_key=target_key,
                    provider=provider,
                    session_id=session_id,
                    project_key=project_key,
                )
            )

    def finish(self) -> str:
        if self.col < self.width:
            self.parts.append(" " * (self.width - self.col))
        self.parts.append(RESET)
        return "".join(self.parts)


@dataclass
class RenderState:
    page: str = "home"  # "home" | "project_detail" | "session_detail" | "messages" | "doctor" | "takeover_confirm"
    focus_section: str = "sessions"  # "projects" | "sessions"
    selected_project_key: Optional[str] = None
    selected_session_key: Optional[str] = None
    active_project_key: Optional[str] = None
    active_session_key: Optional[str] = None
    fold_expanded: bool = False
    show_all_history: bool = False
    trend_mode: str = "hourly"  # "hourly" | "daily"
    provider_filter: Optional[str] = None  # None | "claude" | "codex"
    sort_mode: str = "default"  # "default" | "tokens" | "recent"
    search_mode: bool = False
    search_query: str = ""
    project_scroll: int = 0
    session_scroll: int = 0
    message_scroll_from_bottom: int = 0
    message_has_new_below: bool = False
    status_banner: str = ""
    status_banner_is_error: bool = False
    last_visible_completed_msg: Optional[tuple[str, int, int]] = None  # (msg_id, ts_ms, ordinal)
    pending_takeover_key: Optional[str] = None
    takeover_confirm_stage: int = 1
    takeover_return_page: str = "home"


class TUIRenderer:
    """将状态渲染为完整终端帧并返回同步的 HitMap。"""

    def render(
        self,
        *,
        width: int,
        height: int,
        state: RenderState,
        overview: dict[str, Any],
        projects: list[Project],
        home_sessions: list[Session],
        folded_online_count: int,
        all_sessions: list[Session],
        analytics: dict[str, Any],
        messages: Optional[list[Message]] = None,
        message_meta: Optional[dict[str, Any]] = None,
        doctor_report: Optional[dict[str, Any]] = None,
    ) -> tuple[str, HitMap]:
        w = max(60, width)
        h = max(16, height)
        hitmap = HitMap()
        lines: list[str] = []

        # 顶栏（第 0 行）：标题 + 导航按钮 + 筛选/排序
        lb0 = _LineBuilder(0, w, state.page, hitmap, bg=BG_HEADER)
        lb0.put(" CCDash ", style="\x1b[48;2;16;185;129m\x1b[38;2;2;6;23m\x1b[1m")
        lb0.put(" 个人 AI 总控工作台 ", style=FG_TEXT + BOLD)
        if state.page != "home":
            lb0.put(" [Esc 返回] ", style=BTN_READONLY_STYLE, hit_section="header", hit_kind="back_btn", target_key="back")
            lb0.put(" ", style=FG_SUBTLE)
        lb0.put(
            f" 筛选:{state.provider_filter or '全部'} ",
            style=FG_CYAN,
            hit_section="header",
            hit_kind="filter_btn",
            target_key="filter",
        )
        lb0.put(
            f" 排序:{state.sort_mode} ",
            style=FG_INDIGO,
            hit_section="header",
            hit_kind="sort_btn",
            target_key="sort",
        )
        lb0.put(
            " [自检 D] ",
            style=BTN_READONLY_STYLE,
            hit_section="header",
            hit_kind="doctor_btn",
            target_key="doctor",
        )
        if state.search_mode or state.search_query:
            lb0.put(f"  搜索: /{state.search_query}{'▏' if state.search_mode else ''}", style=FG_YELLOW + BOLD)
        lines.append(lb0.finish())

        # 第 1 行：全局概览指标条
        lb1 = _LineBuilder(1, w, state.page, hitmap, bg=BG_PANEL)
        ov = overview or {}
        cache_s = f"{ov['cache_hit_pct']}%" if ov.get("cache_hit_pct") is not None else "不可用"
        ctx_s = f"{ov['max_context_pct']}%" if ov.get("max_context_pct") is not None else "不可用"
        lb1.put(f" 今日Token:{fmt_tokens(ov.get('today_tokens', 0))} ", style=FG_CYAN + BOLD)
        lb1.put(f" 请求:{ov.get('today_requests', 0)} ", style=FG_TEXT)
        sh_cnt = ov.get("shell_sessions", 0)
        sh_part = f" Shell:{sh_cnt}" if sh_cnt else ""
        lb1.put(f" Claude:{ov.get('claude_sessions', 0)} Codex:{ov.get('codex_sessions', 0)}{sh_part} ", style=FG_MUTED)
        lb1.put(f" 工作:{ov.get('working_count', 0)} ", style=FG_GREEN + BOLD)
        lb1.put(f" 等待:{ov.get('waiting_count', 0)} ", style=FG_YELLOW + BOLD)
        lb1.put(f" 未读:{ov.get('unread_count', 0)} ", style=FG_ORANGE + BOLD)
        lb1.put(f" 缓存:{cache_s} 上下文峰值:{ctx_s}", style=FG_SUBTLE)
        lines.append(lb1.finish())

        body_rows = max(6, h - 4)  # 留 2 行底部状态/快捷键栏

        if state.page == "home":
            self._render_home(
                lines,
                start_y=2,
                body_rows=body_rows,
                w=w,
                state=state,
                projects=projects,
                home_sessions=home_sessions,
                folded_online_count=folded_online_count,
                analytics=analytics,
                hitmap=hitmap,
            )
        elif state.page == "project_detail":
            self._render_project_detail(
                lines,
                start_y=2,
                body_rows=body_rows,
                w=w,
                state=state,
                projects=projects,
                all_sessions=all_sessions,
                hitmap=hitmap,
            )
        elif state.page == "session_detail":
            self._render_session_detail(
                lines,
                start_y=2,
                body_rows=body_rows,
                w=w,
                state=state,
                all_sessions=all_sessions,
                hitmap=hitmap,
            )
        elif state.page == "messages":
            self._render_messages(
                lines,
                start_y=2,
                body_rows=body_rows,
                w=w,
                state=state,
                all_sessions=all_sessions,
                messages=messages or [],
                message_meta=message_meta or {},
                hitmap=hitmap,
            )
        elif state.page == "takeover_confirm":
            self._render_takeover_confirm(
                lines,
                start_y=2,
                body_rows=body_rows,
                w=w,
                state=state,
                all_sessions=all_sessions,
                hitmap=hitmap,
            )
        elif state.page == "doctor":
            self._render_doctor(
                lines,
                start_y=2,
                body_rows=body_rows,
                w=w,
                doctor_report=doctor_report or {},
                hitmap=hitmap,
            )

        # 补足空行至 h - 2
        while len(lines) < h - 2:
            lb = _LineBuilder(len(lines), w, state.page, hitmap, bg=BG_BASE)
            lines.append(lb.finish())
        lines = lines[: h - 2]

        # 倒数第 2 行：即时提示/诊断横幅
        lb_msg = _LineBuilder(h - 2, w, state.page, hitmap, bg=BG_PANEL)
        if state.status_banner:
            st = FG_RED + BOLD if state.status_banner_is_error else FG_GREEN
            lb_msg.put(f" {state.status_banner}", style=st)
        else:
            lb_msg.put(" 提示：单击[进入]直达原终端 | 单击正文/未读看消息 | 双击正文直达 | F12 独立返回看板", style=FG_SUBTLE)
        lines.append(lb_msg.finish())

        # 最底行：快捷键提示
        lb_foot = _LineBuilder(h - 1, w, state.page, hitmap, bg=BG_HEADER)
        lb_foot.put(
            " J:进入  N:下一等待  R:阅读  M:已读  T:接管  Enter:详情  Tab:切区  /:搜索  s:排序  f:筛选  t:趋势  F12:回看板  Esc:返回  Q:退出 ",
            style=FG_MUTED,
        )
        lines.append(lb_foot.finish())

        frame = "\x1b[H" + "\r\n".join(lines)
        return frame, hitmap

    def _render_home(
        self,
        lines: list[str],
        *,
        start_y: int,
        body_rows: int,
        w: int,
        state: RenderState,
        projects: list[Project],
        home_sessions: list[Session],
        folded_online_count: int,
        analytics: dict[str, Any],
        hitmap: HitMap,
    ) -> None:
        # 动态分配三大区高度：PROJECTS -> SESSIONS -> TOKEN TREND
        trend_h = 5 if body_rows >= 14 else 3
        proj_max = max(2, min(len(projects) + 1, max(3, (body_rows - trend_h) // 3)))
        sess_h = max(4, body_rows - proj_max - trend_h)

        # ── 1. PROJECTS ──
        y = start_y
        p_focus = "● " if state.focus_section == "projects" else "  "
        lb_ph = _LineBuilder(y, w, "home", hitmap, bg=BG_PANEL)
        lb_ph.put(f"{p_focus}PROJECTS ({len(projects)})", style=FG_CYAN + BOLD)
        lb_ph.put("   工程名 / Token占比 / 会话·工作·等待·未读 / 近5m / 最近活动", style=FG_SUBTLE)
        lines.append(lb_ph.finish())
        y += 1

        proj_rows = max(1, proj_max - 1)
        vis_projects = projects[state.project_scroll : state.project_scroll + proj_rows]
        max_tok = max([p.today_tokens or p.total_tokens for p in projects] or [1])
        bar_w = 12 if w >= 100 else 6

        for p in vis_projects:
            selected = state.focus_section == "projects" and state.selected_project_key == p.project_key
            bg = BG_SEL if selected else BG_BASE
            lb = _LineBuilder(y, w, "home", hitmap, bg=bg)
            marker = "▸" if selected else " "
            lb.put(f"{marker} ", style=FG_CYAN if selected else FG_SUBTLE)
            pname_w = 20 if w >= 100 else 14
            lb.put(
                pad_width(p.name, pname_w),
                style=FG_TEXT + (BOLD if selected else ""),
                hit_section="projects",
                hit_kind="project_row",
                target_key=p.project_key,
                project_key=p.project_key,
            )
            lb.put(" ", style=FG_SUBTLE)
            val = p.today_tokens or p.total_tokens
            filled = int(round((val / max_tok) * bar_w)) if max_tok > 0 and val > 0 else 0
            bar = ("█" * filled) + ("░" * (bar_w - filled))
            lb.put(bar, style=FG_INDIGO)
            lb.put(f" {p.token_share_pct:4.1f}% ", style=FG_MUTED)
            lb.put(f"会话:{p.total_sessions:<2} ", style=FG_TEXT)
            lb.put(f"工:{p.working_count} ", style=FG_GREEN if p.working_count else FG_SUBTLE)
            lb.put(f"等:{p.waiting_count} ", style=FG_YELLOW if p.waiting_count else FG_SUBTLE)
            lb.put(f"未读:{p.unread_count} ", style=FG_ORANGE if p.unread_count else FG_SUBTLE)
            lb.put(f"5m:{fmt_tokens(p.recent_5m_tokens):>6} ", style=FG_CYAN if p.recent_5m_tokens else FG_SUBTLE)
            lb.put(fmt_age(p.last_activity_ms), style=FG_SUBTLE)
            lines.append(lb.finish())
            y += 1

        while y < start_y + proj_max:
            lines.append(_LineBuilder(y, w, "home", hitmap, bg=BG_BASE).finish())
            y += 1

        # ── 2. SESSIONS ──
        s_focus = "● " if state.focus_section == "sessions" else "  "
        lb_sh = _LineBuilder(y, w, "home", hitmap, bg=BG_PANEL)
        lb_sh.put(f"{s_focus}SESSIONS ({len(home_sessions)})", style=FG_CYAN + BOLD)
        if folded_online_count > 0:
            fold_label = (
                f" [收起其他在线 {folded_online_count}] "
                if state.fold_expanded
                else f" [展开其他在线 {folded_online_count}] "
            )
            lb_sh.put("  ", style=FG_SUBTLE)
            lb_sh.put(
                fold_label,
                style=BTN_READONLY_STYLE,
                hit_section="sessions",
                hit_kind="fold_toggle",
                target_key="fold_toggle",
            )
        lb_sh.put("  状态 · 未读 · AI · 工程 · 操作 · 分支/摘要 · Token · 活动", style=FG_SUBTLE)
        lines.append(lb_sh.finish())
        y += 1

        sess_rows = max(1, sess_h - 1)
        vis_sessions = home_sessions[state.session_scroll : state.session_scroll + sess_rows]
        for s in vis_sessions:
            selected = state.focus_section == "sessions" and state.selected_session_key == s.stable_key
            self._render_session_row(lines, y, w, "home", s, selected, hitmap)
            y += 1

        if not vis_sessions and y < start_y + proj_max + sess_h:
            lb_empty = _LineBuilder(y, w, "home", hitmap, bg=BG_BASE)
            lb_empty.put("   暂无匹配的活跃会话（按 / 搜索或执行 ccdash start claude / codex 启动）", style=FG_SUBTLE)
            lines.append(lb_empty.finish())
            y += 1

        while y < start_y + proj_max + sess_h:
            lines.append(_LineBuilder(y, w, "home", hitmap, bg=BG_BASE).finish())
            y += 1

        # ── 3. TOKEN TREND ──
        self._render_trend_section(lines, y, trend_h, w, state, analytics, hitmap)

    def _render_session_row(
        self,
        lines: list[str],
        y: int,
        w: int,
        page: str,
        s: Session,
        selected: bool,
        hitmap: HitMap,
    ) -> None:
        """渲染单行会话，严格纵向对齐按钮列，窄屏优先收缩正文摘要。"""
        bg = BG_SEL if selected else BG_BASE
        lb = _LineBuilder(y, w, page, hitmap, bg=bg)
        lb.put("▸ " if selected else "  ", style=FG_CYAN if selected else FG_SUBTLE)

        # 列1：运行状态（固定 4 宽，单击进会话详情诊断，不标已读）
        st_lbl = pad_width(STATUS_LABELS_ZH.get(s.status, "未知"), 4)
        lb.put(
            st_lbl,
            style=status_style(s.status),
            hit_section="sessions",
            hit_kind="status_badge",
            target_key=s.stable_key,
            provider=s.provider,
            session_id=s.session_id,
            project_key=s.project_key,
        )
        lb.put(" ", style=FG_SUBTLE)

        # 列2：未读独立标记（固定 4 宽，醒目橙色，绝不覆盖进程状态；单击开消息页）
        if s.is_unread:
            lb.put(
                "未读",
                style=BADGE_UNREAD_STYLE,
                hit_section="sessions",
                hit_kind="unread_badge",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
        else:
            lb.put("已读", style=FG_SUBTLE)
        lb.put(" ", style=FG_SUBTLE)

        # 列3：终端/AI 类型（固定 6 宽）
        if s.provider == "claude":
            prov_lbl, prov_st = "Claude", FG_CYAN
        elif s.provider == "codex":
            prov_lbl, prov_st = "Codex ", FG_GREEN
        else:
            prov_lbl, prov_st = "Shell ", FG_INDIGO
        lb.put(prov_lbl, style=prov_st)
        lb.put(" ", style=FG_SUBTLE)

        # 列4：项目名（固定宽度，紧邻按钮，确保整列纵向对齐）
        proj_w = 16 if w >= 110 else 12
        lb.put(
            pad_width(s.project_name, proj_w),
            style=FG_TEXT + BOLD,
            hit_section="sessions",
            hit_kind="body",
            target_key=s.stable_key,
            provider=s.provider,
            session_id=s.session_id,
            project_key=s.project_key,
        )
        lb.put(" ", style=FG_SUBTLE)

        # 列5：操作按钮（固定 6 宽，整列纵向对齐；绿色底黑粗体 [进入] / 灰色 [只读]）
        if s.can_jump:
            lb.put(
                "[进入]",
                style=BTN_ENTER_STYLE,
                hit_section="sessions",
                hit_kind="enter_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
        else:
            lb.put(
                "[只读]",
                style=BTN_READONLY_STYLE,
                hit_section="sessions",
                hit_kind="readonly_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
        lb.put(" ", style=FG_SUBTLE)

        # 右侧固定统计列（Token + 请求 + 活动时间）
        tok_s = fmt_tokens(s.today_usage.total_tokens if (s.today_usage.total_tokens or 0) > 0 else s.usage.total_tokens)
        age_s = fmt_age(s.last_activity_ms)
        right_str = f" {s.usage.requests:>3}次 {tok_s:>7} {age_s:>6}" if w >= 95 else f" {tok_s:>7}"
        right_w = display_width(right_str)

        # 列6：正文摘要（窄屏优先收缩这里，绝不挤压按钮列！）
        body_w = max(8, w - lb.col - right_w)
        branch_pfx = f"[{s.git_branch}] " if s.git_branch and w >= 115 else ""
        unlinked_pfx = "[待关联] " if s.is_unlinked else ""
        summary_text = f"{unlinked_pfx}{branch_pfx}{s.latest_summary or s.title}"
        lb.put(
            pad_width(summary_text, body_w),
            style=FG_TEXT if s.is_unread else FG_MUTED,
            hit_section="sessions",
            hit_kind="body",
            target_key=s.stable_key,
            provider=s.provider,
            session_id=s.session_id,
            project_key=s.project_key,
        )

        # 尾部统计
        lb.put(right_str, style=FG_SUBTLE)
        lines.append(lb.finish())

    def _render_trend_section(
        self,
        lines: list[str],
        start_y: int,
        rows: int,
        w: int,
        state: RenderState,
        analytics: dict[str, Any],
        hitmap: HitMap,
    ) -> None:
        y = start_y
        lb_h = _LineBuilder(y, w, "home", hitmap, bg=BG_PANEL)
        mode_lbl = "今日逐小时" if state.trend_mode == "hourly" else "近七日趋势"
        lb_h.put(f"  TOKEN TREND · {mode_lbl} ", style=FG_CYAN + BOLD)
        lb_h.put(
            " [切换周期 t] ",
            style=BTN_READONLY_STYLE,
            hit_section="trend",
            hit_kind="trend_toggle",
            target_key="trend_toggle",
        )
        lb_h.put("  █ Claude  ▓ Codex", style=FG_SUBTLE)
        lines.append(lb_h.finish())
        y += 1

        buckets = (
            analytics.get("hourly", [])
            if state.trend_mode == "hourly"
            else analytics.get("daily_7d", [])
        )
        blocks = " ▁▂▃▄▅▆▇█"
        max_v = max([b.get("total_tokens", 0) for b in buckets] or [1])

        if rows >= 4 and buckets:
            lb_c = _LineBuilder(y, w, "home", hitmap, bg=BG_BASE)
            lb_c.put("  总量: ", style=FG_MUTED)
            for b in buckets:
                v = b.get("total_tokens", 0)
                idx = int(round((v / max_v) * 8)) if max_v > 0 and v > 0 else 0
                st = FG_CYAN if b.get("claude_tokens", 0) >= b.get("codex_tokens", 0) else FG_GREEN
                lb_c.put(blocks[idx] * (2 if state.trend_mode == "hourly" else 4), style=st)
                if state.trend_mode == "daily":
                    lb_c.put(" ", style=FG_SUBTLE)
            lines.append(lb_c.finish())
            y += 1

            lb_lbl = _LineBuilder(y, w, "home", hitmap, bg=BG_BASE)
            if state.trend_mode == "hourly":
                lb_lbl.put("  时段: 00  02  04  06  08  10  12  14  16  18  20  22", style=FG_SUBTLE)
            else:
                lbls = " ".join(f"{b.get('label', ''):>4}" for b in buckets)
                lb_lbl.put(f"  日期: {lbls}", style=FG_SUBTLE)
            lines.append(lb_lbl.finish())
            y += 1

        # 模型消耗汇总行
        if y < start_y + rows:
            lb_m = _LineBuilder(y, w, "home", hitmap, bg=BG_BASE)
            models = analytics.get("by_model", [])[:3]
            if models:
                parts = [f"{m['provider']}/{m['model']}: {fmt_tokens(m['total_tokens'])} ({m['requests']}次)" for m in models]
                lb_m.put("  模型分布: " + "  |  ".join(parts), style=FG_MUTED)
            else:
                lb_m.put("  模型分布: 暂无近七日 Token 事件", style=FG_SUBTLE)
            lines.append(lb_m.finish())
            y += 1

    def _render_project_detail(
        self,
        lines: list[str],
        *,
        start_y: int,
        body_rows: int,
        w: int,
        state: RenderState,
        projects: list[Project],
        all_sessions: list[Session],
        hitmap: HitMap,
    ) -> None:
        y = start_y
        proj = next((p for p in projects if p.project_key == state.active_project_key), None)
        proj_sessions = [s for s in all_sessions if s.project_key == state.active_project_key]

        lb = _LineBuilder(y, w, "project_detail", hitmap, bg=BG_PANEL)
        if proj:
            lb.put(f" 工程详情: {proj.name} ", style=FG_CYAN + BOLD)
            lb.put(f" 路径:{proj.cwd}  分支:{proj.git_branch or '-'}  共 {len(proj_sessions)} 个会话 (在线 {proj.online_sessions})", style=FG_MUTED)
        else:
            lb.put(" 工程详情（未找到目标工程）", style=FG_RED)
        lines.append(lb.finish())
        y += 1

        # 汇总热点工具/文件
        tool_tot: dict[str, int] = {}
        file_tot: dict[str, int] = {}
        for s in proj_sessions:
            for k, v in s.tool_stats.items():
                tool_tot[k] = tool_tot.get(k, 0) + v
            for k, v in s.file_reads.items():
                file_tot[k] = file_tot.get(k, 0) + v
        top_tools = ", ".join(f"{k}:{v}" for k, v in sorted(tool_tot.items(), key=lambda x: -x[1])[:5]) or "无"
        top_files = ", ".join(f"{k.split('/')[-1]}:{v}" for k, v in sorted(file_tot.items(), key=lambda x: -x[1])[:4]) or "无"

        lb2 = _LineBuilder(y, w, "project_detail", hitmap, bg=BG_BASE)
        lb2.put(f"  工具调用Top: {top_tools}  |  热点文件: {top_files}", style=FG_SUBTLE)
        lines.append(lb2.finish())
        y += 1

        max_rows = max(1, body_rows - 2)
        for s in proj_sessions[state.session_scroll : state.session_scroll + max_rows]:
            sel = state.selected_session_key == s.stable_key
            self._render_session_row(lines, y, w, "project_detail", s, sel, hitmap)
            y += 1

    def _render_session_detail(
        self,
        lines: list[str],
        *,
        start_y: int,
        body_rows: int,
        w: int,
        state: RenderState,
        all_sessions: list[Session],
        hitmap: HitMap,
    ) -> None:
        y = start_y
        s = next((x for x in all_sessions if x.stable_key == state.active_session_key), None)
        if not s:
            lb = _LineBuilder(y, w, "session_detail", hitmap, bg=BG_BASE)
            lb.put(" 未找到该会话（可能已移除）", style=FG_RED)
            lines.append(lb.finish())
            return

        lb0 = _LineBuilder(y, w, "session_detail", hitmap, bg=BG_PANEL)
        lb0.put(f" 会话详情与诊断 · {s.provider.upper()} · {s.project_name} ", style=FG_CYAN + BOLD)
        if s.can_jump:
            lb0.put(
                "[进入]",
                style=BTN_ENTER_STYLE,
                hit_section="detail",
                hit_kind="enter_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
        else:
            lb0.put("[只读]", style=BTN_READONLY_STYLE)
        if s.can_takeover:
            lb0.put(" ", style=FG_SUBTLE)
            lb0.put(
                "[接管 T]",
                style=BTN_TAKEOVER_STYLE,
                hit_section="detail",
                hit_kind="takeover_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
        lb0.put(" ", style=FG_SUBTLE)
        lb0.put(
            "[打开消息页 R]",
            style=BTN_READONLY_STYLE,
            hit_section="detail",
            hit_kind="open_messages_btn",
            target_key=s.stable_key,
            provider=s.provider,
            session_id=s.session_id,
            project_key=s.project_key,
        )
        lines.append(lb0.finish())
        y += 1

        info_rows: list[tuple[str, str, str]] = [
            ("完整 Session ID", s.session_id, FG_TEXT),
            ("运行状态", f"{STATUS_LABELS_ZH.get(s.status, '未知')} — {s.status_reason}", status_style(s.status)),
            ("消息状态", "未读（有新完成回复）" if s.is_unread else "已读", FG_ORANGE if s.is_unread else FG_MUTED),
            ("跳转资格", f"{'可精准进入' if s.can_jump else '只读不可跳'} — {s.jump_reason}", FG_GREEN if s.can_jump else FG_YELLOW),
            ("工程路径 / 分支", f"{s.cwd}  (branch: {s.git_branch or '-'})", FG_TEXT),
            ("进程 / TTY", f"PID={s.runtime.pid}  procStart={s.runtime.proc_start}  TTY={s.runtime.tty or '无'}" if s.runtime else "进程未运行", FG_MUTED),
            ("tmux 绑定", f"socket={s.terminal.tmux_socket}  session={s.terminal.tmux_session}  pane={s.terminal.tmux_pane}  tty={s.terminal.pane_tty}" if s.terminal.tmux_pane else "未绑定到专用 tmux", FG_MUTED),
            ("关联核验", s.runtime.association_reason if s.runtime else "历史日志会话", FG_SUBTLE),
            ("Token 用量", f"总计:{fmt_tokens(s.usage.total_tokens)}  输入:{fmt_tokens(s.usage.input_tokens)}  输出:{fmt_tokens(s.usage.output_tokens)}  缓存读:{fmt_tokens(s.usage.cache_read_tokens)}  请求:{s.usage.requests}次  模型:{s.model or '-'}", FG_CYAN),
            ("统计口径", s.usage.accounting_note or "-", FG_SUBTLE),
            ("为何需要介入", s.needs_attention_reason or "当前无需紧急介入", FG_YELLOW if s.needs_attention_reason else FG_SUBTLE),
            ("离开期间发生", s.what_happened_while_away or s.latest_summary or "-", FG_TEXT),
            ("工具调用统计", ", ".join(f"{k}×{v}" for k, v in sorted(s.tool_stats.items(), key=lambda x: -x[1])[:8]) or "无", FG_MUTED),
            ("文件读取热点", ", ".join(f"{k}({v}次)" for k, v in sorted(s.file_reads.items(), key=lambda x: -x[1])[:5]) or "无", FG_MUTED),
            ("异常消耗提示", "；".join(s.anomalies) if s.anomalies else "无异常", FG_RED if s.anomalies else FG_SUBTLE),
        ]

        for label, val, st in info_rows:
            if y >= start_y + body_rows:
                break
            lb = _LineBuilder(y, w, "session_detail", hitmap, bg=BG_BASE)
            lb.put(f"  {pad_width(label, 16)}: ", style=FG_MUTED)
            lb.put(val, style=st)
            lines.append(lb.finish())
            y += 1

    def _render_messages(
        self,
        lines: list[str],
        *,
        start_y: int,
        body_rows: int,
        w: int,
        state: RenderState,
        all_sessions: list[Session],
        messages: list[Message],
        message_meta: dict[str, Any],
        hitmap: HitMap,
    ) -> None:
        y = start_y
        s = next((x for x in all_sessions if x.stable_key == state.active_session_key), None)
        if not s:
            lb = _LineBuilder(y, w, "messages", hitmap, bg=BG_BASE)
            lb.put(" 未找到目标会话", style=FG_RED)
            lines.append(lb.finish())
            return

        # 顶部会话条（始终绑定本页 s.stable_key，绝不受首页焦点变更影响）
        lb0 = _LineBuilder(y, w, "messages", hitmap, bg=BG_PANEL)
        lb0.put(f" 消息中心 · {s.provider.upper()} · {s.project_name} ({s.session_id[:8]}) ", style=FG_CYAN + BOLD)
        live_st_str = str(message_meta.get("status") or s.status.value)
        try:
            live_st = RuntimeStatus(live_st_str)
        except Exception:
            live_st = s.status
        lb0.put(f"[{STATUS_LABELS_ZH.get(live_st, '未知')}] ", style=status_style(live_st))
        if s.can_jump:
            lb0.put(
                "[进入]",
                style=BTN_ENTER_STYLE,
                hit_section="messages",
                hit_kind="enter_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
        else:
            lb0.put("[只读]", style=BTN_READONLY_STYLE)
        lb0.put(" ", style=FG_SUBTLE)
        lb0.put(
            "[标已读 M]",
            style=BTN_READONLY_STYLE,
            hit_section="messages",
            hit_kind="mark_read_btn",
            target_key=s.stable_key,
            provider=s.provider,
            session_id=s.session_id,
            project_key=s.project_key,
        )
        if s.can_takeover:
            lb0.put(" ", style=FG_SUBTLE)
            lb0.put(
                "[接管 T]",
                style=BTN_TAKEOVER_STYLE,
                hit_section="messages",
                hit_kind="takeover_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
        lines.append(lb0.finish())
        y += 1

        content_rows = max(1, body_rows - 1)
        if state.message_has_new_below and state.message_scroll_from_bottom > 0:
            content_rows = max(1, content_rows - 1)

        # 将消息展开为终端显示行，并携带每行所属消息元信息用于精确计算“实际阅读到末尾的已完成回复”
        rendered_rows: list[tuple[str, str, Optional[Message], bool]] = []
        wrap_w = max(20, w - 4)
        for m in messages:
            ts_str = datetime.datetime.fromtimestamp(m.timestamp_ms / 1000.0).strftime("%H:%M:%S") if m.timestamp_ms else ""
            if m.role == "user":
                hdr = f"▶ 用户  {ts_str}"
                hdr_st = FG_CYAN + BOLD
            else:
                tool_tag = f"  [工具×{len(m.tool_calls)}]" if m.tool_calls else ""
                hdr = f"◆ {s.provider.upper()}  {ts_str}{tool_tag}"
                hdr_st = FG_GREEN + BOLD
            rendered_rows.append((hdr, hdr_st, m, False))

            if m.tool_calls:
                tsum = ", ".join(f"{tc.name}({tc.summary[:24]})" if tc.summary else tc.name for tc in m.tool_calls[:4])
                rendered_rows.append((f"   ⚙ {tsum}", FG_SUBTLE, m, False))

            body_lines: list[str] = []
            for raw_ln in (m.text or "").splitlines() or [""]:
                cur = raw_ln
                if not cur:
                    body_lines.append("")
                    continue
                while cur:
                    part = truncate_width(cur, wrap_w, ellipsis="")
                    if not part:
                        part = cur[0]
                    body_lines.append(part)
                    cur = cur[len(part) :]

            for idx, bln in enumerate(body_lines):
                is_last_line_of_msg = idx == len(body_lines) - 1
                st = FG_TEXT if m.role == "assistant" else FG_BLUE
                rendered_rows.append((f"  {bln}", st, m, is_last_line_of_msg))
            rendered_rows.append(("", FG_BASE if False else FG_SUBTLE, None, False))

        if not rendered_rows:
            lb_e = _LineBuilder(y, w, "messages", hitmap, bg=BG_BASE)
            lb_e.put(f"  暂无可展示消息（{s.read_reason or '会话尚无对话记录'}）", style=FG_SUBTLE)
            lines.append(lb_e.finish())
            state.last_visible_completed_msg = None
            return

        total_r = len(rendered_rows)
        max_scroll = max(0, total_r - content_rows)
        scroll = min(max(0, state.message_scroll_from_bottom), max_scroll)
        state.message_scroll_from_bottom = scroll

        end_idx = total_r - scroll
        start_idx = max(0, end_idx - content_rows)
        visible_slice = rendered_rows[start_idx:end_idx]

        # 计算当前视野内“完整看到末尾的最后一条已完成助手回复”
        last_seen_comp: Optional[tuple[str, int, int]] = None
        for _, _, msg_obj, is_last_line in visible_slice:
            if msg_obj and msg_obj.role == "assistant" and msg_obj.is_complete and is_last_line:
                last_seen_comp = (msg_obj.message_id, msg_obj.timestamp_ms, msg_obj.ordinal)
        state.last_visible_completed_msg = last_seen_comp

        for text_ln, st, _, _ in visible_slice:
            lb = _LineBuilder(y, w, "messages", hitmap, bg=BG_BASE)
            lb.put(text_ln, style=st)
            lines.append(lb.finish())
            y += 1

        if state.message_has_new_below and state.message_scroll_from_bottom > 0:
            lb_n = _LineBuilder(y, w, "messages", hitmap, bg="\x1b[48;2;124;45;18m")
            lb_n.put(" ↓ 有新回复，按 End 查看最新 ", style=FG_YELLOW + BOLD)
            lines.append(lb_n.finish())

    def _render_takeover_confirm(
        self,
        lines: list[str],
        *,
        start_y: int,
        body_rows: int,
        w: int,
        state: RenderState,
        all_sessions: list[Session],
        hitmap: HitMap,
    ) -> None:
        y = start_y
        s = next((x for x in all_sessions if x.stable_key == state.pending_takeover_key), None)
        stage = max(1, state.takeover_confirm_stage)
        lb0 = _LineBuilder(y, w, "takeover_confirm", hitmap, bg=BG_PANEL)
        lb0.put(f" 接管确认 ({'2/2 强确认' if stage >= 2 else '1/2'}) ", style=FG_CYAN + BOLD)
        if s:
            lb0.put(f" · {s.provider.upper()} · {s.project_name} ({s.session_id[:12]}) ", style=FG_MUTED)
        lines.append(lb0.finish())
        y += 1
        if not s:
            lb = _LineBuilder(y, w, "takeover_confirm", hitmap, bg=BG_BASE)
            lb.put(" 未找到目标会话（可能已退出）", style=FG_RED)
            lines.append(lb.finish())
            return

        rows: list[tuple[str, str, str]] = [
            ("完整 Session ID", s.session_id, FG_TEXT),
            ("工程路径", s.cwd, FG_TEXT),
            ("运行状态", f"{STATUS_LABELS_ZH.get(s.status, '未知')} — {s.status_reason}", status_style(s.status)),
            ("外部进程", f"PID={s.runtime.pid}  procStart={s.runtime.proc_start}  TTY={s.runtime.tty or '无'}" if s.runtime else "无活跃进程", FG_MUTED),
            ("接管动作", "身份核验 → SIGTERM → 等待(约3s) → SIGKILL → 复核死亡 → 专用 tmux 原生 resume", FG_CYAN),
            ("安全保证", "任一环节失败立即中止，绝不启动 resume，不误杀无关进程", FG_GREEN),
        ]
        if stage >= 2:
            rows.insert(2, ("强确认警告", "原进程正在工作！接管可能丢失本轮尚未落盘的输出；再次确认才执行。", FG_RED + BOLD))

        for label, val, st in rows:
            if y >= start_y + body_rows - 1:
                break
            lb = _LineBuilder(y, w, "takeover_confirm", hitmap, bg=BG_BASE)
            lb.put(f"  {pad_width(label, 14)}: ", style=FG_MUTED)
            lb.put(val, style=st)
            lines.append(lb.finish())
            y += 1

        if y < start_y + body_rows:
            lb_btn = _LineBuilder(y, w, "takeover_confirm", hitmap, bg=BG_BASE)
            confirm_label = " [再次强确认接管 Enter] " if stage >= 2 else (" [继续强确认 Enter] " if s.takeover_requires_strong_confirm else " [确认接管 Enter] ")
            lb_btn.put(
                confirm_label,
                style=BTN_TAKEOVER_STYLE,
                hit_section="confirm",
                hit_kind="takeover_confirm_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
            lb_btn.put("  ", style=FG_SUBTLE)
            lb_btn.put(
                " [取消 Esc] ",
                style=BTN_READONLY_STYLE,
                hit_section="confirm",
                hit_kind="takeover_cancel_btn",
                target_key=s.stable_key,
                provider=s.provider,
                session_id=s.session_id,
                project_key=s.project_key,
            )
            lines.append(lb_btn.finish())

    def _render_doctor(
        self,
        lines: list[str],
        *,
        start_y: int,
        body_rows: int,
        w: int,
        doctor_report: dict[str, Any],
        hitmap: HitMap,
    ) -> None:
        y = start_y
        lb0 = _LineBuilder(y, w, "doctor", hitmap, bg=BG_PANEL)
        lb0.put(" CCDash Doctor 运行自检 ", style=FG_CYAN + BOLD)
        lb0.put(f" 检查时间: {doctor_report.get('checked_at', '-')}", style=FG_SUBTLE)
        lines.append(lb0.finish())
        y += 1

        disc = doctor_report.get("discovery") or {}
        tm = doctor_report.get("tmux") or {}
        summary_lines = [
            f"  OS 进程: Claude={disc.get('os_claude_procs', 0)}  Codex交互={disc.get('os_codex_interactive_procs', 0)}  Codex守护(已过滤)={disc.get('os_codex_daemon_procs_ignored', 0)}",
            f"  发现会话: 总计={disc.get('total_discovered_sessions', 0)} (Claude={disc.get('claude_sessions', 0)}, Codex={disc.get('codex_sessions', 0)})  在线={disc.get('online_sessions', 0)}  可跳={disc.get('jumpable_sessions', 0)}  待关联={disc.get('unlinked_processes', 0)}",
            f"  tmux({tm.get('socket', '-')}): 运行={tm.get('server_running')}  DASH存在={tm.get('desk_exists')}  Panes={tm.get('pane_count', 0)}  Clients={tm.get('client_count', 0)}",
            f"  tmux 版本: {tm.get('version') or '-'} (要求>={tm.get('min_required', '3.2')}, ok={tm.get('version_ok')})  binary={tm.get('binary') or '-'}",
            f"  透明托管钩子: {'已安装' if (doctor_report.get('hooks') or {}).get('installed') else '未安装 (ccdash hooks install)'}",
        ]
        for ln in summary_lines:
            if y >= start_y + body_rows:
                break
            lb = _LineBuilder(y, w, "doctor", hitmap, bg=BG_BASE)
            lb.put(ln, style=FG_TEXT)
            lines.append(lb.finish())
            y += 1

        for item in doctor_report.get("online_details", []):
            if y >= start_y + body_rows:
                break
            lb = _LineBuilder(y, w, "doctor", hitmap, bg=BG_BASE)
            tag = "[可跳]" if item.get("can_jump") else "[只读]"
            st = FG_GREEN if item.get("can_jump") else FG_YELLOW
            lb.put(f"  {tag} {item.get('provider')} PID={item.get('pid')} TTY={item.get('tty') or '-'} | {item.get('jump_reason')}", style=st)
            lines.append(lb.finish())
            y += 1
