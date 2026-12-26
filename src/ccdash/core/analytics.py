"""Claude Code Token 用量统计与趋势分析引擎（今日逐小时、近七日、按工程/模型聚合）。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any, Optional

from ..db import CCDashDB
from ..models import Project, Provider, RuntimeStatus, Session


def local_day_start_ms(now_ts: Optional[float] = None) -> int:
    now = datetime.fromtimestamp(now_ts if now_ts is not None else time.time())
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp() * 1000)


_ANALYTICS_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def _aggregate_events_cached(
    db: CCDashDB,
    *,
    seven_days_start_dt: datetime,
    seven_days_start_ms: int,
    today_start_ms: int,
    five_min_ago_ms: int,
    project_key: Optional[str],
    allowed_session_ids: Optional[frozenset[str]] = None,
) -> dict[str, Any]:
    sig = db.token_events_signature(seven_days_start_ms)
    five_min_bucket = five_min_ago_ms // 15_000
    allowed_sig = tuple(sorted(allowed_session_ids)) if allowed_session_ids is not None else None
    cache_key = (
        str(db.db_path),
        seven_days_start_ms,
        today_start_ms,
        Provider.CLAUDE.value,
        project_key or "",
        allowed_sig,
        sig,
        five_min_bucket,
    )
    cached = _ANALYTICS_CACHE.get(cache_key)
    if cached is not None:
        return cached

    # 严格仅统计 Claude Code 事件
    events = db.query_token_events(
        since_ms=seven_days_start_ms,
        provider=Provider.CLAUDE.value,
        project_key=project_key,
    )

    hourly: list[dict[str, Any]] = [
        {
            "hour": f"{h:02d}:00",
            "claude_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
        }
        for h in range(24)
    ]

    daily_keys: list[str] = []
    daily_map: dict[str, dict[str, Any]] = {}
    for d in range(7):
        day_str = (seven_days_start_dt + timedelta(days=d)).strftime("%Y-%m-%d")
        daily_keys.append(day_str)
        daily_map[day_str] = {
            "date": day_str,
            "label": day_str[5:],
            "claude_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
        }

    today_tokens = 0
    today_input = 0
    today_output = 0
    today_cache_read = 0
    today_cache_write = 0
    today_requests = 0
    week_tokens = 0
    week_requests = 0
    recent_5m_tokens = 0

    by_model: dict[str, dict[str, Any]] = {}
    today_by_session: dict[tuple[str, str], dict[str, int]] = {}
    recent5m_by_session: dict[tuple[str, str], int] = {}

    for ev in events:
        prov = str(ev["provider"])
        if prov != Provider.CLAUDE.value:
            continue
        sid_ev = str(ev["session_id"])
        if allowed_session_ids is not None and sid_ev not in allowed_session_ids:
            continue
        ts_ms = int(ev["timestamp_ms"])
        tot = int(ev["total_tokens"] or 0)
        inp = int(ev["input_tokens"] or 0)
        out = int(ev["output_tokens"] or 0)
        cr = int(ev["cache_read_tokens"] or 0)
        cw = int(ev["cache_write_tokens"] or 0)
        ev_dt = datetime.fromtimestamp(ts_ms / 1000.0)
        day_str = ev_dt.strftime("%Y-%m-%d")

        if day_str in daily_map:
            b = daily_map[day_str]
            b["total_tokens"] += tot
            b["claude_tokens"] += tot
            b["requests"] += 1
            week_tokens += tot
            week_requests += 1

        if ts_ms >= today_start_ms:
            today_tokens += tot
            today_input += inp
            today_output += out
            today_cache_read += cr
            today_cache_write += cw
            today_requests += 1
            hb = hourly[ev_dt.hour]
            hb["total_tokens"] += tot
            hb["claude_tokens"] += tot
            hb["requests"] += 1

            sk = (prov, str(ev["session_id"]))
            sb = today_by_session.setdefault(
                sk,
                {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0, "requests": 0},
            )
            sb["input"] += inp
            sb["output"] += out
            sb["cache_read"] += cr
            sb["cache_write"] += cw
            sb["total"] += tot
            sb["requests"] += 1

        if ts_ms >= five_min_ago_ms:
            recent_5m_tokens += tot
            sk = (prov, str(ev["session_id"]))
            recent5m_by_session[sk] = recent5m_by_session.get(sk, 0) + tot

        mname = str(ev.get("model") or "unknown")
        mb = by_model.setdefault(
            mname,
            {
                "provider": Provider.CLAUDE.value,
                "model": mname,
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "total_tokens": 0,
            },
        )
        mb["requests"] += 1
        mb["input_tokens"] += inp
        mb["output_tokens"] += out
        mb["cache_read_tokens"] += cr
        mb["cache_write_tokens"] += cw
        mb["total_tokens"] += tot

    res = {
        "hourly": hourly,
        "daily_7d": [daily_map[k] for k in daily_keys],
        "by_model": sorted(by_model.values(), key=lambda x: -x["total_tokens"]),
        "today_by_session": today_by_session,
        "recent5m_by_session": recent5m_by_session,
        "today_tokens": today_tokens,
        "today_input": today_input,
        "today_output": today_output,
        "today_cache_read": today_cache_read,
        "today_cache_write": today_cache_write,
        "today_requests": today_requests,
        "week_tokens": week_tokens,
        "week_requests": week_requests,
        "recent_5m_tokens": recent_5m_tokens,
    }
    if len(_ANALYTICS_CACHE) > 64:
        _ANALYTICS_CACHE.clear()
    _ANALYTICS_CACHE[cache_key] = res
    return res


def build_overview_and_trends(
    db: CCDashDB,
    sessions: list[Session],
    *,
    project_key: Optional[str] = None,
    provider: Optional[str] = None,
    allowed_session_ids: Optional[frozenset[str]] = None,
    now_ts: Optional[float] = None,
) -> dict[str, Any]:
    del provider  # 仅支持 Claude Code
    now_s = now_ts if now_ts is not None else time.time()
    now_dt = datetime.fromtimestamp(now_s)
    today_start_dt = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_ms = int(today_start_dt.timestamp() * 1000)
    seven_days_start_dt = today_start_dt - timedelta(days=6)
    seven_days_start_ms = int(seven_days_start_dt.timestamp() * 1000)
    five_min_ago_ms = int((now_s - 300) * 1000)

    agg = _aggregate_events_cached(
        db,
        seven_days_start_dt=seven_days_start_dt,
        seven_days_start_ms=seven_days_start_ms,
        today_start_ms=today_start_ms,
        five_min_ago_ms=five_min_ago_ms,
        project_key=project_key,
        allowed_session_ids=allowed_session_ids,
    )
    hourly = agg["hourly"]
    daily_7d = agg["daily_7d"]
    by_model_list = agg["by_model"]
    today_by_session = agg["today_by_session"]
    recent5m_by_session = agg["recent5m_by_session"]
    today_tokens = agg["today_tokens"]
    today_input = agg["today_input"]
    today_output = agg["today_output"]
    today_cache_read = agg["today_cache_read"]
    today_cache_write = agg["today_cache_write"]
    today_requests = agg["today_requests"]
    recent_5m_tokens = agg["recent_5m_tokens"]

    cache_denom = today_input + today_cache_read + today_cache_write
    cache_hit_pct: Optional[float] = (
        round((today_cache_read / cache_denom) * 100.0, 1) if cache_denom > 0 else None
    )

    ctx_ratios: list[float] = []
    max_ctx_tokens = 0
    for s in sessions:
        if s.provider != Provider.CLAUDE.value or s.is_trashed:
            continue
        if project_key and s.project_key != project_key:
            continue
        if allowed_session_ids is not None and s.session_id not in allowed_session_ids:
            continue
        if s.usage.context_tokens and s.usage.context_window and s.usage.context_window > 0:
            if s.is_online or s.has_today_activity:
                ctx_ratios.append(min(100.0, (s.usage.context_tokens / s.usage.context_window) * 100.0))
                max_ctx_tokens = max(max_ctx_tokens, s.usage.context_tokens)

    filtered_sessions = [
        s
        for s in sessions
        if s.provider == Provider.CLAUDE.value
        and not s.is_trashed
        and (not project_key or s.project_key == project_key)
        and (allowed_session_ids is None or s.session_id in allowed_session_ids)
    ]

    claude_count = len(filtered_sessions)
    online_count = sum(1 for s in filtered_sessions if s.is_online)
    working_count = sum(1 for s in filtered_sessions if s.status == RuntimeStatus.WORKING)
    waiting_count = sum(1 for s in filtered_sessions if s.status == RuntimeStatus.WAITING)
    unread_count = sum(1 for s in filtered_sessions if s.is_unread)
    today_billed_sessions = len(today_by_session)

    return {
        "overview": {
            "today_tokens": today_tokens,
            "today_input_tokens": today_input,
            "today_output_tokens": today_output,
            "today_cache_read_tokens": today_cache_read,
            "today_cache_write_tokens": today_cache_write,
            "today_requests": today_requests,
            "today_billed_sessions": today_billed_sessions,
            "week_tokens": agg["week_tokens"],
            "week_requests": agg["week_requests"],
            "recent_5m_tokens": recent_5m_tokens,
            "claude_sessions": claude_count,
            "online_sessions": online_count,
            "working_count": working_count,
            "waiting_count": waiting_count,
            "unread_count": unread_count,
            "cache_hit_pct": cache_hit_pct,
            "avg_context_pct": round(sum(ctx_ratios) / len(ctx_ratios), 1) if ctx_ratios else None,
            "max_context_pct": round(max(ctx_ratios), 1) if ctx_ratios else None,
            "max_context_tokens": max_ctx_tokens or None,
        },
        "hourly": hourly,
        "daily_7d": daily_7d,
        "by_model": by_model_list,
        "today_by_session": today_by_session,
        "recent5m_by_session": recent5m_by_session,
        "accounting_notes": {
            "claude": "Claude Code 从 ~/.claude/projects/*/*.jsonl 的 assistant.message.usage 读取，按 message.id 去重累加，防止流式多行重复统计。total = input + output + cache_read + cache_write。",
        },
    }


def aggregate_projects(sessions: list[Session]) -> list[Project]:
    """按工程根目录聚合 Claude 项目视图并计算 Token 占比。"""
    buckets: dict[str, Project] = {}
    for s in sessions:
        if s.provider != Provider.CLAUDE.value or s.is_trashed:
            continue
        p = buckets.get(s.project_key)
        if p is None:
            p = Project(
                project_key=s.project_key,
                name=s.project_name,
                cwd=s.cwd,
                git_branch=s.git_branch,
            )
            buckets[s.project_key] = p
        p.total_sessions += 1
        p.claude_sessions += 1
        if s.is_online:
            p.online_sessions += 1
        if s.status == RuntimeStatus.WORKING:
            p.working_count += 1
        elif s.status == RuntimeStatus.WAITING:
            p.waiting_count += 1
        if s.is_unread:
            p.unread_count += 1
        p.today_tokens += int(s.today_usage.total_tokens or 0)
        p.total_tokens += int(s.usage.total_tokens or 0)
        p.recent_5m_tokens += int(s.recent_5m_tokens or 0)
        p.last_activity_ms = max(p.last_activity_ms, s.last_activity_ms)
        if not p.git_branch and s.git_branch:
            p.git_branch = s.git_branch
        p.session_keys.append(s.stable_key)

    projects = list(buckets.values())
    total_today = sum(p.today_tokens for p in projects)
    total_all = sum(p.total_tokens for p in projects)
    denom = total_today if total_today > 0 else total_all
    for p in projects:
        val = p.today_tokens if total_today > 0 else p.total_tokens
        p.token_share_pct = round((val / denom) * 100.0, 1) if denom > 0 else 0.0

    projects.sort(
        key=lambda p: (
            -(p.working_count + p.waiting_count),
            -p.unread_count,
            -p.today_tokens,
            -p.online_sessions,
            -p.last_activity_ms,
        )
    )
    return projects
