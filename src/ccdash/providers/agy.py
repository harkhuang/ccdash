"""Antigravity CLI (`agy`) Provider 适配器。

真实数据结构（经 Ubuntu 24.04 + Antigravity CLI 1.6.x 实测）：
1. 运行实例发现：
   - 扫描 /proc 中交互式 `agy` 进程（过滤 language_server / agy-keeper / mcp-server / 非交互子命令及僵尸进程）。
   - 身份核验：通过 /proc/<pid>/fd 持有打开的 ~/.gemini/antigravity-cli/presence/<conversation_id>.lock
     或 ~/.gemini/antigravity-cli/conversations/<conversation_id>.db 实现 OS 级精准关联；
     未打开锁文件时标为“待关联”，禁止按目录或时间猜测。
2. 实时日志与元数据：
   - 主对话日志：~/.gemini/antigravity-cli/brain/<conversation_id>/.system_generated/logs/transcript_full.jsonl
     （若不存在则回退至同目录 transcript.jsonl），支持 500ms 增量读取。
   - 元数据与运行状态索引：~/.gemini/antigravity-cli/conversation_summaries.db（只读连接 mode=ro），
     包含 workspace_uris、title、preview、status (CASCADE_RUN_STATUS_RUNNING / IDLE / WAITING*)、not_fully_idle 等。
   - 工作区补充：~/.gemini/antigravity-cli/history.jsonl（按 conversationId 补充 workspace）。
3. Token 用量口径（防重复累加）：
   - 读取 PLANNER_RESPONSE 记录，按 step_index 去重。
   - 实测 agy 中 input_tokens 为未命中缓存输入、cache_read_tokens 为缓存读取输入、output_tokens 为输出，
     因此 total = input_tokens + cache_read_tokens + output_tokens，context = input_tokens + cache_read_tokens。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlparse

from ..core.proc_scan import ProcInfo
from ..db import CCDashDB
from ..models import (
    Message,
    Provider,
    RuntimeInstance,
    RuntimeStatus,
    TokenEvent,
    TokenUsage,
    ToolCallSummary,
)
from .base import (
    ParsedSessionData,
    ProviderAdapter,
    normalize_project_key,
    parse_timestamp_ms,
    read_jsonl_incremental,
    strip_terminal_control,
    summarize_text,
)

AGY_PRESENCE_LOCK_RE = re.compile(r"presence[/\\]([A-Za-z0-9_-]{8,64})\.lock$")
AGY_CONV_DB_RE = re.compile(r"conversations[/\\]([A-Za-z0-9_-]{8,64})\.db$")
USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
AGY_META_TAG_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_INSTRUCTIONS)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_INSTRUCTIONS)>",
    re.S,
)

AGY_NON_INTERACTIVE_SUBCOMMANDS = {
    "acp",
    "agent",
    "agents",
    "changelog",
    "conversations",
    "help",
    "install",
    "login",
    "logout",
    "mcp",
    "mic-serve",
    "models",
    "plugin",
    "plugins",
    "remote-control",
    "server",
    "update",
    "usage",
}

AGY_NON_INTERACTIVE_FLAGS = {"-p", "--print", "--prompt", "--hub", "--help", "-h", "--version"}

FILE_READ_TOOLS = {
    "read_file",
    "edit_file",
    "write_file",
    "view_file",
    "view_file_outline",
    "find_by_name",
    "grep_search",
    "list_dir",
}

DEFAULT_CONTEXT_WINDOW = 1_000_000


def _is_agy_interactive_process(proc: ProcInfo) -> bool:
    if not proc.argv:
        return False
    low = proc.cmdline.lower()
    if (
        "ccdash" in low
        or "agy-keeper" in low
        or "language_server" in low
        or "mcp-server" in low
        or "sidecar" in low
    ):
        return False

    exe = os.path.basename(proc.argv[0]).lower()
    if exe not in ("agy", "agy.exe"):
        return False

    # 排除非交互子命令与单次 print / hub 模式
    for arg in proc.argv[1:]:
        a = arg.strip().lower()
        if a in AGY_NON_INTERACTIVE_FLAGS:
            return False
        if not a.startswith("-") and a in AGY_NON_INTERACTIVE_SUBCOMMANDS:
            # 只有作为第一个位置子命令时才是子命令
            first_pos = next((x.lower() for x in proc.argv[1:] if not x.startswith("-")), "")
            if a == first_pos:
                return False
    return True


def _extract_conversation_id_from_fds(open_fds: list[str]) -> Optional[str]:
    for target in open_fds:
        m = AGY_PRESENCE_LOCK_RE.search(target)
        if m:
            return m.group(1)
    for target in open_fds:
        m = AGY_CONV_DB_RE.search(target)
        if m:
            return m.group(1)
    return None


def _extract_agy_user_text(raw_content: Any) -> str:
    """提取真实用户输入文本，剥离 <USER_REQUEST> 与附加元数据标签。"""
    if not isinstance(raw_content, str):
        return ""
    text = strip_terminal_control(raw_content).strip()
    if not text:
        return ""
    m = USER_REQUEST_RE.search(text)
    if m:
        return m.group(1).strip()
    cleaned = AGY_META_TAG_RE.sub("", text).strip()
    return cleaned


def _unquote_arg_value(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    s = val.strip()
    # agy transcript.jsonl 中 tool_calls.args 的字符串值有时自带双引号包裹
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded
        except Exception:
            return s[1:-1]
    return s


def _extract_agy_tool_calls(obj: dict[str, Any], ts_ms: int) -> list[ToolCallSummary]:
    raw_calls = obj.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    out: list[ToolCallSummary] = []
    for tc in raw_calls:
        if not isinstance(tc, dict):
            continue
        tname = str(tc.get("name") or "tool")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        fpath = ""
        for k in ("Path", "path", "file_path", "AbsolutePath", "TargetFile", "DirectoryPath", "SearchPath"):
            v = _unquote_arg_value(args.get(k))
            if v:
                fpath = v
                break
        summary = ""
        if fpath:
            summary = fpath
        else:
            for k in ("CommandLine", "command", "Query", "query", "toolSummary", "Description"):
                v = _unquote_arg_value(args.get(k))
                if v:
                    summary = summarize_text(v, 64)
                    break
        out.append(
            ToolCallSummary(
                name=tname,
                summary=summary,
                file_path=fpath or None,
                timestamp_ms=ts_ms or None,
            )
        )
    return out


def _parse_workspace_uris(raw_uris: Any) -> Optional[str]:
    if not raw_uris:
        return None
    uris: list[str] = []
    if isinstance(raw_uris, str):
        s = raw_uris.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                uris = [str(x) for x in parsed if x]
            elif isinstance(parsed, str):
                uris = [parsed]
        except Exception:
            uris = [s]
    elif isinstance(raw_uris, list):
        uris = [str(x) for x in raw_uris if x]

    for uri in uris:
        if uri.startswith("file://"):
            p = urlparse(uri)
            path_str = unquote(p.path or "")
            if path_str:
                return path_str
        elif uri.startswith("/"):
            return uri
    return None


def _map_agy_summary_status(raw_status: Optional[str], not_fully_idle: Any = 0) -> tuple[Optional[str], str]:
    s = str(raw_status or "").strip().upper()
    if "WAIT" in s or "APPROVAL" in s or "PERMISSION" in s or "INPUT" in s:
        return "waiting", f"Antigravity 状态为 {raw_status}（等待人工确认或输入）"
    if "RUNNING" in s or "BUSY" in s or "STREAMING" in s or bool(not_fully_idle):
        return "working", f"Antigravity 正在执行当前任务 ({raw_status or 'not_fully_idle'})"
    if "IDLE" in s or "DONE" in s or "COMPLETED" in s:
        return "idle", f"Antigravity 当前空闲 ({raw_status})"
    return None, ""


def _open_ro_sqlite(path: Path) -> Optional[sqlite3.Connection]:
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


class AgyProvider(ProviderAdapter):
    provider_name = Provider.AGY.value

    def __init__(self, agy_dir: Path):
        self.agy_dir = Path(agy_dir)
        self.brain_dir = self.agy_dir / "brain"
        self.presence_dir = self.agy_dir / "presence"
        self.conversations_dir = self.agy_dir / "conversations"
        self.summaries_db_path = self.agy_dir / "conversation_summaries.db"
        self.history_jsonl_path = self.agy_dir / "history.jsonl"
        self._mem_cache: dict[str, tuple[int, int, int, ParsedSessionData]] = {}
        self._summaries_cache_sig: Optional[tuple[int, int, int, int]] = None
        self._summaries_cache: dict[str, dict[str, Any]] = {}
        self._history_cache_sig: Optional[tuple[int, int]] = None
        self._history_workspace_map: dict[str, str] = {}

    def discover_runtime_instances(self, procs: list[ProcInfo]) -> list[RuntimeInstance]:
        agy_procs = [p for p in procs if _is_agy_interactive_process(p)]
        # 折叠同 TTY 的父子包装进程，保留实际叶子进程
        collapsed: list[ProcInfo] = []
        for p in agy_procs:
            children = [c for c in agy_procs if c.ppid == p.pid and c.tty == p.tty]
            if children:
                continue
            collapsed.append(p)

        by_pid = {p.pid: p for p in procs}
        instances: list[RuntimeInstance] = []
        for proc in collapsed:
            fds = list(proc.open_fds)
            parent = by_pid.get(proc.ppid)
            if parent and _is_agy_interactive_process(parent):
                fds.extend(parent.open_fds)

            conv_id = _extract_conversation_id_from_fds(fds)
            if conv_id:
                instances.append(
                    RuntimeInstance(
                        provider=self.provider_name,
                        pid=proc.pid,
                        ppid=proc.ppid,
                        proc_start=proc.proc_start,
                        tty=proc.tty,
                        cwd=proc.cwd,
                        cmdline=proc.cmdline,
                        session_id=conv_id,
                        association_state="verified",
                        association_reason=f"已通过 /proc/{proc.pid}/fd 持有的 antigravity-cli/presence/{conv_id}.lock 精确关联",
                        status=RuntimeStatus.IDLE,
                        status_reason="Agy 进程存活，待结合 conversation_summaries.db 与 transcript 细分状态",
                    )
                )
            else:
                instances.append(
                    RuntimeInstance(
                        provider=self.provider_name,
                        pid=proc.pid,
                        ppid=proc.ppid,
                        proc_start=proc.proc_start,
                        tty=proc.tty,
                        cwd=proc.cwd,
                        cmdline=proc.cmdline,
                        session_id=None,
                        association_state="unlinked",
                        association_reason="Agy 进程运行中，尚未打开 presence/*.lock 或 conversations/*.db（待关联）",
                        status=RuntimeStatus.UNKNOWN,
                        status_reason="待关联：尚无活跃会话锁文件（可能处于初始欢迎界面）",
                    )
                )
        return instances

    def _iter_transcript_files(self) -> list[tuple[str, Path]]:
        if not self.brain_dir.is_dir():
            return []
        out: list[tuple[str, Path]] = []
        try:
            entries = list(self.brain_dir.iterdir())
        except OSError:
            return []
        for d in entries:
            if not d.is_dir():
                continue
            logs_dir = d / ".system_generated" / "logs"
            if not logs_dir.is_dir():
                continue
            full_p = logs_dir / "transcript_full.jsonl"
            compact_p = logs_dir / "transcript.jsonl"
            if full_p.is_file():
                out.append((d.name, full_p))
            elif compact_p.is_file():
                out.append((d.name, compact_p))
        return out

    def _load_summaries_cached(self) -> dict[str, dict[str, Any]]:
        if not self.summaries_db_path.is_file():
            return {}
        try:
            st_main = self.summaries_db_path.stat()
            wal_path = Path(str(self.summaries_db_path) + "-wal")
            st_wal = wal_path.stat() if wal_path.is_file() else None
            sig = (
                st_main.st_mtime_ns,
                st_main.st_size,
                st_wal.st_mtime_ns if st_wal else 0,
                st_wal.st_size if st_wal else 0,
            )
        except OSError:
            return {}

        if self._summaries_cache_sig == sig:
            return self._summaries_cache

        conn = _open_ro_sqlite(self.summaries_db_path)
        if not conn:
            return {}
        try:
            rows = conn.execute(
                """
                SELECT conversation_id, title, preview, step_count, last_modified_time,
                       workspace_uris, status, parent_conversation_id, nesting_depth,
                       not_fully_idle, killed, last_user_input_time, app_data_dir
                FROM conversation_summaries
                """
            ).fetchall()
            mapping = {str(r["conversation_id"]): dict(r) for r in rows}
        except Exception:
            conn.close()
            return {}
        conn.close()
        self._summaries_cache_sig = sig
        self._summaries_cache = mapping
        return mapping

    def _load_history_workspaces_cached(self) -> dict[str, str]:
        if not self.history_jsonl_path.is_file():
            return {}
        try:
            st = self.history_jsonl_path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return {}
        if self._history_cache_sig == sig:
            return self._history_workspace_map

        mapping: dict[str, str] = {}
        try:
            with self.history_jsonl_path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    cid = obj.get("conversationId")
                    ws = obj.get("workspace")
                    if cid and ws:
                        mapping[str(cid)] = str(ws)
        except OSError:
            return {}
        self._history_cache_sig = sig
        self._history_workspace_map = mapping
        return mapping

    def get_live_status(self, session_id: str) -> tuple[Optional[str], str]:
        """实时查询单条 Agy 会话的运行状态（供 MessagesPage / SSE / Sender 实时刷新）。"""
        conn = _open_ro_sqlite(self.summaries_db_path)
        if conn:
            try:
                row = conn.execute(
                    "SELECT status, not_fully_idle FROM conversation_summaries WHERE conversation_id = ?",
                    (session_id,),
                ).fetchone()
                if row is not None:
                    st, reason = _map_agy_summary_status(row["status"], row["not_fully_idle"])
                    if st:
                        return st, reason
            except Exception:
                pass
            finally:
                conn.close()
        return None, ""

    def _parse_transcript_incremental(
        self,
        session_id: str,
        path: Path,
        db: CCDashDB,
        *,
        summary_row: Optional[dict[str, Any]] = None,
        history_cwd: Optional[str] = None,
        prefetched_states: Optional[dict[str, dict[str, Any]]] = None,
    ) -> Optional[ParsedSessionData]:
        try:
            st = path.stat()
        except OSError:
            return None

        spath = str(path)
        file_inode = getattr(st, "st_ino", 0)
        file_mtime_ns = st.st_mtime_ns
        file_size = st.st_size

        resolved_cwd = (
            (_parse_workspace_uris(summary_row.get("workspace_uris")) if summary_row else None)
            or history_cwd
            or ""
        )

        # L1 内存快路径
        cached = self._mem_cache.get(spath)
        if cached and cached[0] == file_inode and cached[1] == file_mtime_ns and cached[2] == file_size:
            parsed = self._apply_summary_overlay(cached[3], summary_row, resolved_cwd)
            return parsed

        fstate = prefetched_states.get(spath) if prefetched_states is not None else db.get_file_state(spath)
        if (
            fstate
            and fstate["inode"] == file_inode
            and fstate["file_size"] == file_size
            and fstate["mtime_ns"] == file_mtime_ns
            and fstate["byte_offset"] == file_size
            and fstate["meta"].get("session_id")
        ):
            base_parsed = self._meta_to_parsed(spath, fstate["meta"])
            self._mem_cache[spath] = (file_inode, file_mtime_ns, file_size, base_parsed)
            return self._apply_summary_overlay(base_parsed, summary_row, resolved_cwd)

        reset = (
            fstate is None
            or fstate["inode"] != file_inode
            or fstate["byte_offset"] > file_size
        )
        start_offset = 0 if reset else int(fstate["byte_offset"])
        meta: dict[str, Any] = {} if reset else dict(fstate["meta"])
        line_count = 0 if reset else int(fstate["line_count"])

        lines, new_offset, actual_size, actual_inode = read_jsonl_incremental(path, start_offset)

        sid = meta.get("session_id") or session_id
        cwd = resolved_cwd or meta.get("cwd") or ""
        title = meta.get("title") or ""
        latest_summary = meta.get("latest_summary") or ""
        model = meta.get("model")
        created_at_ms = int(meta.get("created_at_ms") or 0)
        last_activity_ms = int(meta.get("last_activity_ms") or 0)
        latest_completed_msg_id = meta.get("latest_completed_msg_id")
        latest_completed_msg_ts_ms = int(meta.get("latest_completed_msg_ts_ms") or 0)
        latest_completed_msg_ordinal = int(meta.get("latest_completed_msg_ordinal") or 0)
        latest_real_user_ts_ms = int(meta.get("latest_real_user_ts_ms") or 0)
        message_count = int(meta.get("message_count") or 0)
        tool_stats: dict[str, int] = dict(meta.get("tool_stats") or {})
        file_reads: dict[str, int] = dict(meta.get("file_reads") or {})
        agg = dict(
            meta.get("usage_agg")
            or {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "reasoning": 0, "total": 0, "requests": 0}
        )
        recent_usage: dict[str, dict[str, int]] = dict(meta.get("recent_usage") or {})
        context_peak = int(meta.get("context_peak") or 0)
        last_context = meta.get("last_context")
        live_status = meta.get("live_status")
        live_reason = meta.get("live_reason") or ""

        new_token_events: list[TokenEvent] = []
        if reset:
            db.delete_session_token_events(self.provider_name, sid)

        for raw_line in lines:
            line_count += 1
            try:
                obj = json.loads(raw_line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue

            ts_ms = parse_timestamp_ms(obj.get("created_at") or obj.get("timestamp"))
            if ts_ms > 0:
                if created_at_ms == 0 or ts_ms < created_at_ms:
                    created_at_ms = ts_ms
                if ts_ms > last_activity_ms:
                    last_activity_ms = ts_ms

            step_idx = obj.get("step_index")
            ordinal = int(step_idx) + 1 if isinstance(step_idx, int) else line_count
            rtype = str(obj.get("type") or "")
            rsource = str(obj.get("source") or "")
            rstatus = str(obj.get("status") or "").upper()

            if rtype == "USER_INPUT" and (not rsource or rsource.startswith("USER")):
                text = _extract_agy_user_text(obj.get("content"))
                if text:
                    message_count += 1
                    if not title:
                        title = summarize_text(text, 72)
                    latest_summary = summarize_text(text, 96)
                    if ts_ms > latest_real_user_ts_ms:
                        latest_real_user_ts_ms = ts_ms
                    live_status = "working"
                    live_reason = "已收到用户输入，等待 Antigravity 响应"

            elif rtype == "PLANNER_RESPONSE":
                if obj.get("model"):
                    model = str(obj["model"])
                tools = _extract_agy_tool_calls(obj, ts_ms)
                for tc in tools:
                    tool_stats[tc.name] = tool_stats.get(tc.name, 0) + 1
                    if tc.name in FILE_READ_TOOLS and tc.file_path:
                        file_reads[tc.file_path] = file_reads.get(tc.file_path, 0) + 1

                text = strip_terminal_control(str(obj.get("content") or "")).strip()
                if text:
                    message_count += 1
                    latest_summary = summarize_text(text, 96)

                if rstatus == "RUNNING":
                    live_status = "working"
                    live_reason = "Antigravity 正在生成回复"
                elif "WAIT" in rstatus:
                    live_status = "waiting"
                    live_reason = f"Antigravity 等待人工确认 ({rstatus})"
                elif rstatus == "DONE":
                    if tools:
                        live_status = "working"
                        live_reason = f"Antigravity 正在执行工具 ({tools[-1].name})"
                    elif text:
                        mid = f"agy:step:{step_idx}" if step_idx is not None else f"agy:line:{line_count}"
                        latest_completed_msg_id = mid
                        latest_completed_msg_ts_ms = max(latest_completed_msg_ts_ms, ts_ms)
                        latest_completed_msg_ordinal = max(latest_completed_msg_ordinal, ordinal)
                        live_status = "idle"
                        live_reason = "Antigravity 已完成当前回复"

                # Token 去重累计（按 step_index 去重，防止重读重复累加）
                inp = int(obj.get("input_tokens") or 0)
                c_read = int(obj.get("cache_read_tokens") or 0)
                c_write = int(obj.get("cache_write_tokens") or 0)
                out = int(obj.get("output_tokens") or 0)
                reas = int(obj.get("reasoning_tokens") or 0)
                if inp > 0 or c_read > 0 or out > 0 or c_write > 0:
                    ev_id = f"step:{step_idx}" if step_idx is not None else f"line:{line_count}"
                    tot = inp + c_read + c_write + out
                    ctx = inp + c_read + c_write
                    if ctx > 0:
                        last_context = ctx
                        if ctx > context_peak:
                            context_peak = ctx

                    prev = recent_usage.get(ev_id)
                    if prev is None:
                        agg["input"] += inp
                        agg["output"] += out
                        agg["cache_read"] += c_read
                        agg["cache_write"] += c_write
                        agg["reasoning"] += reas
                        agg["total"] += tot
                        agg["requests"] += 1
                        merged = {
                            "input": inp,
                            "output": out,
                            "cache_read": c_read,
                            "cache_write": c_write,
                            "reasoning": reas,
                            "total": tot,
                            "context": ctx,
                        }
                    else:
                        merged = {
                            "input": max(inp, prev["input"]),
                            "output": max(out, prev["output"]),
                            "cache_read": max(c_read, prev["cache_read"]),
                            "cache_write": max(c_write, prev["cache_write"]),
                            "reasoning": max(reas, prev["reasoning"]),
                            "total": max(tot, prev["total"]),
                            "context": max(ctx, prev["context"]),
                        }
                        agg["input"] += merged["input"] - prev["input"]
                        agg["output"] += merged["output"] - prev["output"]
                        agg["cache_read"] += merged["cache_read"] - prev["cache_read"]
                        agg["cache_write"] += merged["cache_write"] - prev["cache_write"]
                        agg["reasoning"] += merged["reasoning"] - prev["reasoning"]
                        agg["total"] += merged["total"] - prev["total"]

                    recent_usage[ev_id] = merged
                    if len(recent_usage) > 64:
                        oldest_key = next(iter(recent_usage))
                        recent_usage.pop(oldest_key, None)

                    proj_key, _ = normalize_project_key(cwd or "unknown")
                    new_token_events.append(
                        TokenEvent(
                            provider=self.provider_name,
                            session_id=sid,
                            event_id=ev_id,
                            timestamp_ms=ts_ms or last_activity_ms,
                            model=model,
                            input_tokens=merged["input"],
                            output_tokens=merged["output"],
                            cache_read_tokens=merged["cache_read"],
                            cache_write_tokens=merged["cache_write"],
                            reasoning_tokens=merged["reasoning"],
                            total_tokens=merged["total"],
                            context_tokens=merged["context"],
                            context_window=DEFAULT_CONTEXT_WINDOW,
                            project_key=proj_key,
                        )
                    )

            elif rtype == "GENERIC":
                if rstatus == "RUNNING":
                    live_status = "working"
                    live_reason = "Antigravity 工具执行中"
                elif "WAIT" in rstatus:
                    live_status = "waiting"
                    live_reason = f"Antigravity 等待人工确认 ({rstatus})"

        if created_at_ms == 0:
            created_at_ms = int(st.st_mtime * 1000)
        if last_activity_ms == 0:
            last_activity_ms = int(st.st_mtime * 1000)

        meta = {
            "session_id": sid,
            "cwd": cwd or "unknown",
            "title": title,
            "latest_summary": latest_summary,
            "model": model,
            "created_at_ms": created_at_ms,
            "last_activity_ms": last_activity_ms,
            "latest_completed_msg_id": latest_completed_msg_id,
            "latest_completed_msg_ts_ms": latest_completed_msg_ts_ms,
            "latest_completed_msg_ordinal": latest_completed_msg_ordinal,
            "latest_real_user_ts_ms": latest_real_user_ts_ms,
            "message_count": message_count,
            "tool_stats": tool_stats,
            "file_reads": file_reads,
            "usage_agg": agg,
            "recent_usage": recent_usage,
            "context_peak": context_peak,
            "last_context": last_context,
            "live_status": live_status,
            "live_reason": live_reason,
        }

        if new_token_events:
            db.upsert_token_events(new_token_events)

        db.upsert_file_state(
            source_path=spath,
            provider=self.provider_name,
            session_id=sid,
            inode=actual_inode,
            file_size=actual_size,
            byte_offset=new_offset,
            mtime_ns=file_mtime_ns,
            line_count=line_count,
            meta=meta,
        )
        base_parsed = self._meta_to_parsed(spath, meta)
        self._mem_cache[spath] = (actual_inode, file_mtime_ns, actual_size, base_parsed)
        return self._apply_summary_overlay(base_parsed, summary_row, resolved_cwd)

    def _apply_summary_overlay(
        self,
        base: ParsedSessionData,
        summary_row: Optional[dict[str, Any]],
        resolved_cwd: str,
    ) -> ParsedSessionData:
        if not summary_row and (not resolved_cwd or resolved_cwd == base.cwd):
            return base
        # 浅拷贝一份用于叠加最新 conversation_summaries 状态，不污染 L1 文件缓存
        parsed = ParsedSessionData(
            provider=base.provider,
            session_id=base.session_id,
            cwd=resolved_cwd or base.cwd,
            source_path=base.source_path,
            history_backend=base.history_backend,
            git_branch=base.git_branch,
            title=base.title,
            latest_summary=base.latest_summary,
            model=base.model,
            created_at_ms=base.created_at_ms,
            last_activity_ms=base.last_activity_ms,
            latest_completed_msg_id=base.latest_completed_msg_id,
            latest_completed_msg_ts_ms=base.latest_completed_msg_ts_ms,
            latest_completed_msg_ordinal=base.latest_completed_msg_ordinal,
            latest_real_user_ts_ms=base.latest_real_user_ts_ms,
            message_count=base.message_count,
            inferred_live_status=base.inferred_live_status,
            inferred_live_reason=base.inferred_live_reason,
            usage=base.usage,
            tool_stats=dict(base.tool_stats),
            file_reads=dict(base.file_reads),
            anomalies=list(base.anomalies),
            can_read=base.can_read,
            read_reason=base.read_reason,
        )
        if summary_row:
            sum_title = summarize_text(str(summary_row.get("title") or ""), 72)
            if sum_title and not parsed.title:
                parsed.title = sum_title
            sum_preview = summarize_text(str(summary_row.get("preview") or ""), 96)
            if sum_preview and not parsed.latest_summary:
                parsed.latest_summary = sum_preview
            mod_ms = parse_timestamp_ms(summary_row.get("last_modified_time"))
            if mod_ms > parsed.last_activity_ms:
                parsed.last_activity_ms = mod_ms
            sum_st, sum_reason = _map_agy_summary_status(
                summary_row.get("status"), summary_row.get("not_fully_idle")
            )
            if sum_st:
                parsed.inferred_live_status = sum_st
                parsed.inferred_live_reason = sum_reason
        return parsed

    def _meta_to_parsed(self, spath: str, meta: dict[str, Any]) -> ParsedSessionData:
        agg = meta.get("usage_agg") or {}
        if int(agg.get("requests") or 0) > 0:
            usage = TokenUsage(
                input_tokens=int(agg.get("input") or 0),
                output_tokens=int(agg.get("output") or 0),
                cache_read_tokens=int(agg.get("cache_read") or 0),
                cache_write_tokens=int(agg.get("cache_write") or 0),
                reasoning_tokens=int(agg.get("reasoning") or 0),
                total_tokens=int(agg.get("total") or 0),
                context_tokens=meta.get("last_context"),
                context_window=DEFAULT_CONTEXT_WINDOW,
                context_peak_tokens=meta.get("context_peak") or None,
                requests=int(agg.get("requests") or 0),
                model=meta.get("model"),
                accounting_note="Antigravity CLI transcript PLANNER_RESPONSE 按 step_index 去重累加 (input+cache_read+output)",
            )
        else:
            usage = TokenUsage(
                input_tokens=0,
                output_tokens=0,
                cache_read_tokens=0,
                cache_write_tokens=0,
                reasoning_tokens=0,
                total_tokens=0,
                context_window=DEFAULT_CONTEXT_WINDOW,
                requests=0,
                model=meta.get("model"),
                accounting_note="尚无模型请求记录（零 Token 会话）",
            )

        file_reads = meta.get("file_reads") or {}
        anomalies: list[str] = []
        for fpath, cnt in sorted(file_reads.items(), key=lambda x: -x[1])[:3]:
            if cnt >= 5:
                anomalies.append(f"重复读取热点文件 {os.path.basename(fpath)} ({cnt}次)")
        if (usage.context_tokens or 0) > int(DEFAULT_CONTEXT_WINDOW * 0.8):
            anomalies.append(f"上下文超过 80% ({usage.context_tokens:,}/{DEFAULT_CONTEXT_WINDOW:,})")

        return ParsedSessionData(
            provider=self.provider_name,
            session_id=meta["session_id"],
            cwd=meta.get("cwd") or "unknown",
            source_path=spath,
            history_backend="jsonl",
            git_branch=None,
            title=meta.get("title") or "",
            latest_summary=meta.get("latest_summary") or "",
            model=meta.get("model"),
            created_at_ms=int(meta.get("created_at_ms") or 0),
            last_activity_ms=int(meta.get("last_activity_ms") or 0),
            latest_completed_msg_id=meta.get("latest_completed_msg_id"),
            latest_completed_msg_ts_ms=int(meta.get("latest_completed_msg_ts_ms") or 0),
            latest_completed_msg_ordinal=int(meta.get("latest_completed_msg_ordinal") or 0),
            latest_real_user_ts_ms=int(meta.get("latest_real_user_ts_ms") or 0),
            message_count=int(meta.get("message_count") or 0),
            inferred_live_status=meta.get("live_status"),
            inferred_live_reason=meta.get("live_reason") or "",
            usage=usage,
            tool_stats=dict(meta.get("tool_stats") or {}),
            file_reads=dict(file_reads),
            anomalies=anomalies,
            can_read=True,
            read_reason="Antigravity CLI transcript JSONL 可读",
        )

    def sync_sessions(
        self,
        db: CCDashDB,
        *,
        full_history: bool = True,
    ) -> dict[str, ParsedSessionData]:
        out: dict[str, ParsedSessionData] = {}
        summaries = self._load_summaries_cached()
        history_ws = self._load_history_workspaces_cached()
        files = self._iter_transcript_files()

        need_db = False
        file_stats: list[tuple[str, Path, os.stat_result]] = []
        for cid, p in files:
            # 跳过子代理对话（nesting_depth > 0 或有 parent_conversation_id）
            srow = summaries.get(cid)
            if srow and (int(srow.get("nesting_depth") or 0) > 0 or str(srow.get("parent_conversation_id") or "").strip()):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            file_stats.append((cid, p, st))
            c = self._mem_cache.get(str(p))
            if not (c and c[0] == getattr(st, "st_ino", 0) and c[1] == st.st_mtime_ns and c[2] == st.st_size):
                need_db = True

        prefetched = db.get_all_file_states(self.provider_name) if need_db else {}
        file_stats.sort(key=lambda item: item[2].st_mtime_ns, reverse=True)
        for cid, p, _ in file_stats:
            parsed = self._parse_transcript_incremental(
                cid,
                p,
                db,
                summary_row=summaries.get(cid),
                history_cwd=history_ws.get(cid),
                prefetched_states=prefetched,
            )
            if parsed:
                out[parsed.session_id] = parsed

        # 补充仅存在于 conversation_summaries.db (app_data_dir == 'antigravity-cli') 但尚未落盘 transcript 的会话
        if full_history:
            for cid, srow in summaries.items():
                if cid in out:
                    continue
                if str(srow.get("app_data_dir") or "") != "antigravity-cli":
                    continue
                if int(srow.get("nesting_depth") or 0) > 0 or str(srow.get("parent_conversation_id") or "").strip():
                    continue
                cwd = _parse_workspace_uris(srow.get("workspace_uris")) or history_ws.get(cid) or "unknown"
                mod_ms = parse_timestamp_ms(srow.get("last_modified_time"))
                user_ms = parse_timestamp_ms(srow.get("last_user_input_time"))
                live_st, live_reason = _map_agy_summary_status(
                    srow.get("status"), srow.get("not_fully_idle")
                )
                out[cid] = ParsedSessionData(
                    provider=self.provider_name,
                    session_id=cid,
                    cwd=cwd,
                    source_path=None,
                    history_backend="agy_sqlite",
                    title=summarize_text(str(srow.get("title") or srow.get("preview") or ""), 72),
                    latest_summary=summarize_text(str(srow.get("preview") or srow.get("title") or ""), 96),
                    created_at_ms=min([t for t in (user_ms, mod_ms) if t > 0] or [0]),
                    last_activity_ms=mod_ms,
                    latest_real_user_ts_ms=user_ms,
                    inferred_live_status=live_st,
                    inferred_live_reason=live_reason,
                    usage=TokenUsage(accounting_note="仅存在 conversation_summaries.db 元数据，尚无 transcript 日志"),
                    can_read=False,
                    read_reason="未找到 transcript.jsonl（可能已清理或尚未落盘）",
                )
        return out

    def _find_transcript_path(self, session_id: str) -> Optional[Path]:
        logs_dir = self.brain_dir / session_id / ".system_generated" / "logs"
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            p = logs_dir / name
            if p.is_file():
                return p
        return None

    def load_messages(
        self,
        session_id: str,
        source_path: Optional[str] = None,
        *,
        limit: int = 200,
        before_ordinal: Optional[int] = None,
    ) -> tuple[list[Message], dict[str, Any]]:
        path = Path(source_path) if source_path else self._find_transcript_path(session_id)
        if not path or not path.is_file():
            return [], {"has_more": False, "source_path": None}

        file_size = path.stat().st_size
        tail_mode = before_ordinal is None and file_size > 2 * 1024 * 1024
        raw_lines: list[tuple[int, bytes]] = []
        with path.open("rb") as f:
            if tail_mode:
                f.seek(max(0, file_size - 2 * 1024 * 1024))
                f.readline()
                ord_base = 1_000_000
                idx = 0
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break
                    idx += 1
                    raw_lines.append((ord_base + idx, raw))
            else:
                idx = 0
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break
                    idx += 1
                    raw_lines.append((idx, raw))

        messages: list[Message] = []
        for fallback_ord, raw in raw_lines:
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue

            step_idx = obj.get("step_index")
            ordinal = int(step_idx) + 1 if (not tail_mode and isinstance(step_idx, int)) else fallback_ord
            if before_ordinal is not None and ordinal >= before_ordinal:
                break

            rtype = str(obj.get("type") or "")
            rsource = str(obj.get("source") or "")
            rstatus = str(obj.get("status") or "").upper()
            ts_ms = parse_timestamp_ms(obj.get("created_at") or obj.get("timestamp"))

            if rtype == "USER_INPUT" and (not rsource or rsource.startswith("USER")):
                text = _extract_agy_user_text(obj.get("content"))
                if text:
                    messages.append(
                        Message(
                            message_id=f"agy:u:{step_idx}" if step_idx is not None else f"agy:u:{ordinal}",
                            provider=self.provider_name,
                            session_id=session_id,
                            role="user",
                            text=text,
                            timestamp_ms=ts_ms,
                            ordinal=ordinal,
                            is_complete=True,
                            is_real_user_input=True,
                        )
                    )
            elif rtype == "PLANNER_RESPONSE":
                text = strip_terminal_control(str(obj.get("content") or "")).strip()
                tools = _extract_agy_tool_calls(obj, ts_ms)
                if not text and not tools:
                    continue
                is_complete = rstatus == "DONE" and bool(text) and not tools
                messages.append(
                    Message(
                        message_id=f"agy:step:{step_idx}" if step_idx is not None else f"agy:a:{ordinal}",
                        provider=self.provider_name,
                        session_id=session_id,
                        role="assistant",
                        text=text,
                        timestamp_ms=ts_ms,
                        ordinal=ordinal,
                        is_complete=is_complete,
                        is_real_user_input=False,
                        model=obj.get("model"),
                        tool_calls=tools,
                    )
                )

        has_more = tail_mode or len(messages) > limit
        sliced = messages[-limit:] if len(messages) > limit else messages
        return sliced, {
            "has_more": has_more,
            "source_path": str(path),
            "total_loaded": len(messages),
            "file_size": file_size,
        }
