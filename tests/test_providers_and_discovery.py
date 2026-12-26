"""Claude Code 全量发现、身份核验、零 Token、待关联、Token 去重与统计隔离测试。"""

from __future__ import annotations

import time

from ccdash.core.proc_scan import ProcInfo
from ccdash.core.service import CCDashService
from ccdash.models import RuntimeStatus, TokenEvent
from ccdash.tmux_ctrl.server import TmuxPaneInfo

from conftest import DummyTmux, make_claude_session_reg, write_jsonl


def test_claude_full_discovery_same_project(isolated_config):
    """同一工程同时存在多个 Claude（共享 tmux、普通非共享终端、待关联进程、守护进程忽略）。"""
    now_ms = int(time.time() * 1000)
    proj = "/home/user/projects/alpha"

    # Claude 会话 1（运行在共享 tmux pane %1，工作中）
    sid_c1 = "claude-sid-1111-aaaa"
    make_claude_session_reg(isolated_config.claude_dir, pid=2001, proc_start="90001", session_id=sid_c1, cwd=proj, status="busy", started_at_ms=now_ms)
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-home-user-projects-alpha" / f"{sid_c1}.jsonl",
        [
            {"type": "user", "uuid": "u1", "sessionId": sid_c1, "cwd": proj, "gitBranch": "main", "timestamp": now_ms - 5000, "message": {"role": "user", "content": "帮我重构登录模块"}},
            {"type": "assistant", "uuid": "a1", "sessionId": sid_c1, "cwd": proj, "timestamp": now_ms - 1000, "message": {"id": "msg_1", "role": "assistant", "model": "claude-sonnet", "stop_reason": "end_turn", "content": [{"type": "text", "text": "已完成重构"}], "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 100}}},
        ],
    )

    # Claude 会话 2（普通 SSH 非共享终端，等待人工确认）
    sid_c2 = "claude-sid-2222-bbbb"
    make_claude_session_reg(isolated_config.claude_dir, pid=2002, proc_start="90002", session_id=sid_c2, cwd=proj, status="waiting", started_at_ms=now_ms)

    # 待关联 Claude 进程（尚未写入 <pid>.json）+ 非 Claude 进程（必须忽略！）
    procs = [
        ProcInfo(pid=2001, ppid=100, state="S", proc_start="90001", tty="/dev/pts/10", cwd=proj, cmdline="claude", argv=["claude"]),
        ProcInfo(pid=2002, ppid=101, state="S", proc_start="90002", tty="/dev/pts/99", cwd=proj, cmdline="claude", argv=["claude"]),
        ProcInfo(pid=2005, ppid=105, state="S", proc_start="90005", tty="/dev/pts/50", cwd=proj, cmdline="claude", argv=["claude"]),
        ProcInfo(pid=3999, ppid=1, state="S", proc_start="90099", tty=None, cwd=proj, cmdline="codex app-server", argv=["codex", "app-server"]),
    ]

    tmux = DummyTmux(
        socket=isolated_config.tmux_socket,
        panes=[TmuxPaneInfo("cc-alpha-1", "0", "%1", "/dev/pts/10", 2001, "claude", proj)],
    )
    svc = CCDashService(isolated_config, proc_scanner=lambda: procs, tmux_controller=tmux)
    sessions = svc.refresh(full_history=True)

    assert all(s.provider == "claude" for s in sessions)
    by_id = {(s.provider, s.session_id): s for s in sessions}

    c1 = by_id[("claude", sid_c1)]
    assert c1.status == RuntimeStatus.WORKING
    assert c1.can_read and c1.can_jump
    assert c1.terminal.tmux_pane == "%1"

    c2 = by_id[("claude", sid_c2)]
    assert c2.is_online and c2.status == RuntimeStatus.WAITING
    assert not c2.can_jump and "普通 SSH / VS Code" in c2.jump_reason
    assert c2.usage.total_tokens == 0

    unlinked = [s for s in sessions if s.is_unlinked]
    assert len(unlinked) == 1 and unlinked[0].runtime.pid == 2005
    assert not unlinked[0].can_jump and unlinked[0].status == RuntimeStatus.UNKNOWN
    assert sum(1 for x in sessions if x.can_jump) == 1


def test_t05_different_projects_same_name_no_collision(isolated_config):
    """不同工程下存在同名目录/同名会话标题，按完整 project_key 和完整 sid 精确隔离。"""
    now_ms = int(time.time() * 1000)
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-work-a-app" / "sameprefix-1111.jsonl",
        [{"type": "user", "uuid": "u1", "sessionId": "sameprefix-1111", "cwd": "/work/teamA/app", "timestamp": now_ms, "message": {"role": "user", "content": "修 bug"}}],
    )
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-work-b-app" / "sameprefix-2222.jsonl",
        [{"type": "user", "uuid": "u2", "sessionId": "sameprefix-2222", "cwd": "/work/teamB/app", "timestamp": now_ms, "message": {"role": "user", "content": "修 bug"}}],
    )
    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    sessions = svc.refresh()
    assert len(sessions) == 2
    assert {s.project_key for s in sessions} == {"/work/teamA/app", "/work/teamB/app"}
    assert len(svc._last_projects) == 2


