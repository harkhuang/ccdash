"""Claude Code Provider 适配器。

真实数据结构（经 Ubuntu 24.04 + Claude Code 2.1.x 实测）：
1. 运行实例登记：~/.claude/sessions/<pid>.json
   字段：pid, sessionId, cwd, startedAt, procStart(/proc/<pid>/stat field 22), status, updatedAt, statusUpdatedAt
2. 主对话日志：~/.claude/projects/<encoded-cwd>/<sessionId>.jsonl
   记录类型：user, assistant, system, attachment, api-request*, cost-state, last-prompt, mode, permission-mode
   关键细节：
   - 同一 assistant 响应可能出现多条共享 message.id 的记录，必须按 message.id 去重，禁止重复累加 Token！
   - user 记录中可能混有 tool_result 块或 isMeta/自动续接摘要，必须区分真实用户输入。
   - thinking 块、工具原始入参/输出、isSidechain 子代理日志须过滤，工具调用折叠为 ToolCallSummary。
"""

from __future__ import annotations

import json
import os
import re
import time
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

AUTO_CONTINUATION_PREFIXES = (
    "This session is being continued from a previous conversation",
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<command-name>",
    "<system-reminder>",
)

FILE_READ_TOOLS = {"Read", "read_file", "View", "Glob", "Grep", "LS", "Edit", "Write", "MultiEdit"}


def _is_claude_process(proc: ProcInfo) -> bool:
    if not proc.argv:
        return False
    exe = os.path.basename(proc.argv[0]).lower()
    if exe in ("claude", "claude.exe"):
        return True
    # 兼容 node / bun / shell 包装脚本启动 claude CLI
    if exe in ("node", "bun", "nodejs", "sh", "bash", "python", "python3") and len(proc.argv) > 1:
        arg1 = proc.argv[1].lower()
        b1 = os.path.basename(arg1)
        if b1 in ("claude", "claude.exe") or ("claude-code" in arg1 and exe in ("node", "bun", "nodejs")):
            return True
    return False


def _map_claude_status(raw_status: Optional[str]) -> tuple[RuntimeStatus, str]:
    if not raw_status:
        return RuntimeStatus.UNKNOWN, "Claude 登记文件中缺少 status 字段"
    s = str(raw_status).strip().lower()
    if s in ("busy", "running", "streaming", "thinking", "working", "executing", "tool_use"):
        return RuntimeStatus.WORKING, f"Claude 登记状态为 {raw_status}"
    if s in ("waiting", "waiting_for_input", "permission", "approval", "needs_input", "confirm", "prompt"):
        return RuntimeStatus.WAITING, f"Claude 登记状态为 {raw_status}（需要人工确认或输入）"
    if s in ("idle", "ready", "completed", "done"):
        return RuntimeStatus.IDLE, f"Claude 登记状态为 {raw_status}"
    return RuntimeStatus.UNKNOWN, f"未识别的 Claude 登记状态: {raw_status}"


def _extract_claude_user_text(obj: dict[str, Any]) -> tuple[str, bool]:
    """返回 (visible_text, is_real_user_input)。过滤 tool_result、isMeta、系统提示与自动续接摘要。"""
    if obj.get("isMeta") or obj.get("isSidechain") or obj.get("isCompactSummary"):
        return "", False
    prompt_source = str(obj.get("promptSource") or "").lower()
    if prompt_source in ("system", "compact", "auto", "hook"):
        return "", False
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return "", False
    content = msg.get("content")
    texts: list[str] = []
    has_non_tool_text = False
    if isinstance(content, str):
        t = strip_terminal_control(content).strip()
        if t:
            texts.append(t)
            has_non_tool_text = True
    elif isinstance(content, list):
        for blk in content:
            if isinstance(blk, str):
                t = strip_terminal_control(blk).strip()
                if t:
                    texts.append(t)
                    has_non_tool_text = True
            elif isinstance(blk, dict):
                btype = blk.get("type")
                if btype == "tool_result":
                    continue
                if btype in ("text", "input_text"):
                    t = strip_terminal_control(str(blk.get("text") or "")).strip()
                    if t:
                        texts.append(t)
                        has_non_tool_text = True
    joined = "\n".join(texts).strip()
    if not joined or not has_non_tool_text:
        return "", False
    for prefix in AUTO_CONTINUATION_PREFIXES:
        if joined.startswith(prefix):
            return "", False
    # 剔除内嵌 <system-reminder>...</system-reminder>
    joined = re.sub(r"<system-reminder>.*?</system-reminder>", "", joined, flags=re.S).strip()
    if not joined:
        return "", False
    return joined, True


