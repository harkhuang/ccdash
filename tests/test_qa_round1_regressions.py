"""Round-1 QA 专项回归测试：覆盖 T03 固定集与增量边界、T07 回读不一致回滚、T09 缩放/非DASH透传、T11 控制字符与 HTML 安全。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from ccdash.core.proc_scan import ProcInfo
from ccdash.core.service import CCDashService
from ccdash.models import RuntimeStatus
from ccdash.tmux_ctrl.server import TmuxClientInfo, TmuxPaneInfo
from ccdash.web.api import create_app

from conftest import DummyTmux, make_claude_session_reg, write_jsonl


def test_t03_incremental_codex_100_150_150_and_unlinked_proc(isolated_config):
    """第 3 节增量样本：Codex 累计计数器 100 -> 150 -> 150 累计必为 150；Claude 多块不重复算；无 sid 进程列为待关联不归并同目录会话。"""
    now_ms = int(time.time() * 1000)
    proj = "/workspace/IncTest"

    # Codex 100 -> 150 -> 150
    xsid = "01777777-1111-7222-8333-000000000001"
    write_jsonl(
        isolated_config.codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T09-00-00-{xsid}.jsonl",
        [
            {"timestamp": now_ms, "type": "session_meta", "payload": {"id": xsid, "cwd": proj}},
            {"timestamp": now_ms + 100, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 80, "output_tokens": 20, "total_tokens": 100}}}},
            {"timestamp": now_ms + 200, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}}}},
            {"timestamp": now_ms + 300, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}}}},
        ],
    )

    # Claude 同一逻辑消息 3 块输出（应只计 1 次 = 600）
    csid = "claude-multiblock-0001"
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-workspace-IncTest" / f"{csid}.jsonl",
        [
            {"type": "assistant", "uuid": "a1", "sessionId": csid, "cwd": proj, "timestamp": now_ms + 10, "message": {"id": "m_same", "model": "claude-4", "stop_reason": None, "content": [{"type": "text", "text": "段1"}], "usage": {"input_tokens": 500, "output_tokens": 30}}},
            {"type": "assistant", "uuid": "a2", "sessionId": csid, "cwd": proj, "timestamp": now_ms + 20, "message": {"id": "m_same", "model": "claude-4", "stop_reason": None, "content": [{"type": "text", "text": "段2"}], "usage": {"input_tokens": 500, "output_tokens": 70}}},
            {"type": "assistant", "uuid": "a3", "sessionId": csid, "cwd": proj, "timestamp": now_ms + 30, "message": {"id": "m_same", "model": "claude-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "段3"}], "usage": {"input_tokens": 500, "output_tokens": 100}}},
        ],
    )

    # 同目录添加一个无可靠 sid 的存活 Codex 进程：必须列为待关联，绝不归到已有 xsid！
    procs = [
        ProcInfo(pid=7777, ppid=1, state="S", proc_start="77771", tty="/dev/pts/77", cwd=proj, cmdline="/usr/bin/codex", argv=["/usr/bin/codex"], open_fds=[]),
    ]
    svc = CCDashService(isolated_config, proc_scanner=lambda: procs, tmux_controller=DummyTmux())
    sessions = svc.refresh(full_history=True)

    cx = svc.get_session("codex", xsid)
    cc = svc.get_session("claude", csid)
    assert cx.usage.total_tokens == 150
    assert cc.usage.total_tokens == 600
    assert svc.get_analytics()["overview"]["today_tokens"] == 750
    unlinked = [s for s in sessions if s.is_unlinked]
    assert len(unlinked) == 1 and unlinked[0].runtime.pid == 7777
    assert cx.is_online is False  # 绝没有错误把待关联进程归到同目录已有 xsid！


def test_codex_sqlite_no_300_limit_truncation(isolated_config):
    """回归 D01：超过 300 条 Codex SQLite 历史会话（420 条）全部发现，不再被 LIMIT 300 截断。"""
    con = sqlite3.connect(str(isolated_config.codex_dir / "state_5.sqlite"))
    con.execute(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER,
            created_at_ms INTEGER, updated_at_ms INTEGER, cwd TEXT, title TEXT,
            preview TEXT, first_user_message TEXT, tokens_used INTEGER, git_branch TEXT,
            model TEXT, archived INTEGER DEFAULT 0
        )
        """
    )
    now_ms = int(time.time() * 1000)
    for i in range(420):
        ts = now_ms - i * 60_000
        con.execute(
            "INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"01lim000-0000-7000-8000-{i:012d}", "", ts // 1000, ts // 1000, ts, ts, "/workspace/Many", f"T{i}", f"P{i}", f"U{i}", 100, "main", "gpt-5", 0),
        )
    con.commit()
    con.close()

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    sessions = svc.refresh(full_history=True)
    assert len(sessions) == 420
