"""Provider 适配器基类与公共工具（ANSI 清理、时间戳解析、路径规范化、增量 JSONL 读取）。"""

from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..core.proc_scan import ProcInfo
from ..db import CCDashDB
from ..models import Message, RuntimeInstance, TokenEvent, TokenUsage

ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])"
)
CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_terminal_control(text: str) -> str:
    """移除终端控制序列与不可见控制字符，保留换行和制表符。"""
    if not text:
        return ""
    cleaned = ANSI_ESCAPE_RE.sub("", text)
    cleaned = CTRL_CHARS_RE.sub("", cleaned)
    return cleaned


def parse_timestamp_ms(value: Any, fallback_ms: int = 0) -> int:
    """将 ISO8601 字符串或秒/毫秒数字统一为 epoch 毫秒。"""
    if value is None:
        return fallback_ms
    if isinstance(value, (int, float)):
        v = float(value)
        if v <= 0:
            return fallback_ms
        # 1e11 约等于 1973 年毫秒，小于它视为秒
        return int(v * 1000) if v < 1e11 else int(v)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return fallback_ms
        if s.isdigit():
            v = int(s)
            return v * 1000 if v < 1e11 else v
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except Exception:
            return fallback_ms
    return fallback_ms


def normalize_project_key(cwd: Optional[str]) -> tuple[str, str]:
    """将工作目录规范化为 (project_key, project_name)。"""
    if not cwd or not cwd.strip():
        return ("unknown", "unknown")
    clean = os.path.normpath(cwd.strip())
    name = os.path.basename(clean.rstrip("/\\")) or clean
    return (clean, name)


def summarize_text(text: str, max_len: int = 96) -> str:
    """将多行文本压缩为单行摘要。"""
    s = " ".join(strip_terminal_control(text).split())
    if len(s) <= max_len:
        return s
    return s[: max_len - 1] + "…"


def read_jsonl_incremental(
    path: Path,
    start_offset: int = 0,
) -> tuple[list[bytes], int, int, int]:
    """从 start_offset 起仅读取以 \\n 结尾的完整 JSONL 行，避免半行截断。

    返回 (complete_lines_bytes, new_offset, file_size, inode)。
    """
    st = path.stat()
    file_size = st.st_size
    inode = getattr(st, "st_ino", 0)
    if start_offset > file_size:
        start_offset = 0

    lines: list[bytes] = []
    new_offset = start_offset
    with path.open("rb") as f:
        f.seek(start_offset)
        while True:
            chunk = f.readline()
            if not chunk:
                break
            if not chunk.endswith(b"\n"):
                # 半行尚未落盘完成，不推进偏移，等待下次轮询
                break
            new_offset += len(chunk)
            stripped = chunk.strip()
            if stripped:
                lines.append(stripped)
    return lines, new_offset, file_size, inode


@dataclass
class ParsedSessionData:
    provider: str
    session_id: str
    cwd: str
    source_path: Optional[str] = None
    history_backend: str = "jsonl"
    git_branch: Optional[str] = None
    title: str = ""
    latest_summary: str = ""
    model: Optional[str] = None
    created_at_ms: int = 0
    last_activity_ms: int = 0
    latest_completed_msg_id: Optional[str] = None
    latest_completed_msg_ts_ms: int = 0
    latest_completed_msg_ordinal: int = 0
    latest_real_user_ts_ms: int = 0
    message_count: int = 0
    inferred_live_status: Optional[str] = None  # working | waiting | idle | None
    inferred_live_reason: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    token_events: list[TokenEvent] = field(default_factory=list)
    tool_stats: dict[str, int] = field(default_factory=dict)
    file_reads: dict[str, int] = field(default_factory=dict)
    anomalies: list[str] = field(default_factory=list)
    can_read: bool = False
    read_reason: str = ""


class ProviderAdapter(ABC):
    provider_name: str

    @abstractmethod
    def discover_runtime_instances(self, procs: list[ProcInfo]) -> list[RuntimeInstance]:
        """发现当前运行中的该 Provider 进程，并核验其 session_id 与状态。"""

    @abstractmethod
    def sync_sessions(
        self,
        db: CCDashDB,
        *,
        full_history: bool = True,
    ) -> dict[str, ParsedSessionData]:
        """增量同步该 Provider 的会话索引与 Token 事件，返回 session_id -> ParsedSessionData。"""

    @abstractmethod
    def load_messages(
        self,
        session_id: str,
        source_path: Optional[str] = None,
        *,
        limit: int = 200,
        before_ordinal: Optional[int] = None,
    ) -> tuple[list[Message], dict[str, Any]]:
        """读取指定会话的清洗后消息列表（仅读主日志或只读 SQLite，支持增量/尾部加载）。"""