def test_t19_token_dedup_and_claude_only_statistical_isolation(isolated_config):
    """验证 Claude 流式多行同 message.id 去重、忽略数据库中非 Claude 残留记录，且零 Token 行不扭曲统计。"""
    now_ms = int(time.time() * 1000)
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-p1" / "c-dedup.jsonl",
        [
            {"type": "assistant", "uuid": "a1", "sessionId": "c-dedup", "cwd": "/p1", "timestamp": now_ms, "message": {"id": "msg_dup", "model": "claude-4", "stop_reason": None, "content": [{"type": "text", "text": "前半"}], "usage": {"input_tokens": 1000, "output_tokens": 50, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 0}}},
            {"type": "assistant", "uuid": "a2", "sessionId": "c-dedup", "cwd": "/p1", "timestamp": now_ms + 100, "message": {"id": "msg_dup", "model": "claude-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完整"}], "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 0}}},
            {"type": "assistant", "uuid": "a3", "sessionId": "c-dedup", "cwd": "/p1", "timestamp": now_ms + 200, "message": {"id": "msg_dup", "model": "claude-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完整"}], "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 0}}},
        ],
    )

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    # 模拟历史数据库里曾留下过旧的 codex 事件，统计引擎必须 100% 排除非 claude 事件
    svc.db.upsert_token_events(
        [
            TokenEvent(
                provider="codex",
                session_id="legacy-codex",
                event_id="resp_legacy",
                timestamp_ms=now_ms,
                model="gpt-5",
                input_tokens=9000,
                output_tokens=1000,
                total_tokens=10000,
                project_key="/p1",
            )
        ]
    )

    svc.refresh()
    analytics = svc.get_analytics()
    ov_before = analytics["overview"]
    assert ov_before["today_tokens"] == 1700
    assert ov_before["today_requests"] == 1
    assert ov_before["today_billed_sessions"] == 1
    assert all(m["provider"] == "claude" for m in analytics["by_model"])

    # 新增一个零 Token 在线会话：验证列表增加但统计数不变！
    make_claude_session_reg(isolated_config.claude_dir, pid=8888, proc_start="777", session_id="zero-tok-online", cwd="/p1", status="idle", started_at_ms=now_ms)
    svc2 = CCDashService(
        isolated_config,
        proc_scanner=lambda: [ProcInfo(pid=8888, ppid=1, state="S", proc_start="777", tty="/dev/pts/88", cwd="/p1", cmdline="claude", argv=["claude"])],
        tmux_controller=DummyTmux(),
    )
    sessions2 = svc2.refresh()
    ov_after = svc2.get_analytics()["overview"]
    assert len(sessions2) == 2
    assert ov_after["today_tokens"] == ov_before["today_tokens"]
    assert ov_after["today_requests"] == ov_before["today_requests"]
    assert ov_after["today_billed_sessions"] == ov_before["today_billed_sessions"]


def test_pid_reuse_rejected_as_conflict(isolated_config):
    """登记 procStart 与实时 /proc starttime 不一致时判定为 PID 复用冲突，禁止关联和共享绑定。"""
    make_claude_session_reg(isolated_config.claude_dir, pid=5555, proc_start="11111", session_id="old-sid", cwd="/p1", status="idle")
    procs = [ProcInfo(pid=5555, ppid=1, state="S", proc_start="99999", tty="/dev/pts/5", cwd="/p1", cmdline="claude", argv=["claude"])]
    tmux = DummyTmux(panes=[TmuxPaneInfo("cc-p1", "0", "%5", "/dev/pts/5", 5555, "claude", "/p1")])
    svc = CCDashService(isolated_config, proc_scanner=lambda: procs, tmux_controller=tmux)
    sessions = svc.refresh()
    assert len(sessions) == 1
    assert sessions[0].is_unlinked
    assert not sessions[0].can_jump
    assert "PID 复用" in sessions[0].runtime.association_reason