def _extract_claude_assistant(obj: dict[str, Any]) -> tuple[str, list[ToolCallSummary], bool]:
    """返回 (visible_text, tool_calls, is_complete)。过滤 thinking 与原始工具参数。"""
    if obj.get("isSidechain"):
        return "", [], False
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return "", [], False
    content = msg.get("content")
    texts: list[str] = []
    tools: list[ToolCallSummary] = []
    ts_ms = parse_timestamp_ms(obj.get("timestamp"))
    if isinstance(content, str):
        t = strip_terminal_control(content).strip()
        if t:
            texts.append(t)
    elif isinstance(content, list):
        for blk in content:
            if not isinstance(blk, dict):
                continue
            btype = blk.get("type")
            if btype in ("thinking", "redacted_thinking"):
                continue
            if btype in ("text", "output_text"):
                t = strip_terminal_control(str(blk.get("text") or "")).strip()
                if t:
                    texts.append(t)
            elif btype == "tool_use":
                tname = str(blk.get("name") or "tool")
                inp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                fpath = inp.get("file_path") or inp.get("path") or inp.get("pattern")
                summary = ""
                if isinstance(fpath, str) and fpath:
                    summary = fpath
                elif isinstance(inp.get("command"), str):
                    summary = summarize_text(inp["command"], 64)
                tools.append(
                    ToolCallSummary(
                        name=tname,
                        summary=summary,
                        file_path=str(fpath) if isinstance(fpath, str) else None,
                        timestamp_ms=ts_ms or None,
                    )
                )
    stop_reason = msg.get("stop_reason")
    is_complete = stop_reason in ("end_turn", "stop_sequence", "max_tokens") or (
        stop_reason is None and bool(texts) and not tools
    )
    return "\n".join(texts).strip(), tools, is_complete


