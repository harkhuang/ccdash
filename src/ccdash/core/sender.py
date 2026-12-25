"""CCDash 原会话双向通信引擎：全链路身份核验、安全输入状态检测、tmux 安全投递与真实日志回执关联。

设计原则：
1. 官方接口调研结论（实测 192.168.3.101）：
   - Claude Code 2.1.119 无外部向已运行交互实例投递消息的官方 IPC 接口（--resume 会启动新进程，明文禁止）。
   - Codex CLI 0.142.2 原生交互 TUI 无外部投递官方接口（app-server 属实验守护进程且与独立交互 TUI 隔离，resume 禁止）。
   - 因此统一采用经完整身份校验 + ANSI 屏幕状态机校验的专用 tmux 安全投递方案（bracketed paste + Enter）。
2. 独立五重判断，绝不仅凭 idle 或进程存活放行：
   - session_located: 完整 (provider, session_id, pid, proc_start, tty, socket, pane_id) 一致且唯一
   - has_interactive_prompt: 非审批/权限确认/工作区信任/交互选项/copy-mode 状态
   - input_ready: 明确处于空闲状态且在 pane 中识别到对应 Provider 的空闲输入提示符
   - has_uncommitted_draft: 精确区分 ANSI dim placeholder 与真实未提交草稿（有草稿禁止发送）
   - confirmed_received: 仅当原始会话日志中出现匹配的新增真实用户消息时才确认已接收，绝不以 tmux 返回 0 冒充已接收
3. 严禁自动重发、严禁重复提交、严禁伪造消息、严禁 resume 或新建副本。
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Optional

from ..models import Message, Provider, RuntimeStatus, Session

if TYPE_CHECKING:
    from .service import CCDashService

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
DIM_ANSI_RE = re.compile(r"\x1b\[(?:0;)?2(?:;[0-9]+)?m")
REV_ANSI_RE = re.compile(r"\x1b\[(?:0;)?7(?:;[0-9]+)?m")
HLINE_RE = re.compile(r"^[\s─━═\-]{20,}$")

# 审批 / 确认 / 交互选择弹窗特征（命中任意一条即判定为交互/审批态，禁止发送）
INTERACTIVE_PATTERNS = [
    re.compile(r"Enter to confirm", re.I),
    re.compile(r"Esc to cancel", re.I),
    re.compile(r"Press enter to continue", re.I),
    re.compile(r"Press enter to insert", re.I),
    re.compile(r"Do you trust the contents", re.I),
    re.compile(r"Do you want to proceed", re.I),
    re.compile(r"Allow once\b", re.I),
    re.compile(r"Allow always\b", re.I),
    re.compile(r"Yes,\s*allow", re.I),
    re.compile(r"Yes,\s*I trust this folder", re.I),
    re.compile(r"Approve\s*/\s*Reject", re.I),
    re.compile(r"↑/↓\s*to\s*(?:navigate|select)", re.I),
    re.compile(r"^\s*[❯›>]\s*1\.\s+\S", re.M),
]

CODEX_AUTOCOMPLETE_RE = re.compile(r"Press enter to insert or esc to close", re.I)

MAX_SEND_CHARS = 8000
OFFICIAL_API_NOTE = (
    "Claude Code 2.1.119、Codex CLI 0.142.2 与 Antigravity CLI (agy) 均无向已运行交互式实例投递消息的官方 IPC 接口，"
    "已采用专用 tmux 完整身份核验 + 屏幕状态检测 + Bracketed Paste 安全投递方案。"
)


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def normalize_for_match(text: str) -> str:
    """归一化换行与首尾空白，用于比对发送内容与原始会话日志落盘的真实用户消息。"""
    s = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return re.sub(r"[ \t]+\n", "\n", s)


def _match_sent_text(sent_norm: str, logged_text: str) -> bool:
    logged_norm = normalize_for_match(logged_text)
    if not sent_norm or not logged_norm:
        return False
    if sent_norm == logged_norm:
        return True
    # 兼容部分终端/CLI 将尾部空白或长文本前后包裹轻微调整的情况
    if len(sent_norm) >= 6 and (sent_norm in logged_norm or logged_norm in sent_norm):
        return True
    # 兼容多行折行差异：折叠连续空白后精确比对
    c_sent = re.sub(r"\s+", " ", sent_norm)
    c_log = re.sub(r"\s+", " ", logged_norm)
    return c_sent == c_log or (len(c_sent) >= 8 and c_sent in c_log)


@dataclass
class SendChecks:
    session_located: bool = False
    input_ready: bool = False
    has_uncommitted_draft: bool = False
    has_interactive_prompt: bool = False

    def to_dict(self) -> dict[str, bool]:
        return asdict(self)


@dataclass
class SendCapability:
    can_send: bool
    code: str
    reason: str
    checks: SendChecks = field(default_factory=SendChecks)
    transport: str = "none"  # tmux_bracketed_paste | none
    official_api_note: str = OFFICIAL_API_NOTE

    def to_dict(self) -> dict[str, Any]:
        return {
            "can_send": self.can_send,
            "code": self.code,
            "reason": self.reason,
            "checks": self.checks.to_dict(),
            "transport": self.transport,
            "official_api_note": self.official_api_note,
        }


def analyze_pane_screen(
    provider: str,
    ansi_screen: Optional[str],
    flags: Optional[dict[str, Any]],
) -> tuple[bool, bool, bool, str, str]:
    """根据真实 tmux pane ANSI 屏幕与运行标志判定：(input_ready, has_draft, has_interactive, code, reason)。

    严格遵循：无法可靠确认时一律拒绝放行（宁保守不误发）。
    """
    if flags is None:
        return False, False, False, "pane_unreachable", "无法读取目标 tmux pane 运行状态，禁止自动发送"
    if flags.get("pane_dead"):
        return False, False, False, "pane_dead", "目标 tmux pane 进程已退出，无法发送"
    if flags.get("pane_in_mode"):
        return False, False, True, "pane_copy_mode", "目标终端当前处于 tmux 翻页/选择模式 (copy-mode)，请先退出后再发"
    if ansi_screen is None:
        return False, False, False, "capture_failed", "无法采集目标终端画面，无法确认可安全输入状态"

    plain_lines = [strip_ansi(ln).rstrip() for ln in ansi_screen.splitlines()]
    ansi_lines = ansi_screen.splitlines()
    # 聚焦底部 24 行，避免历史输出中的旧文案误判
    non_empty_idx = [i for i, ln in enumerate(plain_lines) if ln.strip()]
    if not non_empty_idx:
        return False, False, False, "empty_screen", "目标终端画面为空，尚未就绪"

    tail_start = max(0, non_empty_idx[-1] - 20)
    tail_plain = "\n".join(plain_lines[tail_start : non_empty_idx[-1] + 1])

    # 1. 检测审批 / 权限确认 / 信任目录 / 交互选择弹窗
    for pat in INTERACTIVE_PATTERNS:
        if pat.search(tail_plain):
            return (
                False,
                False,
                True,
                "interactive_prompt",
                "目标终端正处于审批、确认或交互选择界面，请先在原终端处理",
            )

    cursor_x = int(flags.get("cursor_x", 0))

    # 2. 按 Provider 精确识别空闲输入提示符与未提交草稿
    if provider == Provider.CLAUDE.value:
        # 实测 Claude Code v2.1.119：输入框位于底部两条 ──── 横线之间，提示符为 `❯` + 空格/\xa0
        # 存在未提交草稿时会显示 `ctrl+g to edit in Vim`、或 `[Pasted text`、或非 dim 真实文本、或多行内容
        if "ctrl+g to edit in Vim" in tail_plain or "[Pasted text" in tail_plain:
            return (
                False,
                True,
                False,
                "uncommitted_draft",
                "原终端存在未提交的输入草稿，为避免内容混杂已禁止自动发送",
            )

        # 查找底部两条横线夹住的输入区，或底部 ❯ 提示符行
        prompt_idx: Optional[int] = None
        for idx in range(non_empty_idx[-1], tail_start - 1, -1):
            ln = plain_lines[idx]
            if re.match(r"^\s*❯(?:\s|\xa0|$)", ln):
                prompt_idx = idx
                break

        if prompt_idx is None:
            return (
                False,
                False,
                False,
                "prompt_not_detected",
                "未在 Claude 终端识别到空闲输入提示符 (❯)，当前不可确认安全输入",
            )

        # 检查提示符下方至下一条分隔横线之间是否有多行续行草稿
        for next_idx in range(prompt_idx + 1, min(len(plain_lines), prompt_idx + 6)):
            nln = plain_lines[next_idx]
            if HLINE_RE.match(nln):
                break
            if nln.strip() and not nln.strip().startswith("? for shortcuts"):
                return (
                    False,
                    True,
                    False,
                    "uncommitted_draft",
                    "原终端输入框中存在多行未提交草稿，已禁止自动发送",
                )

        raw_ansi_line = ansi_lines[prompt_idx] if prompt_idx < len(ansi_lines) else ""
        plain_prompt = plain_lines[prompt_idx]
        after_prompt = re.sub(r"^\s*❯[\s\xa0]?", "", plain_prompt)
        if not after_prompt.strip():
            # 纯空提示符，安全
            return True, False, False, "ready", "已核验：Claude 原终端空闲且输入框为空，可安全发送"

        # 实测 Claude 空输入框会渲染 dim placeholder：`\x1b[7mT\x1b[0;2mry "..."` 且 cursor_x <= 2
        has_dim_placeholder = bool(DIM_ANSI_RE.search(raw_ansi_line))
        if has_dim_placeholder and cursor_x <= 2:
            # 再核对 ❯ 后到第一个 dim/rev 之间不能出现真实已键入的非空字符
            m_pos = raw_ansi_line.find("❯")
            after_ansi = raw_ansi_line[m_pos + 1 :] if m_pos >= 0 else raw_ansi_line
            first_dim = DIM_ANSI_RE.search(after_ansi)
            first_rev = REV_ANSI_RE.search(after_ansi)
            cut_at = min(
                [m.start() for m in (first_dim, first_rev) if m is not None] or [len(after_ansi)]
            )
            typed_prefix = strip_ansi(after_ansi[:cut_at]).replace("\xa0", "").strip()
            if not typed_prefix:
                return True, False, False, "ready", "已核验：Claude 原终端空闲且无未提交草稿，可安全发送"

        return (
            False,
            True,
            False,
            "uncommitted_draft",
            "原终端存在未提交的输入草稿，为避免内容混杂已禁止自动发送",
        )

    if provider == Provider.CODEX.value:
        # 实测 Codex CLI v0.142.2：空闲提示符为 `› ` + `\x1b[2m<placeholder>\x1b[0m` 且 cursor_x <= 2
        prompt_idx = None
        for idx in range(non_empty_idx[-1], tail_start - 1, -1):
            ln = plain_lines[idx]
            if re.match(r"^\s*›(?:\s|\xa0|$)", ln):
                prompt_idx = idx
                break

        if prompt_idx is None:
            return (
                False,
                False,
                False,
                "prompt_not_detected",
                "未在 Codex 终端识别到空闲输入提示符 (›)，当前不可确认安全输入",
            )

        raw_ansi_line = ansi_lines[prompt_idx] if prompt_idx < len(ansi_lines) else ""
        plain_prompt = plain_lines[prompt_idx]
        after_prompt = re.sub(r"^\s*›[\s\xa0]?", "", plain_prompt)
        if not after_prompt.strip():
            return True, False, False, "ready", "已核验：Codex 原终端空闲且输入框为空，可安全发送"

        # 检查是否纯 dim placeholder 且光标位于起始位 (cursor_x <= 2)
        m_pos = raw_ansi_line.find("›")
        after_ansi = raw_ansi_line[m_pos + 1 :] if m_pos >= 0 else raw_ansi_line
        first_dim = DIM_ANSI_RE.search(after_ansi)
        if first_dim and cursor_x <= 2:
            typed_prefix = strip_ansi(after_ansi[: first_dim.start()]).replace("\xa0", "").strip()
            if not typed_prefix:
                # 同时确认提示符下一行不是多行草稿（Codex 状态行通常含 `·` 或 `/` 或缩进模型名）
                next_idx = prompt_idx + 1
                if next_idx < len(plain_lines):
                    nxt = plain_lines[next_idx].strip()
                    if nxt and "·" not in nxt and "context" not in nxt.lower() and not nxt.startswith("?"):
                        # 如果下一行看起来是常规续行文本而非状态栏，保守拒绝
                        if not re.search(r"(?:gpt-|o[134]|default|sandbox|approval|/\S)", nxt, re.I):
                            return (
                                False,
                                True,
                                False,
                                "uncommitted_draft",
                                "原 Codex 终端存在疑似多行草稿，已保守禁止自动发送",
                            )
                return True, False, False, "ready", "已核验：Codex 原终端空闲且无未提交草稿，可安全发送"

        return (
            False,
            True,
            False,
            "uncommitted_draft",
            "原 Codex 终端存在未提交的输入草稿，为避免内容混杂已禁止自动发送",
        )

    if provider == Provider.AGY.value:
        # 实测 Antigravity CLI 1.6.2：输入框位于底部两条 ──── 横线之间，提示符为 `>`（\x1b[94m>\x1b[39m）
        prompt_idx = None
        for idx in range(non_empty_idx[-1], tail_start - 1, -1):
            ln = plain_lines[idx]
            if re.match(r"^\s*>(?:\s|\xa0|$)", ln):
                prompt_idx = idx
                break

        if prompt_idx is None:
            return (
                False,
                False,
                False,
                "prompt_not_detected",
                "未在 Agy 终端识别到空闲输入提示符 (>)，当前不可确认安全输入",
            )

        # 检查提示符下方至下一条分隔横线之间是否有多行续行草稿
        for next_idx in range(prompt_idx + 1, min(len(plain_lines), prompt_idx + 6)):
            nln = plain_lines[next_idx]
            if HLINE_RE.match(nln):
                break
            if nln.strip() and not nln.strip().startswith("●"):
                return (
                    False,
                    True,
                    False,
                    "uncommitted_draft",
                    "原 Agy 终端输入框中存在多行未提交草稿，已禁止自动发送",
                )

        raw_ansi_line = ansi_lines[prompt_idx] if prompt_idx < len(ansi_lines) else ""
        plain_prompt = plain_lines[prompt_idx]
        after_prompt = re.sub(r"^\s*>[\s\xa0]?", "", plain_prompt)
        if not after_prompt.strip():
            return True, False, False, "ready", "已核验：Agy 原终端空闲且输入框为空，可安全发送"

        # 兼容可能渲染的 dim placeholder（cursor_x <= 2 且 `>` 后到 dim 前无非空键入字符）
        m_pos = raw_ansi_line.find(">")
        after_ansi = raw_ansi_line[m_pos + 1 :] if m_pos >= 0 else raw_ansi_line
        first_dim = DIM_ANSI_RE.search(after_ansi)
        if first_dim and cursor_x <= 2:
            typed_prefix = strip_ansi(after_ansi[: first_dim.start()]).replace("\xa0", "").strip()
            if not typed_prefix:
                return True, False, False, "ready", "已核验：Agy 原终端空闲且无未提交草稿，可安全发送"

        return (
            False,
            True,
            False,
            "uncommitted_draft",
            "原 Agy 终端存在未提交的输入草稿，为避免内容混杂已禁止自动发送",
        )

    return False, False, False, "unsupported_provider", f"不支持的 Provider: {provider}"


class SessionSender:
    """带全链路安全校验、幂等防重与真实日志回执确认的原会话双向通信服务。"""

    def __init__(
        self,
        service: "CCDashService",
        *,
        confirm_timeout_ms: Optional[int] = None,
        stable_check_ms: Optional[int] = None,
    ):
        self.service = service
        self.confirm_timeout_ms = (
            confirm_timeout_ms
            if confirm_timeout_ms is not None
            else int(os.environ.get("CCDASH_SEND_CONFIRM_TIMEOUT_MS", "15000"))
        )
        self.stable_check_ms = (
            stable_check_ms
            if stable_check_ms is not None
            else int(os.environ.get("CCDASH_SEND_STABLE_CHECK_MS", "120"))
        )
        self._locks_guard = threading.Lock()
        self._session_locks: dict[tuple[str, str], threading.Lock] = {}

    def _get_lock(self, provider: str, session_id: str) -> threading.Lock:
        key = (provider, session_id)
        with self._locks_guard:
            lock = self._session_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._session_locks[key] = lock
            return lock

    def inspect_send_capability(
        self,
        session: Optional[Session],
        *,
        live_verify: bool = True,
    ) -> SendCapability:
        """独立判定当前会话是否可安全接收 Web 投递消息，并返回逐项核验结果与明确中文原因。"""
        checks = SendChecks()

        if session is None:
            return SendCapability(False, "not_found", "未找到目标会话", checks)
        if session.is_unlinked:
            return SendCapability(
                False,
                "unlinked",
                "目标进程尚处于待关联状态（未核验完整 Session ID），禁止发送",
                checks,
            )
        if not session.is_online or session.status == RuntimeStatus.CLOSED or session.runtime is None:
            return SendCapability(
                False,
                "session_closed",
                "历史已关闭会话（原进程未运行），禁止 resume 或新建副本，仅支持阅读与复制",
                checks,
            )
        if not session.can_jump or not session.terminal.can_jump or not session.terminal.tmux_pane:
            return SendCapability(
                False,
                "not_managed_tmux",
                session.jump_reason or "会话不在专用托管 tmux 中（只读终端），无法安全投递，请复制指令到原终端",
                checks,
            )

        # 完整核验 socket / pane / tty / pid / proc_start
        expected_socket = session.terminal.tmux_socket
        expected_pane = session.terminal.tmux_pane
        expected_sess = session.terminal.tmux_session
        expected_tty = session.terminal.pane_tty
        if expected_socket and expected_socket != self.service.tmux.socket:
            return SendCapability(
                False,
                "socket_mismatch",
                f"目标位于不同 tmux socket ({expected_socket} != {self.service.tmux.socket})，拒绝跨实例发送",
                checks,
            )

        if live_verify:
            live_proc = self.service.verify_live_process(session.runtime.pid, session.runtime.proc_start)
            if live_proc is None:
                return SendCapability(
                    False,
                    "process_exited",
                    f"目标进程 PID={session.runtime.pid} 已退出或 procStart 已变化（防 PID 复用），禁止发送",
                    checks,
                )
            if live_proc.tty and expected_tty and live_proc.tty != expected_tty:
                return SendCapability(
                    False,
                    "tty_mismatch",
                    f"目标进程 TTY ({live_proc.tty}) 与 tmux pane TTY ({expected_tty}) 不一致，拒绝发送",
                    checks,
                )
            panes = {p.pane_id: p for p in self.service.tmux.list_panes()}
            pinfo = panes.get(expected_pane)
            if pinfo is None or pinfo.session_name != expected_sess or pinfo.pane_tty != expected_tty:
                return SendCapability(
                    False,
                    "pane_mismatch",
                    f"目标 tmux pane {expected_pane} 已变更或消失，拒绝发送",
                    checks,
                )

        checks.session_located = True

        # 运行状态先判定：工作/等待/未知一律禁止自动发送
        if session.status == RuntimeStatus.WORKING:
            return SendCapability(
                False,
                "agent_working",
                "Agent 正在执行当前任务，请等待本轮完成后再发送（可先起草或复制）",
                checks,
            )
        if session.status == RuntimeStatus.WAITING:
            checks.has_interactive_prompt = True
            return SendCapability(
                False,
                "agent_waiting",
                f"Agent 正在等待人工确认或审批（{session.status_reason}），请直接在原终端处理",
                checks,
            )
        if session.status != RuntimeStatus.IDLE:
            return SendCapability(
                False,
                "status_unknown",
                f"运行状态不可确认（{session.status_reason or session.status.value}），禁止自动发送",
                checks,
            )

        # 检查是否已有在途发送（防止连续未确认时再次覆盖输入）
        inflight = self.service.db.has_inflight_dispatch(session.provider, session.session_id)
        if inflight is not None:
            return SendCapability(
                False,
                "dispatch_inflight",
                "已有消息正在投递或等待原会话确认接收，请稍候（禁止重复提交）",
                checks,
            )

        # 实时采集 tmux pane 画面与标志，独立检测交互态、提示符就绪与未提交草稿
        capture_fn = getattr(self.service.tmux, "capture_pane", None)
        flags_fn = getattr(self.service.tmux, "get_pane_runtime_flags", None)
        if capture_fn is None or flags_fn is None:
            return SendCapability(
                False,
                "pane_inspection_unavailable",
                "当前 tmux 控制器不支持画面核验，降级为只读复制",
                checks,
            )

        flags = flags_fn(expected_pane)
        ansi_screen = capture_fn(expected_pane, include_ansi=True, lines=40)
        input_ready, has_draft, has_interactive, code, reason = analyze_pane_screen(
            session.provider, ansi_screen, flags
        )
        checks.input_ready = input_ready
        checks.has_uncommitted_draft = has_draft
        checks.has_interactive_prompt = has_interactive

        if not input_ready or has_draft or has_interactive:
            return SendCapability(False, code, reason, checks)

        return SendCapability(
            True,
            "ready",
            reason,
            checks,
            transport="tmux_bracketed_paste",
        )

    def send_message(
        self,
        *,
        provider: str,
        session_id: str,
        text: str,
        client_request_id: str,
    ) -> tuple[dict[str, Any], int]:
        """向经过全链路校验的原始托管会话投递用户指令。返回 (response_dict, http_status)。"""
        req_id = (client_request_id or "").strip()
        if not req_id or len(req_id) > 128:
            return {"ok": False, "code": "missing_request_id", "detail": "缺少合法的防重 client_request_id"}, 400

        raw_text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
        if not raw_text.strip():
            return {"ok": False, "code": "empty_text", "detail": "发送内容不能为空"}, 400
        if len(raw_text) > MAX_SEND_CHARS:
            return {
                "ok": False,
                "code": "text_too_long",
                "detail": f"消息长度超过上限 ({MAX_SEND_CHARS} 字符)，请精简或复制至原终端",
            }, 400

        lock = self._get_lock(provider, session_id)
        with lock:
            # 1. 严格幂等防重：相同 client_request_id 直接返回已有记录，绝不重复向 tmux 投递
            existing = self.service.db.get_dispatch_by_client_request_id(req_id)
            if existing is not None:
                if existing["provider"] != provider or existing["session_id"] != session_id:
                    return {
                        "ok": False,
                        "code": "request_id_conflict",
                        "detail": "client_request_id 已被其他会话占用",
                    }, 409
                return {"ok": True, "idempotent": True, "dispatch": existing}, 200

            # 2. 先推进历史在途回执状态（避免已超时的记录永久阻塞）
            cur_msgs, meta = self.service.get_messages(provider, session_id, limit=120)
            self.reconcile_dispatches(provider, session_id, cur_msgs, str(meta.get("status") or ""))

            # 3. 实时刷新并按完整 (provider, session_id) 唯一定位
            sessions = self.service.refresh(full_history=False)
            matches = [s for s in sessions if s.provider == provider and s.session_id == session_id]
            if len(matches) != 1:
                return {
                    "ok": False,
                    "code": "session_ambiguous_or_missing",
                    "detail": f"无法唯一锁定目标会话（命中 {len(matches)} 条），禁止发送",
                }, 409
            target = matches[0]

            # 4. 完整五重安全校验
            cap = self.inspect_send_capability(target, live_verify=True)
            if not cap.can_send:
                status_code = 409 if cap.code in ("dispatch_inflight", "uncommitted_draft", "agent_working", "agent_waiting") else 422
                return {
                    "ok": False,
                    "code": cap.code,
                    "detail": cap.reason,
                    "send_capability": cap.to_dict(),
                }, status_code

            pane_id = target.terminal.tmux_pane
            assert pane_id is not None and target.runtime is not None

            # 5. 双采样防并发冲突（防止 VS Code / 另一个终端正在实时输入时撞车）
            if self.stable_check_ms > 0:
                snap1 = self.service.tmux.capture_pane(pane_id, include_ansi=True, lines=20)
                flags1 = self.service.tmux.get_pane_runtime_flags(pane_id)
                time.sleep(self.stable_check_ms / 1000.0)
                snap2 = self.service.tmux.capture_pane(pane_id, include_ansi=True, lines=20)
                flags2 = self.service.tmux.get_pane_runtime_flags(pane_id)
                if snap1 != snap2 or (flags1 and flags2 and (flags1.get("cursor_x") != flags2.get("cursor_x") or flags1.get("cursor_y") != flags2.get("cursor_y"))):
                    return {
                        "ok": False,
                        "code": "concurrent_terminal_activity",
                        "detail": "检测到原终端正在输入或画面变化（可能有人在 VS Code/SSH 中同时操作），已取消发送以防冲突",
                    }, 409

            # 6. 记录发送前真实消息水位快照
            pre_msgs, _ = self.service.get_messages(provider, session_id, limit=200)
            pre_user_ord = max((m.ordinal for m in pre_msgs if m.role == "user" and m.is_real_user_input), default=0)
            pre_asst_ord = max((m.ordinal for m in pre_msgs if m.role == "assistant"), default=0)

            now_ms = int(time.time() * 1000)
            dispatch_id = f"dsp-{uuid.uuid4().hex[:16]}"
            norm_text = normalize_for_match(raw_text)
            preview = norm_text.replace("\n", " ")[:96]
            text_hash = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()[:16]

            rec = {
                "dispatch_id": dispatch_id,
                "client_request_id": req_id,
                "provider": provider,
                "session_id": session_id,
                "text_preview": preview,
                "text_hash": text_hash,
                "normalized_text": norm_text[:2000],
                "status": "submitting",
                "status_detail": "正在向已核验的原始终端投递指令…",
                "target_socket": self.service.tmux.socket,
                "target_pane": pane_id,
                "target_pid": target.runtime.pid,
                "target_proc_start": target.runtime.proc_start,
                "pre_user_ordinal": pre_user_ord,
                "pre_asst_ordinal": pre_asst_ord,
                "created_at_ms": now_ms,
                "delivered_at_ms": 0,
                "confirmed_at_ms": 0,
                "updated_at_ms": now_ms,
            }
            self.service.db.insert_dispatch(rec)

            # 7. 投递前最后一次实时核验目标进程仍存活且未复用
            if self.service.verify_live_process(target.runtime.pid, target.runtime.proc_start) is None:
                failed = self.service.db.update_dispatch(
                    dispatch_id,
                    status="failed",
                    status_detail=f"发送中止：投递瞬间目标进程 PID={target.runtime.pid} 已退出",
                    updated_at_ms=int(time.time() * 1000),
                )
                return {"ok": False, "code": "process_exited_during_send", "detail": failed["status_detail"], "dispatch": failed}, 409

            # 8. 执行 tmux 命名 buffer bracketed paste + Enter 提交
            buf_name = f"ccdash-{dispatch_id}"
            ok_paste, err_paste = self.service.tmux.paste_text_to_pane(pane_id, raw_text, buf_name)
            if not ok_paste:
                failed = self.service.db.update_dispatch(
                    dispatch_id,
                    status="failed",
                    status_detail=f"终端粘贴投递失败：{err_paste}",
                    updated_at_ms=int(time.time() * 1000),
                )
                return {"ok": False, "code": "tmux_paste_failed", "detail": failed["status_detail"], "dispatch": failed}, 500

            # 粘贴后短暂停顿，让 TUI 完成 paste 缓冲解析；若为 Codex 且文本含 $ 触发了技能补全浮层，先发 Esc 关闭浮层
            time.sleep(0.12)
            if provider == Provider.CODEX.value and "$" in raw_text:
                post_screen = self.service.tmux.capture_pane(pane_id, include_ansi=False, lines=20) or ""
                if CODEX_AUTOCOMPLETE_RE.search(post_screen):
                    self.service.tmux.send_key_to_pane(pane_id, "Escape")
                    time.sleep(0.08)

            # 再次核验进程在按 Enter 前仍存活
            if self.service.verify_live_process(target.runtime.pid, target.runtime.proc_start) is None:
                failed = self.service.db.update_dispatch(
                    dispatch_id,
                    status="failed",
                    status_detail=f"提交中止：粘贴后目标进程 PID={target.runtime.pid} 已退出，未执行回车提交",
                    updated_at_ms=int(time.time() * 1000),
                )
                return {"ok": False, "code": "process_exited_before_enter", "detail": failed["status_detail"], "dispatch": failed}, 409

            ok_enter, err_enter = self.service.tmux.send_key_to_pane(pane_id, "Enter")
            if not ok_enter:
                failed = self.service.db.update_dispatch(
                    dispatch_id,
                    status="failed",
                    status_detail=f"终端回车提交失败：{err_enter}",
                    updated_at_ms=int(time.time() * 1000),
                )
                return {"ok": False, "code": "tmux_enter_failed", "detail": failed["status_detail"], "dispatch": failed}, 500

            # 注意：tmux 命令返回成功仅代表“已投递”，绝不视为 Agent 已确认接收！
            delivered_ms = int(time.time() * 1000)
            updated = self.service.db.update_dispatch(
                dispatch_id,
                status="delivered",
                status_detail="已投递到原始终端，等待原始会话日志确认 Agent 接收…",
                delivered_at_ms=delivered_ms,
                updated_at_ms=delivered_ms,
            )
            return {"ok": True, "idempotent": False, "dispatch": updated}, 200

    def reconcile_dispatches(
        self,
        provider: str,
        session_id: str,
        messages: list[Message],
        live_status: str = "",
        *,
        now_ms: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """基于原始会话真实新增消息与运行状态，推进该会话的回执状态机。

        状态流转：
        submitting -> delivered -> confirmed_received -> working -> completed
                                -> timeout_unknown（超时未确认，禁止自动重发）
        """
        ts_now = now_ms if now_ms is not None else int(time.time() * 1000)
        rows = self.service.db.list_session_dispatches(provider, session_id, limit=12)
        if not rows:
            return []

        user_msgs = [m for m in messages if m.role == "user" and m.is_real_user_input]
        asst_msgs = [m for m in messages if m.role == "assistant"]
        out: list[dict[str, Any]] = []

        for r in rows:
            st = r["status"]
            dispatch_id = r["dispatch_id"]

            if st in ("completed", "failed"):
                out.append(r)
                continue

            # 1. delivered / timeout_unknown -> 检查原始会话是否出现匹配的新增真实用户消息
            if st in ("delivered", "timeout_unknown"):
                pre_u_ord = int(r.get("pre_user_ordinal") or 0)
                sent_norm = r.get("normalized_text") or ""
                matched_user: Optional[Message] = None
                for um in user_msgs:
                    if um.ordinal > pre_u_ord and _match_sent_text(sent_norm, um.text):
                        matched_user = um
                        break

                if matched_user is not None:
                    # 真正观测到 Agent 原始会话写入了对应用户消息 -> confirmed_received
                    # 同时检查是否已经进入 working 或已经有后续完成回复
                    next_st = "confirmed_received"
                    next_detail = f"已确认接收（关联原始用户消息 {matched_user.message_id}）"
                    comp_asst = next(
                        (
                            am
                            for am in reversed(asst_msgs)
                            if am.ordinal > matched_user.ordinal and am.is_complete
                        ),
                        None,
                    )
                    comp_id = None
                    if comp_asst is not None and live_status != RuntimeStatus.WORKING.value:
                        next_st = "completed"
                        comp_id = comp_asst.message_id
                        next_detail = "已完成本轮回复"
                    elif live_status == RuntimeStatus.WORKING.value:
                        next_st = "working"
                        next_detail = "已确认接收，Agent 正在工作中…"
                    elif live_status == RuntimeStatus.WAITING.value:
                        next_st = "working"
                        next_detail = "已确认接收，Agent 正在等待审批/人工确认"

                    # 用户已真实提交新消息，自动将此前旧的已完成助手回复推进为已读
                    prev_comp = next(
                        (am for am in reversed(asst_msgs) if am.ordinal < matched_user.ordinal and am.is_complete),
                        None,
                    )
                    if prev_comp is not None:
                        self.service.read_state_mgr.mark_read_up_to(
                            provider,
                            session_id,
                            message_id=prev_comp.message_id,
                            timestamp_ms=prev_comp.timestamp_ms,
                            ordinal=prev_comp.ordinal,
                            source="web:send_confirmed",
                        )

                    updated = self.service.db.update_dispatch(
                        dispatch_id,
                        status=next_st,
                        status_detail=next_detail,
                        confirmed_user_msg_id=matched_user.message_id,
                        confirmed_user_ordinal=matched_user.ordinal,
                        completed_asst_msg_id=comp_id,
                        confirmed_at_ms=ts_now,
                        updated_at_ms=ts_now,
                    )
                    out.append(updated or r)
                    continue

                # 尚未观测到匹配的新增用户消息：检查是否超过确认超时窗口
                delivered_at = int(r.get("delivered_at_ms") or r.get("created_at_ms") or 0)
                if st == "delivered" and delivered_at > 0 and (ts_now - delivered_at) >= self.confirm_timeout_ms:
                    updated = self.service.db.update_dispatch(
                        dispatch_id,
                        status="timeout_unknown",
                        status_detail=(
                            f"接收状态未知：已投递超过 {self.confirm_timeout_ms // 1000} 秒未在原始会话日志观测到确认，"
                            "请前往原终端核对（系统不会自动重发）"
                        ),
                        updated_at_ms=ts_now,
                    )
                    out.append(updated or r)
                    continue

                out.append(r)
                continue

            # 2. confirmed_received / working -> 检查是否进入工作中或已完成本轮回复
            if st in ("confirmed_received", "working"):
                conf_ord = int(r.get("confirmed_user_ordinal") or r.get("pre_user_ordinal") or 0)
                comp_asst = next(
                    (am for am in reversed(asst_msgs) if am.ordinal > conf_ord and am.is_complete),
                    None,
                )
                if comp_asst is not None and live_status != RuntimeStatus.WORKING.value:
                    updated = self.service.db.update_dispatch(
                        dispatch_id,
                        status="completed",
                        status_detail="已完成本轮回复",
                        completed_asst_msg_id=comp_asst.message_id,
                        updated_at_ms=ts_now,
                    )
                    out.append(updated or r)
                elif st == "confirmed_received" and live_status in (
                    RuntimeStatus.WORKING.value,
                    RuntimeStatus.WAITING.value,
                ):
                    detail = (
                        "Agent 正在等待审批/人工确认"
                        if live_status == RuntimeStatus.WAITING.value
                        else "Agent 正在工作中…"
                    )
                    updated = self.service.db.update_dispatch(
                        dispatch_id,
                        status="working",
                        status_detail=detail,
                        updated_at_ms=ts_now,
                    )
                    out.append(updated or r)
                else:
                    out.append(r)
                continue

            out.append(r)

        return out
