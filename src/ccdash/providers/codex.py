"""OpenAI Codex CLI Provider 适配器。

真实数据结构（经 Ubuntu 24.04 + codex-cli 0.142+ / 0.172+ 实测）：
1. 运行实例发现：
   - 扫描 /proc 中交互式 codex 进程（过滤 app-server / codex-code-mode-host / pid-update-loop 守护进程及僵尸进程）。
   - 合并 Node/Bun 包装进程与同 TTY 子原生 codex 进程为单一逻辑实例。
   - 身份核验：通过 /proc/<pid>/fd 持有打开的 ~/.codex/thread-writer-locks/<thread_id>.lock 或 rollout-*.jsonl
     实现 OS 级精准关联；未打开锁文件时标为“待关联”，禁止按目录或时间猜测。
2. 实时日志与历史数据：
   - 活跃/近期主日志：~/.codex/sessions/YYYY/MM/DD/rollout-*-<thread_id>.jsonl（支持 500ms 增量读取）
   - 元数据索引：~/.codex/state_5.sqlite (threads 表，只读连接 mode=ro)
   - 历史消息回退：~/.codex/thread_history_1.sqlite (thread_items 表，只读连接 mode=ro)，解决旧 rollout 文件被清理后仍可阅读的问题。
3. Token 用量口径（禁止重复累计）：
   - 优先读取 `token_usage_record` 按 `response_id` 去重，使用单次 `payload.usage`。
   - 兼容旧格式 `event_msg:token_count`，基于累计 `total_token_usage` 差值计算单次增量，跳过重复心跳。
   - 仅有 SQLite 元数据而无 JSONL 的历史会话，保留 `tokens_used` 作为 total_tokens，明细留 None（不可用）。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional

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

LOCK_ID_RE = re.compile(r"thread-writer-locks[/\\]([A-Za-z0-9_-]{8,64})\.lock$")
ROLLOUT_ID_RE = re.compile(r"rollout-.*-([A-Za-z0-9]{8}-[A-Za-z0-9-]{20,40})\.jsonl$")

WAITING_EVENT_TYPES = {
    "exec_approval_request",
    "apply_patch_approval_request",
    "request_user_input",
    "elicitation_request",
    "approval_requested",
    "permission_request",
}

CODEX_SYSTEM_PREFIXES = (
    "<environment_context>",
    "<permissions instructions>",
    "<AGENTS.md>",
    "# AGENTS.md instructions",
    "<collaboration_mode>",
    "<turn_aborted>",
)


def _is_codex_interactive_process(proc: ProcInfo) -> bool:
    low = proc.cmdline.lower()
    # 明确排除后台 app-server / daemon / code-mode-host
    if (
        "app-server" in low
        or "codex-code-mode-host" in low
        or "pid-update-loop" in low
        or "ccdash" in low
    ):
        return False
    if not proc.argv:
        return False
    exe = os.path.basename(proc.argv[0]).lower()
    if exe in ("codex", "codex.exe"):
        return True
    if exe in ("node", "bun", "nodejs") and len(proc.argv) > 1:
        arg1 = proc.argv[1].lower()
        if arg1.endswith("/codex") or arg1.endswith("\\codex") or "/@openai/codex" in arg1:
            return True
    return False


def _extract_thread_id_from_fds(open_fds: list[str]) -> Optional[str]:
    for target in open_fds:
        m = LOCK_ID_RE.search(target)
        if m:
            return m.group(1)
    for target in open_fds:
        m = ROLLOUT_ID_RE.search(target)
        if m:
            return m.group(1)
    return None


def _extract_codex_message_text(content: Any) -> str:
    if isinstance(content, str):
        return strip_terminal_control(content).strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                t = strip_terminal_control(item).strip()
                if t:
                    parts.append(t)
            elif isinstance(item, dict):
                itype = item.get("type")
                if itype in ("input_text", "output_text", "text"):
                    t = strip_terminal_control(str(item.get("text") or "")).strip()
                    if t:
                        parts.append(t)
        return "\n".join(parts).strip()
    return ""


def _is_codex_system_injected_text(text: str) -> bool:
    s = text.lstrip()
    return any(s.startswith(p) for p in CODEX_SYSTEM_PREFIXES)


def _open_ro_sqlite(path: Path) -> Optional[sqlite3.Connection]:
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


class CodexProvider(ProviderAdapter):
    provider_name = Provider.CODEX.value

    def __init__(self, codex_dir: Path):
        self.codex_dir = Path(codex_dir)
        self.sessions_dir = self.codex_dir / "sessions"
        self.archived_dir = self.codex_dir / "archived_sessions"
        self.state_db_path = self.codex_dir / "state_5.sqlite"
        self.history_db_path = self.codex_dir / "thread_history_1.sqlite"
        self._mem_cache: dict[str, tuple[int, int, int, ParsedSessionData]] = {}
        self._sqlite_cache_sig: Optional[tuple[int, int, int, int]] = None
        self._sqlite_rows_cache: list[dict[str, Any]] = []

    def discover_runtime_instances(self, procs: list[ProcInfo]) -> list[RuntimeInstance]:
        codex_procs = [p for p in procs if _is_codex_interactive_process(p)]
        # 折叠 wrapper(node/bun codex) + native child(codex) 为单一实例，优先保留持有锁或原生子进程
        collapsed: list[ProcInfo] = []
        for p in codex_procs:
            children = [c for c in codex_procs if c.ppid == p.pid and c.tty == p.tty]
            if children:
                continue
            collapsed.append(p)

        by_pid = {p.pid: p for p in procs}
        instances: list[RuntimeInstance] = []
        for proc in collapsed:
            # 合并子进程与直接父进程（同为 codex wrapper）的 fd 以便捕获锁文件
            fds = list(proc.open_fds)
            parent = by_pid.get(proc.ppid)
            if parent and _is_codex_interactive_process(parent):
                fds.extend(parent.open_fds)

            thread_id = _extract_thread_id_from_fds(fds)
            if thread_id:
                instances.append(
                    RuntimeInstance(
                        provider=self.provider_name,
                        pid=proc.pid,
                        ppid=proc.ppid,
                        proc_start=proc.proc_start,
                        tty=proc.tty,
                        cwd=proc.cwd,
                        cmdline=proc.cmdline,
                        session_id=thread_id,
                        association_state="verified",
                        association_reason=f"已通过 /proc/{proc.pid}/fd 持有的 thread-writer-locks/{thread_id}.lock 精确关联",
                        status=RuntimeStatus.IDLE,
                        status_reason="Codex 进程存活，待结合最新 rollout 生命周期事件细分状态",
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
                        association_reason="Codex 进程运行中，尚未打开 thread-writer-locks 或 rollout JSONL 文件（待关联）",
                        status=RuntimeStatus.UNKNOWN,
                        status_reason="待关联：尚无活跃会话锁文件（可能处于初始欢迎界面）",
                    )
                )
        return instances

    def _iter_rollout_files(self) -> list[Path]:
        files: list[Path] = []
        for base in (self.sessions_dir, self.archived_dir):
            if base.is_dir():
                files.extend(base.rglob("*.jsonl"))
        return files

    def _parse_rollout_incremental(
        self,
        path: Path,
        db: CCDashDB,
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

        cached = self._mem_cache.get(spath)
        if cached and cached[0] == file_inode and cached[1] == file_mtime_ns and cached[2] == file_size:
            return cached[3]

        fstate = prefetched_states.get(spath) if prefetched_states is not None else db.get_file_state(spath)

        if (
            fstate
            and fstate["inode"] == file_inode
            and fstate["file_size"] == file_size
            and fstate["mtime_ns"] == file_mtime_ns
            and fstate["byte_offset"] == file_size
            and fstate["meta"].get("session_id")
        ):
            parsed = self._meta_to_parsed(spath, fstate["meta"])
            self._mem_cache[spath] = (file_inode, file_mtime_ns, file_size, parsed)
            return parsed

        reset = (
            fstate is None
            or fstate["inode"] != file_inode
            or fstate["byte_offset"] > file_size
        )
        start_offset = 0 if reset else int(fstate["byte_offset"])
        meta: dict[str, Any] = {} if reset else dict(fstate["meta"])
        line_count = 0 if reset else int(fstate["line_count"])

        lines, new_offset, actual_size, actual_inode = read_jsonl_incremental(path, start_offset)

        m = ROLLOUT_ID_RE.search(path.name)
        sid = meta.get("session_id") or (m.group(1) if m else path.stem)
        cwd = meta.get("cwd") or ""
        git_branch = meta.get("git_branch")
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
        has_tur = bool(meta.get("has_tur", False))
        usage_by_resp: dict[str, dict[str, Any]] = dict(meta.get("usage_by_resp") or {})
        # 兼容旧 token_count 增量跟踪
        last_cum_total = int(meta.get("last_cum_total") or 0)
        last_cum_in = int(meta.get("last_cum_in") or 0)
        last_cum_out = int(meta.get("last_cum_out") or 0)
        last_cum_cached = int(meta.get("last_cum_cached") or 0)
        last_cum_cwrite = int(meta.get("last_cum_cwrite") or 0)
        last_cum_reas = int(meta.get("last_cum_reas") or 0)
        context_window = meta.get("context_window")
        last_context = meta.get("last_context")
        context_peak = int(meta.get("context_peak") or 0)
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

            ts_ms = parse_timestamp_ms(obj.get("timestamp"))
            if ts_ms > 0:
                if created_at_ms == 0 or ts_ms < created_at_ms:
                    created_at_ms = ts_ms
                if ts_ms > last_activity_ms:
                    last_activity_ms = ts_ms

            rtype = obj.get("type")
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}

            if rtype == "session_meta":
                if payload.get("id"):
                    sid = str(payload["id"])
                if payload.get("cwd"):
                    cwd = str(payload["cwd"])
                git_info = payload.get("git")
                if isinstance(git_info, dict) and git_info.get("branch"):
                    git_branch = str(git_info["branch"])
                cw = payload.get("context_window")
                if isinstance(cw, dict) and cw.get("limit"):
                    context_window = int(cw["limit"])

            elif rtype == "turn_context":
                if payload.get("cwd") and not cwd:
                    cwd = str(payload["cwd"])
                if payload.get("model"):
                    model = str(payload["model"])

            elif rtype == "response_item":
                ptype = payload.get("type")
                if ptype == "message":
                    role = str(payload.get("role") or "")
                    text = _extract_codex_message_text(payload.get("content"))
                    if role == "user" and text and not _is_codex_system_injected_text(text):
                        message_count += 1
                        if not title:
                            title = summarize_text(text, 72)
                        latest_summary = summarize_text(text, 96)
                        if ts_ms > latest_real_user_ts_ms:
                            latest_real_user_ts_ms = ts_ms
                    elif role == "assistant" and text:
                        message_count += 1
                        latest_summary = summarize_text(text, 96)
                        mid = str(payload.get("id") or f"codex:msg:{line_count}")
                        phase = payload.get("phase")
                        status_val = payload.get("status")
                        # commentary / final_answer 只要落盘完整即记完成候选
                        if status_val in (None, "completed", "done") or phase == "final_answer":
                            latest_completed_msg_id = mid
                            latest_completed_msg_ts_ms = max(latest_completed_msg_ts_ms, ts_ms)
                            latest_completed_msg_ordinal = line_count
                elif ptype in ("function_call", "custom_tool_call"):
                    tname = str(payload.get("name") or ptype)
                    tool_stats[tname] = tool_stats.get(tname, 0) + 1
                    raw_args = payload.get("arguments") or payload.get("input") or ""
                    if isinstance(raw_args, str) and raw_args:
                        mpath = re.search(r'"(?:path|file_path|target_file)"\s*:\s*"([^"]+)"', raw_args)
                        if mpath:
                            fp = mpath.group(1)
                            file_reads[fp] = file_reads.get(fp, 0) + 1

            elif rtype == "token_usage_record":
                # 精确单次请求用量，按 response_id 去重
                has_tur = True
                if payload.get("model"):
                    model = str(payload["model"])
                u = payload.get("usage")
                if isinstance(u, dict):
                    resp_id = str(payload.get("response_id") or f"tur:{obj.get('ordinal', line_count)}")
                    inp = int(u.get("input_tokens") or 0)
                    cached = int(u.get("cached_input_tokens") or 0)
                    cwrite = int(u.get("cache_write_input_tokens") or 0)
                    out = int(u.get("output_tokens") or 0)
                    reas = int(u.get("reasoning_output_tokens") or 0)
                    tot = int(u.get("total_tokens") or (inp + out))
                    if inp > 0:
                        last_context = inp
                        if inp > context_peak:
                            context_peak = inp
                    usage_by_resp[resp_id] = {
                        "input": inp,
                        "output": out,
                        "cache_read": cached,
                        "cache_write": cwrite,
                        "reasoning": reas,
                        "total": tot,
                        "context": inp,
                        "model": model,
                        "ts": ts_ms or last_activity_ms,
                    }
                    proj_key, _ = normalize_project_key(cwd)
                    new_token_events.append(
                        TokenEvent(
                            provider=self.provider_name,
                            session_id=sid,
                            event_id=resp_id,
                            timestamp_ms=ts_ms or last_activity_ms,
                            model=model,
                            input_tokens=inp,
                            output_tokens=out,
                            cache_read_tokens=cached,
                            cache_write_tokens=cwrite,
                            reasoning_tokens=reas,
                            total_tokens=tot,
                            context_tokens=inp,
                            context_window=context_window,
                            project_key=proj_key,
                        )
                    )

            elif rtype == "event_msg":
                etype = str(payload.get("type") or "")
                if etype == "task_started":
                    live_status = "working"
                    live_reason = "Codex 已开始执行当前任务 (task_started)"
                    if payload.get("model_context_window"):
                        context_window = int(payload["model_context_window"])
                elif etype in WAITING_EVENT_TYPES:
                    live_status = "waiting"
                    custom_reason = str(payload.get("reason") or payload.get("message") or "").strip()
                    live_reason = f"{custom_reason} ({etype})" if custom_reason else f"Codex 等待人工确认 ({etype})"
                elif etype == "task_complete":
                    live_status = "idle"
                    live_reason = "Codex 当前任务已完成 (task_complete)"
                    last_agent = payload.get("last_agent_message")
                    if isinstance(last_agent, str) and last_agent.strip():
                        latest_summary = summarize_text(last_agent, 96)
                        if not latest_completed_msg_id or ts_ms >= latest_completed_msg_ts_ms:
                            latest_completed_msg_id = str(payload.get("turn_id") or f"codex:tc:{line_count}")
                            latest_completed_msg_ts_ms = max(latest_completed_msg_ts_ms, ts_ms)
                            latest_completed_msg_ordinal = max(latest_completed_msg_ordinal, line_count)
                elif etype == "turn_aborted":
                    live_status = "idle"
                    live_reason = "Codex 当前轮次已中止 (turn_aborted)"
                elif etype == "token_count":
                    info = payload.get("info")
                    if isinstance(info, dict):
                        if info.get("model_context_window"):
                            context_window = int(info["model_context_window"])
                        last_u = info.get("last_token_usage")
                        if isinstance(last_u, dict) and last_u.get("input_tokens"):
                            ctx = int(last_u["input_tokens"])
                            last_context = ctx
                            if ctx > context_peak:
                                context_peak = ctx
                        # 仅在没有 token_usage_record 时，按累计 total_token_usage 增量计算，防重复计数
                        tot_u = info.get("total_token_usage")
                        if not has_tur and isinstance(tot_u, dict):
                            cur_tot = int(tot_u.get("total_tokens") or 0)
                            if cur_tot > last_cum_total:
                                cur_in = int(tot_u.get("input_tokens") or 0)
                                cur_out = int(tot_u.get("output_tokens") or 0)
                                cur_cached = int(tot_u.get("cached_input_tokens") or 0)
                                cur_cwrite = int(tot_u.get("cache_write_input_tokens") or 0)
                                cur_reas = int(tot_u.get("reasoning_output_tokens") or 0)
                                d_in = max(0, cur_in - last_cum_in)
                                d_out = max(0, cur_out - last_cum_out)
                                d_cached = max(0, cur_cached - last_cum_cached)
                                d_cwrite = max(0, cur_cwrite - last_cum_cwrite)
                                d_reas = max(0, cur_reas - last_cum_reas)
                                d_tot = cur_tot - last_cum_total
                                last_cum_total = cur_tot
                                last_cum_in, last_cum_out = cur_in, cur_out
                                last_cum_cached, last_cum_cwrite, last_cum_reas = cur_cached, cur_cwrite, cur_reas
                                ev_id = f"tc:{cur_tot}"
                                usage_by_resp[ev_id] = {
                                    "input": d_in,
                                    "output": d_out,
                                    "cache_read": d_cached,
                                    "cache_write": d_cwrite,
                                    "reasoning": d_reas,
                                    "total": d_tot,
                                    "context": last_context,
                                    "model": model,
                                    "ts": ts_ms or last_activity_ms,
                                }
                                proj_key, _ = normalize_project_key(cwd)
                                new_token_events.append(
                                    TokenEvent(
                                        provider=self.provider_name,
                                        session_id=sid,
                                        event_id=ev_id,
                                        timestamp_ms=ts_ms or last_activity_ms,
                                        model=model,
                                        input_tokens=d_in,
                                        output_tokens=d_out,
                                        cache_read_tokens=d_cached,
                                        cache_write_tokens=d_cwrite,
                                        reasoning_tokens=d_reas,
                                        total_tokens=d_tot,
                                        context_tokens=last_context,
                                        context_window=context_window,
                                        project_key=proj_key,
                                    )
                                )

        if created_at_ms == 0:
            created_at_ms = int(st.st_mtime * 1000)
        if last_activity_ms == 0:
            last_activity_ms = int(st.st_mtime * 1000)

        meta = {
            "session_id": sid,
            "cwd": cwd or "unknown",
            "git_branch": git_branch,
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
            "has_tur": has_tur,
            "usage_by_resp": usage_by_resp,
            "last_cum_total": last_cum_total,
            "last_cum_in": last_cum_in,
            "last_cum_out": last_cum_out,
            "last_cum_cached": last_cum_cached,
            "last_cum_cwrite": last_cum_cwrite,
            "last_cum_reas": last_cum_reas,
            "context_window": context_window,
            "last_context": last_context,
            "context_peak": context_peak,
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
        parsed = self._meta_to_parsed(spath, meta)
        self._mem_cache[spath] = (actual_inode, file_mtime_ns, actual_size, parsed)
        return parsed

    def _meta_to_parsed(self, spath: str, meta: dict[str, Any]) -> ParsedSessionData:
        usage_by_resp: dict[str, dict[str, Any]] = meta.get("usage_by_resp") or {}
        if usage_by_resp:
            inp = sum(v["input"] for v in usage_by_resp.values())
            out = sum(v["output"] for v in usage_by_resp.values())
            c_read = sum(v["cache_read"] for v in usage_by_resp.values())
            c_write = sum(v["cache_write"] for v in usage_by_resp.values())
            reas = sum(v["reasoning"] for v in usage_by_resp.values())
            tot = sum(v["total"] for v in usage_by_resp.values())
            usage = TokenUsage(
                input_tokens=inp,
                output_tokens=out,
                cache_read_tokens=c_read,
                cache_write_tokens=c_write,
                reasoning_tokens=reas,
                total_tokens=tot,
                context_tokens=meta.get("last_context"),
                context_window=meta.get("context_window"),
                context_peak_tokens=meta.get("context_peak") or None,
                requests=len(usage_by_resp),
                model=meta.get("model"),
                accounting_note=(
                    "Codex rollout token_usage_record 按 response_id 去重汇总（input 已含 cached_input）"
                    if meta.get("has_tur")
                    else "Codex rollout event_msg:token_count 按累计差值去重汇总"
                ),
            )
        else:
            usage = TokenUsage(
                input_tokens=0,
                output_tokens=0,
                cache_read_tokens=0,
                cache_write_tokens=0,
                reasoning_tokens=0,
                total_tokens=0,
                context_window=meta.get("context_window"),
                requests=0,
                model=meta.get("model"),
                accounting_note="尚无模型请求记录（零 Token 会话）",
            )

        file_reads = meta.get("file_reads") or {}
        anomalies: list[str] = []
        for fpath, cnt in sorted(file_reads.items(), key=lambda x: -x[1])[:3]:
            if cnt >= 5:
                anomalies.append(f"重复读取热点文件 {os.path.basename(fpath)} ({cnt}次)")
        cw = usage.context_window or 0
        if cw > 0 and (usage.context_tokens or 0) > int(cw * 0.8):
            anomalies.append(f"上下文超过 80% ({usage.context_tokens:,}/{cw:,})")

        return ParsedSessionData(
            provider=self.provider_name,
            session_id=meta["session_id"],
            cwd=meta.get("cwd") or "unknown",
            source_path=spath,
            history_backend="jsonl",
            git_branch=meta.get("git_branch"),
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
            read_reason="Codex rollout JSONL 可读",
        )

    def _load_state_sqlite_rows_cached(self) -> list[dict[str, Any]]:
        """按 state_5.sqlite 与其 -wal 文件的 (mtime_ns, size) 缓存全部历史线程，取消 300 条截断。"""
        if not self.state_db_path.is_file():
            return []
        try:
            st_main = self.state_db_path.stat()
            wal_path = Path(str(self.state_db_path) + "-wal")
            st_wal = wal_path.stat() if wal_path.is_file() else None
            sig = (
                st_main.st_mtime_ns,
                st_main.st_size,
                st_wal.st_mtime_ns if st_wal else 0,
                st_wal.st_size if st_wal else 0,
            )
        except OSError:
            return []

        if self._sqlite_cache_sig == sig:
            return self._sqlite_rows_cache

        conn = _open_ro_sqlite(self.state_db_path)
        if not conn:
            return []
        try:
            rows = conn.execute(
                """
                SELECT id, rollout_path, created_at, updated_at, created_at_ms, updated_at_ms,
                       cwd, title, preview, first_user_message, tokens_used, git_branch, model, archived
                FROM threads
                ORDER BY COALESCE(updated_at_ms, updated_at * 1000) DESC
                """
            ).fetchall()
            cached = [dict(r) for r in rows]
        except Exception:
            conn.close()
            return []
        conn.close()
        self._sqlite_cache_sig = sig
        self._sqlite_rows_cache = cached
        return cached

    def _merge_state_sqlite(self, out: dict[str, ParsedSessionData]) -> None:
        """从 ~/.codex/state_5.sqlite 只读全量补充历史会话元数据（不截断、不覆盖实时 JSONL 明细）。"""
        rows = self._load_state_sqlite_rows_cached()
        if not rows:
            return
        has_history_db = self.history_db_path.is_file()

        for r in rows:
            sid = str(r["id"])
            created_ms = parse_timestamp_ms(r["created_at_ms"] or r["created_at"])
            updated_ms = parse_timestamp_ms(r["updated_at_ms"] or r["updated_at"])
            title = summarize_text(str(r["title"] or r["first_user_message"] or ""), 72)
            summary = summarize_text(str(r["preview"] or r["title"] or r["first_user_message"] or ""), 96)
            if sid in out:
                existing = out[sid]
                if not existing.git_branch and r["git_branch"]:
                    existing.git_branch = str(r["git_branch"])
                if not existing.title and title:
                    existing.title = title
                if not existing.model and r["model"]:
                    existing.model = str(r["model"])
                continue

            tok = r["tokens_used"]
            total_tok = int(tok) if tok is not None else None
            # 历史 SQLite 会话：明细字段保持 None（不可用），禁止假装为 0
            usage = TokenUsage(
                input_tokens=None,
                output_tokens=None,
                cache_read_tokens=None,
                cache_write_tokens=None,
                reasoning_tokens=None,
                total_tokens=total_tok,
                requests=0,
                model=r["model"],
                accounting_note="来自 Codex state_5.sqlite threads.tokens_used（rollout 已归档，细分项不可用）",
            )
            rp = r["rollout_path"]
            out[sid] = ParsedSessionData(
                provider=self.provider_name,
                session_id=sid,
                cwd=str(r["cwd"] or "unknown"),
                source_path=str(rp) if rp and os.path.exists(str(rp)) else None,
                history_backend="codex_sqlite" if has_history_db else "none",
                git_branch=r["git_branch"],
                title=title,
                latest_summary=summary,
                model=r["model"],
                created_at_ms=created_ms,
                last_activity_ms=updated_ms,
                # rollout 已清理的纯历史 SQLite 记录不含精确完成事件，不臆测产生未读轰炸
                latest_completed_msg_id=None,
                latest_completed_msg_ts_ms=0,
                latest_completed_msg_ordinal=0,
                usage=usage,
                can_read=has_history_db,
                read_reason="通过 Codex thread_history_1.sqlite 只读历史可读" if has_history_db else "rollout 文件已清理且缺少历史库",
            )

    def sync_sessions(
        self,
        db: CCDashDB,
        *,
        full_history: bool = True,
    ) -> dict[str, ParsedSessionData]:
        out: dict[str, ParsedSessionData] = {}
        files = self._iter_rollout_files()
        need_db = False
        file_stats: list[tuple[Path, os.stat_result]] = []
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            file_stats.append((p, st))
            c = self._mem_cache.get(str(p))
            if not (c and c[0] == getattr(st, "st_ino", 0) and c[1] == st.st_mtime_ns and c[2] == st.st_size):
                need_db = True

        prefetched = db.get_all_file_states(self.provider_name) if need_db else {}
        file_stats.sort(key=lambda item: item[1].st_mtime_ns, reverse=True)
        for p, _ in file_stats:
            parsed = self._parse_rollout_incremental(p, db, prefetched_states=prefetched)
            if parsed:
                out[parsed.session_id] = parsed
        if full_history:
            self._merge_state_sqlite(out)
        return out

    def load_messages(
        self,
        session_id: str,
        source_path: Optional[str] = None,
        *,
        limit: int = 200,
        before_ordinal: Optional[int] = None,
    ) -> tuple[list[Message], dict[str, Any]]:
        path = Path(source_path) if source_path else self._find_rollout_path(session_id)
        if path and path.is_file():
            return self._load_messages_from_rollout(session_id, path, limit=limit, before_ordinal=before_ordinal)
        return self._load_messages_from_sqlite(session_id, limit=limit, before_ordinal=before_ordinal)

    def _load_messages_from_rollout(
        self,
        session_id: str,
        path: Path,
        *,
        limit: int = 200,
        before_ordinal: Optional[int] = None,
    ) -> tuple[list[Message], dict[str, Any]]:
        file_size = path.stat().st_size
        tail_mode = before_ordinal is None and file_size > 2 * 1024 * 1024
        raw_lines: list[tuple[int, bytes]] = []
        with path.open("rb") as f:
            if tail_mode:
                f.seek(max(0, file_size - 2 * 1024 * 1024))
                f.readline()
                idx = 1_000_000
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break
                    idx += 1
                    raw_lines.append((idx, raw))
            else:
                idx = 0
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break
                    idx += 1
                    raw_lines.append((idx, raw))

        messages: list[Message] = []
        pending_tools: list[ToolCallSummary] = []

        for ordinal, raw in raw_lines:
            if before_ordinal is not None and ordinal >= before_ordinal:
                break
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            rtype = obj.get("type")
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            ts_ms = parse_timestamp_ms(obj.get("timestamp"))

            if rtype == "response_item":
                ptype = payload.get("type")
                if ptype in ("function_call", "custom_tool_call"):
                    tname = str(payload.get("name") or ptype)
                    raw_args = str(payload.get("arguments") or payload.get("input") or "")
                    pending_tools.append(
                        ToolCallSummary(
                            name=tname,
                            summary=summarize_text(raw_args, 64),
                            timestamp_ms=ts_ms or None,
                        )
                    )
                elif ptype == "message":
                    role = str(payload.get("role") or "")
                    text = _extract_codex_message_text(payload.get("content"))
                    if role == "user" and text and not _is_codex_system_injected_text(text):
                        messages.append(
                            Message(
                                message_id=str(payload.get("id") or f"codex:u:{ordinal}"),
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
                    elif role == "assistant" and text:
                        tools = pending_tools
                        pending_tools = []
                        status_val = payload.get("status")
                        is_complete = status_val in (None, "completed", "done")
                        messages.append(
                            Message(
                                message_id=str(payload.get("id") or f"codex:a:{ordinal}"),
                                provider=self.provider_name,
                                session_id=session_id,
                                role="assistant",
                                text=text,
                                timestamp_ms=ts_ms,
                                ordinal=ordinal,
                                is_complete=is_complete,
                                is_real_user_input=False,
                                tool_calls=tools,
                                phase=payload.get("phase"),
                            )
                        )

        if pending_tools and messages and messages[-1].role == "assistant":
            messages[-1].tool_calls.extend(pending_tools)

        has_more = tail_mode or len(messages) > limit
        sliced = messages[-limit:] if len(messages) > limit else messages
        return sliced, {
            "has_more": has_more,
            "source_path": str(path),
            "backend": "jsonl",
            "file_size": file_size,
        }

    def _load_messages_from_sqlite(
        self,
        session_id: str,
        *,
        limit: int = 200,
        before_ordinal: Optional[int] = None,
    ) -> tuple[list[Message], dict[str, Any]]:
        conn = _open_ro_sqlite(self.history_db_path)
        if not conn:
            return [], {"has_more": False, "source_path": None, "backend": "none"}
        try:
            sql = """
                SELECT item_id, rollout_ordinal, created_at_ms, item_type, item_json
                FROM thread_items
                WHERE thread_id = ?
                  AND item_type IN ('userMessage', 'agentMessage', 'commandExecution', 'fileChange', 'mcpToolCall')
            """
            params: list[Any] = [session_id]
            if before_ordinal is not None:
                sql += " AND rollout_ordinal < ?"
                params.append(before_ordinal)
            sql += " ORDER BY rollout_ordinal ASC"
            rows = conn.execute(sql, params).fetchall()
        except Exception:
            conn.close()
            return [], {"has_more": False, "source_path": None, "backend": "codex_sqlite"}
        conn.close()

        messages: list[Message] = []
        pending_tools: list[ToolCallSummary] = []
        for r in rows:
            itype = r["item_type"]
            ordinal = int(r["rollout_ordinal"] or 0)
            ts_ms = int(r["created_at_ms"] or 0)
            try:
                data = json.loads(r["item_json"])
            except Exception:
                continue
            if itype == "userMessage":
                text = _extract_codex_message_text(data.get("content"))
                if text and not _is_codex_system_injected_text(text):
                    messages.append(
                        Message(
                            message_id=str(r["item_id"] or f"sq:u:{ordinal}"),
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
            elif itype == "agentMessage":
                text = strip_terminal_control(str(data.get("text") or "")).strip()
                if text:
                    tools = pending_tools
                    pending_tools = []
                    messages.append(
                        Message(
                            message_id=str(r["item_id"] or f"sq:a:{ordinal}"),
                            provider=self.provider_name,
                            session_id=session_id,
                            role="assistant",
                            text=text,
                            timestamp_ms=ts_ms,
                            ordinal=ordinal,
                            is_complete=True,
                            is_real_user_input=False,
                            tool_calls=tools,
                            phase=data.get("phase"),
                        )
                    )
            else:
                cmd = data.get("command") or data.get("tool") or itype
                pending_tools.append(
                    ToolCallSummary(
                        name=itype,
                        summary=summarize_text(str(cmd), 64),
                        timestamp_ms=ts_ms or None,
                    )
                )

        has_more = len(messages) > limit
        sliced = messages[-limit:] if len(messages) > limit else messages
        return sliced, {
            "has_more": has_more,
            "source_path": str(self.history_db_path),
            "backend": "codex_sqlite",
        }

    def _find_rollout_path(self, session_id: str) -> Optional[Path]:
        for p in self._iter_rollout_files():
            if session_id in p.name:
                return p
        return None