class ClaudeProvider(ProviderAdapter):
    provider_name = Provider.CLAUDE.value

    def __init__(self, claude_dir: Path):
        self.claude_dir = Path(claude_dir)
        self.sessions_dir = self.claude_dir / "sessions"
        self.projects_dir = self.claude_dir / "projects"
        # 进程内按 (inode, mtime_ns, size) 缓存已解析结果，未变化文件实现 0 SQLite / 0 JSON 解析开销
        self._mem_cache: dict[str, tuple[int, int, int, ParsedSessionData]] = {}

    def _load_session_registrations(self) -> dict[int, dict[str, Any]]:
        regs: dict[int, dict[str, Any]] = {}
        if not self.sessions_dir.is_dir():
            return regs
        for p in self.sessions_dir.glob("*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                pid = int(data.get("pid", 0))
                if pid > 0:
                    regs[pid] = data
            except Exception:
                continue
        return regs

    def discover_runtime_instances(self, procs: list[ProcInfo]) -> list[RuntimeInstance]:
        regs = self._load_session_registrations()
        claude_procs = [p for p in procs if _is_claude_process(p)]
        # 去重：如果父进程是 node/claude wrapper 且子进程也是 claude 共享同一 tty，保留实际持有登记或叶子进程
        by_pid = {p.pid: p for p in claude_procs}
        leaf_procs: list[ProcInfo] = []
        for p in claude_procs:
            has_claude_child = any(c.ppid == p.pid and c.tty == p.tty for c in claude_procs)
            if has_claude_child and p.pid not in regs:
                continue
            leaf_procs.append(p)

        instances: list[RuntimeInstance] = []
        for proc in leaf_procs:
            reg = regs.get(proc.pid)
            if reg is None:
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
                        association_reason="进程存活，但 ~/.claude/sessions/<pid>.json 尚未生成或已缺失",
                        status=RuntimeStatus.UNKNOWN,
                        status_reason="缺少 Claude 运行登记文件，无法核验运行状态",
                    )
                )
                continue

            reg_proc_start = reg.get("procStart")
            if reg_proc_start is not None and str(reg_proc_start) != str(proc.proc_start):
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
                        association_state="conflict",
                        association_reason=f"登记 procStart({reg_proc_start}) 与实际 /proc starttime({proc.proc_start}) 不一致，疑似 PID 复用",
                        status=RuntimeStatus.UNKNOWN,
                        status_reason="procStart 核验失败（PID 复用冲突）",
                    )
                )
                continue

            sid = str(reg.get("sessionId") or "").strip() or None
            status, reason = _map_claude_status(reg.get("status"))
            instances.append(
                RuntimeInstance(
                    provider=self.provider_name,
                    pid=proc.pid,
                    ppid=proc.ppid,
                    proc_start=proc.proc_start,
                    tty=proc.tty,
                    cwd=reg.get("cwd") or proc.cwd,
                    cmdline=proc.cmdline,
                    session_id=sid,
                    association_state="verified" if sid else "binding",
                    association_reason="已通过 ~/.claude/sessions/<pid>.json 与 procStart 双向核验" if sid else "登记中，等待 sessionId",
                    status=status,
                    status_reason=reason,
                    status_updated_at_ms=parse_timestamp_ms(reg.get("statusUpdatedAt") or reg.get("updatedAt")),
                    started_at_ms=parse_timestamp_ms(reg.get("startedAt")),
                )
            )
        return instances

    def _iter_jsonl_files(self) -> list[Path]:
        if not self.projects_dir.is_dir():
            return []
        files: list[Path] = []
        for p in self.projects_dir.glob("*/*.jsonl"):
            # 排除明确的子代理文件
            if "subagent" in p.name.lower() or p.parent.name == "subagents":
                continue
            files.append(p)
        return files

    def _parse_file_incremental(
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

        # L1 内存快路径：inode/mtime/size 完全一致直接返回（0 SQL / 0 JSON 反序列化）
        cached = self._mem_cache.get(spath)
        if cached and cached[0] == file_inode and cached[1] == file_mtime_ns and cached[2] == file_size:
            return cached[3]

        fstate = prefetched_states.get(spath) if prefetched_states is not None else db.get_file_state(spath)

        # L2 SQLite 快路径：未变化直接从轻量汇总 meta 恢复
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

        # 判断是否需要重置偏移（文件被截断或 inode 变更）
        reset = (
            fstate is None
            or fstate["inode"] != file_inode
            or fstate["byte_offset"] > file_size
        )
        start_offset = 0 if reset else int(fstate["byte_offset"])
        meta: dict[str, Any] = {} if reset else dict(fstate["meta"])
        line_count = 0 if reset else int(fstate["line_count"])

        lines, new_offset, actual_size, actual_inode = read_jsonl_incremental(path, start_offset)
        fallback_sid = path.stem

        sid = meta.get("session_id") or fallback_sid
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
        # 轻量汇总计数器 + 有界近期去重窗口（防止 30MB 大文件 meta_json 膨胀至 MB 级！）
        agg = dict(
            meta.get("usage_agg")
            or {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "reasoning": 0, "total": 0, "requests": 0}
        )
        # 兼容旧版 meta_json 迁移
        if "usage_by_msg" in meta and agg["requests"] == 0 and meta["usage_by_msg"]:
            old_map = meta["usage_by_msg"]
            agg = {
                "input": sum(v["input"] for v in old_map.values()),
                "output": sum(v["output"] for v in old_map.values()),
                "cache_read": sum(v["cache_read"] for v in old_map.values()),
                "cache_write": sum(v["cache_write"] for v in old_map.values()),
                "reasoning": sum(v["reasoning"] for v in old_map.values()),
                "total": sum(v["input"] + v["output"] + v["cache_read"] + v["cache_write"] for v in old_map.values()),
                "requests": len(old_map),
            }
        recent_usage: dict[str, dict[str, int]] = dict(meta.get("recent_usage") or {})
        new_token_events: list[TokenEvent] = []
        last_event_kind = meta.get("last_event_kind")
        context_peak = int(meta.get("context_peak") or 0)
        last_context = meta.get("last_context")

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

            if obj.get("sessionId") and not meta.get("session_id"):
                sid = str(obj["sessionId"])
            if obj.get("cwd") and not cwd:
                cwd = str(obj["cwd"])
            if obj.get("gitBranch"):
                git_branch = str(obj["gitBranch"])

            ts_ms = parse_timestamp_ms(obj.get("timestamp"))
            if ts_ms > 0:
                if created_at_ms == 0 or ts_ms < created_at_ms:
                    created_at_ms = ts_ms
                if ts_ms > last_activity_ms:
                    last_activity_ms = ts_ms

            rec_type = obj.get("type")
            if rec_type == "user":
                text, is_real = _extract_claude_user_text(obj)
                if is_real and text:
                    message_count += 1
                    if not title:
                        title = summarize_text(text, 72)
                    latest_summary = summarize_text(text, 96)
                    if ts_ms > latest_real_user_ts_ms:
                        latest_real_user_ts_ms = ts_ms
                    last_event_kind = "user"
            elif rec_type == "assistant" and not obj.get("isSidechain"):
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                if msg.get("model"):
                    model = str(msg["model"])
                text, tools, is_complete = _extract_claude_assistant(obj)
                for tc in tools:
                    tool_stats[tc.name] = tool_stats.get(tc.name, 0) + 1
                    if tc.name in FILE_READ_TOOLS and tc.file_path:
                        file_reads[tc.file_path] = file_reads.get(tc.file_path, 0) + 1

                if text:
                    message_count += 1
                    latest_summary = summarize_text(text, 96)
                    if is_complete:
                        mid = str(obj.get("uuid") or msg.get("id") or f"line:{line_count}")
                        latest_completed_msg_id = mid
                        latest_completed_msg_ts_ms = max(latest_completed_msg_ts_ms, ts_ms)
                        latest_completed_msg_ordinal = line_count
                        last_event_kind = "assistant_complete"
                    else:
                        last_event_kind = "assistant_streaming"
                elif tools:
                    last_event_kind = "tool_use"

                # Token 去重累计（同一 message.id 只计最大值差额，同时保持 O(1) 体积！）
                u = msg.get("usage")
                if isinstance(u, dict):
                    ev_id = str(msg.get("id") or obj.get("requestRef") or obj.get("uuid") or f"line:{line_count}")
                    inp = int(u.get("input_tokens") or 0)
                    out = int(u.get("output_tokens") or 0)
                    c_read = int(u.get("cache_read_input_tokens") or 0)
                    c_write = int(u.get("cache_creation_input_tokens") or 0)
                    think = int((u.get("output_tokens_details") or {}).get("thinking_tokens") or 0)
                    tot = inp + out + c_read + c_write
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
                        agg["reasoning"] += think
                        agg["total"] += tot
                        agg["requests"] += 1
                        merged = {"input": inp, "output": out, "cache_read": c_read, "cache_write": c_write, "reasoning": think, "total": tot, "context": ctx}
                    else:
                        merged = {
                            "input": max(inp, prev["input"]),
                            "output": max(out, prev["output"]),
                            "cache_read": max(c_read, prev["cache_read"]),
                            "cache_write": max(c_write, prev["cache_write"]),
                            "reasoning": max(think, prev["reasoning"]),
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
                    # 仅保留最近 32 条 message.id 用于流式分块去重，保持 meta_json < 4KB
                    if len(recent_usage) > 32:
                        oldest_key = next(iter(recent_usage))
                        recent_usage.pop(oldest_key, None)

                    proj_key, _ = normalize_project_key(cwd)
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
                            context_window=200_000,
                            project_key=proj_key,
                        )
                    )

        if created_at_ms == 0:
            created_at_ms = int(st.st_mtime * 1000)
        if last_activity_ms == 0:
            last_activity_ms = int(st.st_mtime * 1000)

        if not cwd:
            enc = path.parent.name
            if enc.startswith("-"):
                guess = "/" + enc.lstrip("-").replace("-", "/")
                cwd = guess if os.path.exists(guess) else enc
            else:
                cwd = enc

        meta = {
            "session_id": sid,
            "cwd": cwd,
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
            "usage_agg": agg,
            "recent_usage": recent_usage,
            "last_event_kind": last_event_kind,
            "context_peak": context_peak,
            "last_context": last_context,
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
        agg = meta.get("usage_agg")
        if not agg and meta.get("usage_by_msg"):
            old_map = meta["usage_by_msg"]
            agg = {
                "input": sum(v["input"] for v in old_map.values()),
                "output": sum(v["output"] for v in old_map.values()),
                "cache_read": sum(v["cache_read"] for v in old_map.values()),
                "cache_write": sum(v["cache_write"] for v in old_map.values()),
                "reasoning": sum(v["reasoning"] for v in old_map.values()),
                "total": sum(v["input"] + v["output"] + v["cache_read"] + v["cache_write"] for v in old_map.values()),
                "requests": len(old_map),
            }
        if agg and int(agg.get("requests") or 0) > 0:
            usage = TokenUsage(
                input_tokens=int(agg.get("input") or 0),
                output_tokens=int(agg.get("output") or 0),
                cache_read_tokens=int(agg.get("cache_read") or 0),
                cache_write_tokens=int(agg.get("cache_write") or 0),
                reasoning_tokens=int(agg.get("reasoning") or 0),
                total_tokens=int(agg.get("total") or 0),
                context_tokens=meta.get("last_context"),
                context_window=200_000,
                context_peak_tokens=meta.get("context_peak") or None,
                requests=int(agg.get("requests") or 0),
                model=meta.get("model"),
                accounting_note="Claude JSONL assistant.message.usage 按 message.id 去重累加 (input+output+cache_read+cache_write)",
            )
        else:
            usage = TokenUsage(
                input_tokens=0,
                output_tokens=0,
                cache_read_tokens=0,
                cache_write_tokens=0,
                reasoning_tokens=0,
                total_tokens=0,
                requests=0,
                model=meta.get("model"),
                accounting_note="尚无模型请求记录（零 Token 会话）",
            )

        file_reads = meta.get("file_reads") or {}
        anomalies: list[str] = []
        for fpath, cnt in sorted(file_reads.items(), key=lambda x: -x[1])[:3]:
            if cnt >= 5:
                anomalies.append(f"重复读取热点文件 {os.path.basename(fpath)} ({cnt}次)")
        if (usage.context_tokens or 0) > 150_000:
            anomalies.append(f"上下文接近上限 ({usage.context_tokens:,} tokens)")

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
            usage=usage,
            tool_stats=dict(meta.get("tool_stats") or {}),
            file_reads=dict(file_reads),
            anomalies=anomalies,
            can_read=True,
            read_reason="主 JSONL 日志可读",
        )

    def sync_sessions(
        self,
        db: CCDashDB,
        *,
        full_history: bool = True,
    ) -> dict[str, ParsedSessionData]:
        out: dict[str, ParsedSessionData] = {}
        files = self._iter_jsonl_files()
        # 仅当存在未命中进程内缓存的文件时才批量查一次 SQLite，消除热路径 N+1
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
            parsed = self._parse_file_incremental(p, db, prefetched_states=prefetched)
            if parsed:
                out[parsed.session_id] = parsed
        return out

    def load_messages(
        self,
        session_id: str,
        source_path: Optional[str] = None,
        *,
        limit: int = 200,
        before_ordinal: Optional[int] = None,
    ) -> tuple[list[Message], dict[str, Any]]:
        path = Path(source_path) if source_path else self._find_session_jsonl(session_id)
        if not path or not path.is_file():
            return [], {"has_more": False, "source_path": None}

        # 大文件优化：当首次打开且文件 > 2MB 且无 before_ordinal 时，从尾部向前读取最后 2MB（确保从行边界开始）
        file_size = path.stat().st_size
        tail_mode = before_ordinal is None and file_size > 2 * 1024 * 1024
        raw_lines: list[tuple[int, bytes]] = []
        with path.open("rb") as f:
            if tail_mode:
                f.seek(max(0, file_size - 2 * 1024 * 1024))
                f.readline()  # 丢弃不完整首行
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
        # 合并同一 message.id 的多条流式 assistant 片段，保留最后/最全文本，但不按文本去重
        asst_index_by_msgid: dict[str, int] = {}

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
            ts_ms = parse_timestamp_ms(obj.get("timestamp"))
            if rtype == "user":
                text, is_real = _extract_claude_user_text(obj)
                if is_real and text:
                    messages.append(
                        Message(
                            message_id=str(obj.get("uuid") or f"u:{ordinal}"),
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
            elif rtype == "assistant" and not obj.get("isSidechain"):
                msg_dict = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                text, tools, is_complete = _extract_claude_assistant(obj)
                if not text and not tools:
                    continue
                api_msg_id = str(msg_dict.get("id") or "")
                rec_uuid = str(obj.get("uuid") or api_msg_id or f"a:{ordinal}")
                if api_msg_id and api_msg_id in asst_index_by_msgid:
                    prev_m = messages[asst_index_by_msgid[api_msg_id]]
                    if text and text != prev_m.text:
                        prev_m.text = (prev_m.text + "\n" + text).strip() if prev_m.text else text
                    if tools:
                        prev_m.tool_calls.extend(tools)
                    prev_m.is_complete = prev_m.is_complete or is_complete
                    prev_m.ordinal = ordinal
                    prev_m.timestamp_ms = max(prev_m.timestamp_ms, ts_ms)
                    prev_m.message_id = rec_uuid
                else:
                    if api_msg_id:
                        asst_index_by_msgid[api_msg_id] = len(messages)
                    messages.append(
                        Message(
                            message_id=rec_uuid,
                            provider=self.provider_name,
                            session_id=session_id,
                            role="assistant",
                            text=text,
                            timestamp_ms=ts_ms,
                            ordinal=ordinal,
                            is_complete=is_complete,
                            is_real_user_input=False,
                            model=msg_dict.get("model"),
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

    def _find_session_jsonl(self, session_id: str) -> Optional[Path]:
        if not self.projects_dir.is_dir():
            return None
        for p in self.projects_dir.glob(f"*/{session_id}.jsonl"):
            return p
        return None
