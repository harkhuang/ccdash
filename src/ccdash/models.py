"""CCDash 统一领域数据模型。

明确区分：
1. Provider / Project / Session / RuntimeInstance / Message / Turn / TokenUsage / ReadState / TerminalBinding
2. 三个独立状态维度：运行状态 (RuntimeStatus)、消息状态 (is_unread)、操作能力 (can_jump / jump_reason)
3. 三种独立能力：can_discover、can_read、can_jump
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional


class Provider(str, Enum):
    CLAUDE = "claude"
    CODEX = "codex"
    SHELL = "shell"


class RuntimeStatus(str, Enum):
    WORKING = "working"      # 工作（绿色）
    WAITING = "waiting"      # 等待人工介入/权限审批（亮黄色）
    IDLE = "idle"            # 空闲（蓝色）
    CLOSED = "closed"        # 已关闭（灰色）
    UNKNOWN = "unknown"      # 未知（明确原因）


STATUS_LABELS_ZH: dict[RuntimeStatus, str] = {
    RuntimeStatus.WORKING: "工作",
    RuntimeStatus.WAITING: "等待",
    RuntimeStatus.IDLE: "空闲",
    RuntimeStatus.CLOSED: "关闭",
    RuntimeStatus.UNKNOWN: "未知",
}


@dataclass
class TokenUsage:
    """统一 Token 消耗结构。None 表示该字段数据源不可用，禁止将未知当作 0。"""

    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    context_tokens: Optional[int] = None
    context_window: Optional[int] = None
    context_peak_tokens: Optional[int] = None
    requests: int = 0
    model: Optional[str] = None
    accounting_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TokenEvent:
    """单次去重后的模型请求用量记录，用于小时/日/周趋势及 5 分钟消耗计算。"""

    provider: str
    session_id: str
    event_id: str          # Claude: message.id / requestRef; Codex: response_id / ordinal
    timestamp_ms: int
    model: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    context_tokens: Optional[int] = None
    context_window: Optional[int] = None
    project_key: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ToolCallSummary:
    name: str
    summary: str = ""
    file_path: Optional[str] = None
    timestamp_ms: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Message:
    """面向用户阅读的清洗后消息项。"""

    message_id: str
    provider: str
    session_id: str
    role: str              # "user" | "assistant" | "system_notice"
    text: str
    timestamp_ms: int
    ordinal: int = 0
    is_complete: bool = True
    is_real_user_input: bool = False
    model: Optional[str] = None
    tool_calls: list[ToolCallSummary] = field(default_factory=list)
    phase: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["tool_calls"] = [tc.to_dict() for tc in self.tool_calls]
        return d


@dataclass
class Turn:
    """一轮对话（用户输入 -> 助手回复完成）。"""

    turn_id: str
    session_id: str
    provider: str
    started_at_ms: int
    completed_at_ms: Optional[int] = None
    user_message_id: Optional[str] = None
    final_assistant_message_id: Optional[str] = None
    status: str = "completed"  # running | waiting | completed | aborted
    token_usage: Optional[TokenUsage] = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if self.token_usage:
            d["token_usage"] = self.token_usage.to_dict()
        return d


@dataclass
class TerminalBinding:
    """精确终端绑定信息，所有字段经实时核验后才允许跳转。"""

    can_jump: bool = False
    reason: str = "未检测到可安全进入的 tmux 托管终端"
    tmux_socket: Optional[str] = None
    tmux_session: Optional[str] = None
    tmux_window: Optional[str] = None
    tmux_pane: Optional[str] = None
    pane_tty: Optional[str] = None
    pane_pid: Optional[int] = None
    managed: bool = False
    source_kind: str = "unmanaged"  # managed_tmux | direct_tmux | non_tmux | exited | unknown
    attached_clients: int = 0
    cli_clients: int = 0
    web_clients: int = 0
    peers: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RuntimeInstance:
    """操作系统上检测到的活跃 AI 运行实例。"""

    provider: str
    pid: int
    ppid: int
    proc_start: str                # /proc/<pid>/stat field 22 (jiffies since boot)
    tty: Optional[str]             # e.g. /dev/pts/1 or None
    cwd: Optional[str]
    cmdline: str
    session_id: Optional[str] = None
    association_state: str = "unlinked"  # verified | binding | unlinked | conflict
    association_reason: str = ""
    status: RuntimeStatus = RuntimeStatus.UNKNOWN
    status_reason: str = ""
    status_updated_at_ms: Optional[int] = None
    started_at_ms: Optional[int] = None
    terminal: TerminalBinding = field(default_factory=TerminalBinding)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        d["terminal"] = self.terminal.to_dict()
        return d


@dataclass
class ReadState:
    """持久化单调已读水位。"""

    provider: str
    session_id: str
    read_message_id: Optional[str] = None
    read_timestamp_ms: int = 0
    read_ordinal: int = 0
    updated_at_ms: int = 0
    updated_by: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Session:
    """统一会话实体（聚合日志发现、运行实例、终端绑定、用量与已读状态）。"""

    provider: str
    session_id: str                # 完整 Session ID / Thread ID；待关联进程为 unlinked:<provider>:<pid>:<proc_start>
    project_key: str               # 规范化工程路径
    project_name: str
    cwd: str
    git_branch: Optional[str] = None
    title: str = ""
    latest_summary: str = ""
    model: Optional[str] = None
    source_path: Optional[str] = None   # 主 JSONL 路径（若存在）
    history_backend: str = "jsonl"      # jsonl | codex_sqlite | none

    # 三种独立能力
    can_discover: bool = True
    can_read: bool = False
    read_reason: str = ""
    can_jump: bool = False
    jump_reason: str = "非托管或未在专用 tmux 中运行"
    can_takeover: bool = False
    takeover_reason: str = ""
    takeover_requires_strong_confirm: bool = False

    # 三种独立状态维度
    status: RuntimeStatus = RuntimeStatus.CLOSED
    status_reason: str = "进程未运行"
    is_online: bool = False
    is_unlinked: bool = False

    # 消息与未读
    is_unread: bool = False
    unread_count: int = 0
    latest_completed_msg_id: Optional[str] = None
    latest_completed_msg_ts_ms: int = 0
    latest_completed_msg_ordinal: int = 0
    latest_real_user_ts_ms: int = 0
    message_count: int = 0
    read_state: Optional[ReadState] = None

    # 时间与活动
    created_at_ms: int = 0
    last_activity_ms: int = 0
    has_today_activity: bool = False
    started_today: bool = False

    # 统计与诊断
    usage: TokenUsage = field(default_factory=TokenUsage)
    today_usage: TokenUsage = field(default_factory=TokenUsage)
    recent_5m_tokens: int = 0
    runtime: Optional[RuntimeInstance] = None
    terminal: TerminalBinding = field(default_factory=TerminalBinding)
    tool_stats: dict[str, int] = field(default_factory=dict)
    file_reads: dict[str, int] = field(default_factory=dict)
    anomalies: list[str] = field(default_factory=list)
    needs_attention_reason: str = ""
    what_happened_while_away: str = ""

    @property
    def stable_key(self) -> str:
        return f"{self.provider}:{self.session_id}"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        d["status_label"] = STATUS_LABELS_ZH.get(self.status, "未知")
        d["stable_key"] = self.stable_key
        d["usage"] = self.usage.to_dict()
        d["today_usage"] = self.today_usage.to_dict()
        d["terminal"] = self.terminal.to_dict()
        if self.runtime:
            d["runtime"] = self.runtime.to_dict()
        if self.read_state:
            d["read_state"] = self.read_state.to_dict()
        return d


@dataclass
class Project:
    """按工程根目录聚合的视图。"""

    project_key: str
    name: str
    cwd: str
    git_branch: Optional[str] = None
    total_sessions: int = 0
    online_sessions: int = 0
    claude_sessions: int = 0
    codex_sessions: int = 0
    shell_sessions: int = 0
    working_count: int = 0
    waiting_count: int = 0
    unread_count: int = 0
    today_tokens: int = 0
    total_tokens: int = 0
    recent_5m_tokens: int = 0
    token_share_pct: float = 0.0
    last_activity_ms: int = 0
    session_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class JumpResult:
    ok: bool
    provider: str
    session_id: str
    source_client: str
    target_session: Optional[str] = None
    target_pane: Optional[str] = None
    actual_session: Optional[str] = None
    actual_pane: Optional[str] = None
    reason: str = ""
    marked_read_msg_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
