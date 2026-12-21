"""测试 T02, T03, T04, T05, T06, T19：双 Provider 全量发现、身份核验、零 Token、待关联、Token 去重与统计隔离。"""

from __future__ import annotations

import time
from pathlib import Path

from ccdash.core.proc_scan import ProcInfo
from ccdash.core.service import CCDashService
from ccdash.models import RuntimeStatus
from ccdash.tmux_ctrl.server import TmuxPaneInfo

from conftest import DummyTmux, make_claude_session_reg, make_codex_sqlite_fixtures, write_jsonl


def test_t02_t03_t04_claude_and_codex_full_discovery_same_project(isolated_config):
    """同一工程同时存在多个 Claude 与 Codex（含原生非托管、托管 tmux、历史 SQLite、守护进程过滤）。"""
    now_ms = int(time.time() * 1000)
    proj = "/home/user/projects/alpha"

    # Claude 会话 1（托管在 tmux pane %1，工作中）
    sid_c1 = "claude-sid-1111-aaaa"
    make_claude_session_reg(isolated_config.claude_dir, pid=2001, proc_start="90001", session_id=sid_c1, cwd=proj, status="busy", started_at_ms=now_ms)
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-home-user-projects-alpha" / f"{sid_c1}.jsonl",
        [
            {"type": "user", "uuid": "u1", "sessionId": sid_c1, "cwd": proj, "gitBranch": "main", "timestamp": now_ms - 5000, "message": {"role": "user", "content": "帮我重构登录模块"}},
            {"type": "assistant", "uuid": "a1", "sessionId": sid_c1, "cwd": proj, "timestamp": now_ms - 1000, "message": {"id": "msg_1", "role": "assistant", "model": "claude-sonnet", "stop_reason": "end_turn", "content": [{"type": "text", "text": "已完成重构"}], "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 100}}},
        ],
    )

    # Claude 会话 2（普通 VS Code SSH 非托管终端，等待人工确认）
    sid_c2 = "claude-sid-2222-bbbb"
    make_claude_session_reg(isolated_config.claude_dir, pid=2002, proc_start="90002", session_id=sid_c2, cwd=proj, status="waiting", started_at_ms=now_ms)

    # Codex 会话 1（原生运行中，持有 thread-writer-locks，在 tmux pane %2）
    sid_x1 = "01000000-1111-7222-8333-444444444444"
    write_jsonl(
        isolated_config.codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T00-00-00-{sid_x1}.jsonl",
        [
            {"timestamp": now_ms - 6000, "type": "session_meta", "payload": {"id": sid_x1, "cwd": proj}},
            {"timestamp": now_ms - 5500, "type": "event_msg", "payload": {"type": "task_started", "model_context_window": 258400}},
            {"timestamp": now_ms - 5000, "type": "response_item", "payload": {"type": "message", "role": "user", "id": "xm1", "content": [{"type": "input_text", "text": "优化查询索引"}]}},
            {"timestamp": now_ms - 2000, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "xm2", "status": "completed", "content": [{"type": "output_text", "text": "已新增联合索引"}]}},
            {"timestamp": now_ms - 1500, "type": "token_usage_record", "payload": {"response_id": "resp_1", "model": "gpt-6.2-sol", "usage": {"input_tokens": 20000, "cached_input_tokens": 12000, "cache_write_input_tokens": 0, "output_tokens": 300, "reasoning_output_tokens": 50, "total_tokens": 20300}}},
            {"timestamp": now_ms - 1000, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1", "last_agent_message": "已新增联合索引"}},
        ],
    )

    # Codex 历史会话（rollout 已清理，仅存 state_5.sqlite + thread_history_1.sqlite）
    sid_x_hist = "01999999-1111-2222-3333-444444444444"
    make_codex_sqlite_fixtures(
        isolated_config.codex_dir,
        threads=[{"id": sid_x_hist, "cwd": proj, "title": "旧历史线程", "tokens_used": 8888, "updated_at_ms": now_ms - 86400_000 * 3, "model": "gpt-5"}],
        items=[
            {"thread_id": sid_x_hist, "item_id": "i1", "ordinal": 1, "created_at_ms": now_ms - 86400_000 * 3, "item_type": "userMessage", "item_json": {"content": [{"type": "input_text", "text": "历史问题"}]}},
            {"thread_id": sid_x_hist, "item_id": "i2", "ordinal": 2, "created_at_ms": now_ms - 86400_000 * 3 + 1000, "item_type": "agentMessage", "item_json": {"text": "历史回答"}},
        ],
    )

    # 待关联 Codex 进程（未打开锁文件，不能猜测匹配！）+ 背景 app-server（必须过滤！）
    procs = [
        ProcInfo(pid=2001, ppid=100, state="S", proc_start="90001", tty="/dev/pts/10", cwd=proj, cmdline="claude", argv=["claude"]),
        ProcInfo(pid=2002, ppid=101, state="S", proc_start="90002", tty="/dev/pts/99", cwd=proj, cmdline="claude", argv=["claude"]),
        ProcInfo(pid=3000, ppid=102, state="S", proc_start="90003", tty="/dev/pts/11", cwd=proj, cmdline="node /home/user/.bun/bin/codex", argv=["node", "/home/user/.bun/bin/codex"]),
        ProcInfo(pid=3001, ppid=3000, state="S", proc_start="90004", tty="/dev/pts/11", cwd=proj, cmdline="/vendor/bin/codex", argv=["/vendor/bin/codex"], open_fds=[f"/home/user/.codex/thread-writer-locks/{sid_x1}.lock"]),
        ProcInfo(pid=3005, ppid=105, state="S", proc_start="90005", tty="/dev/pts/50", cwd=proj, cmdline="/usr/bin/codex", argv=["/usr/bin/codex"], open_fds=[]),
        ProcInfo(pid=3999, ppid=1, state="S", proc_start="90099", tty=None, cwd=proj, cmdline="codex app-server --managed-daemon", argv=["codex", "app-server", "--managed-daemon"]),
    ]

    tmux = DummyTmux(
        socket=isolated_config.tmux_socket,
        panes=[
            TmuxPaneInfo("cc-alpha-1", "0", "%1", "/dev/pts/10", 2001, "claude", proj),
            TmuxPaneInfo("cx-alpha-1", "0", "%2", "/dev/pts/11", 3001, "codex", proj),
        ],
    )
    svc = CCDashService(isolated_config, proc_scanner=lambda: procs, tmux_controller=tmux)
    sessions = svc.refresh(full_history=True)

    by_id = {(s.provider, s.session_id): s for s in sessions}
    # 1. Claude 托管会话：可发现 + 可读 + 可跳，状态=工作
    c1 = by_id[("claude", sid_c1)]
    assert c1.status == RuntimeStatus.WORKING
    assert c1.can_read and c1.can_jump
    assert c1.terminal.tmux_pane == "%1"

    # 2. Claude 非托管零 Token 在线会话 (T06)：可发现 + 等待 + 只读不可跳
    c2 = by_id[("claude", sid_c2)]
    assert c2.is_online and c2.status == RuntimeStatus.WAITING
    assert not c2.can_jump and "普通 SSH / VS Code" in c2.jump_reason
    assert c2.usage.total_tokens == 0

    # 3. Codex 托管会话（wrapper + child 折叠为 1 个）：可发现 + 可读 + 可跳 + 空闲 + 未读
    x1 = by_id[("codex", sid_x1)]
    assert x1.is_online and x1.status == RuntimeStatus.IDLE and x1.is_unread
    assert x1.can_read and x1.can_jump and x1.terminal.tmux_pane == "%2"

    # 4. Codex 历史 SQLite 会话：可发现 + 可读（历史 SQLite）+ 关闭 + total_tokens=8888 而 input_tokens=None
    xh = by_id[("codex", sid_x_hist)]
    assert xh.status == RuntimeStatus.CLOSED and xh.can_read and not xh.can_jump
    assert xh.usage.total_tokens == 8888 and xh.usage.input_tokens is None
    hist_msgs, _ = svc.get_messages("codex", sid_x_hist)
    assert [m.text for m in hist_msgs] == ["历史问题", "历史回答"]

    # 5. 待关联 Codex 进程存在且明确标记 is_unlinked，app-server 守护进程被过滤
    unlinked = [s for s in sessions if s.is_unlinked]
    assert len(unlinked) == 1 and unlinked[0].runtime.pid == 3005
    assert not unlinked[0].can_jump and unlinked[0].status == RuntimeStatus.UNKNOWN

    # 6. Doctor 自检反映过滤掉的守护进程和待关联进程
    doc = svc.doctor()
    assert doc["discovery"]["os_codex_daemon_procs_ignored"] == 1
    assert doc["discovery"]["unlinked_processes"] == 1
    assert doc["discovery"]["jumpable_sessions"] == 2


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


def test_t19_token_dedup_and_statistical_isolation(isolated_config):
    """验证 Claude 流式多行同 message.id 去重、Codex token_usage_record/token_count 去重，且零 Token 行不扭曲统计。"""
    now_ms = int(time.time() * 1000)
    # Claude: 同一 msg_dup 出现 3 次，必须只算一次 (1000 + 200 + 500 + 0 = 1700)
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-p1" / "c-dedup.jsonl",
        [
            {"type": "assistant", "uuid": "a1", "sessionId": "c-dedup", "cwd": "/p1", "timestamp": now_ms, "message": {"id": "msg_dup", "model": "claude-4", "stop_reason": None, "content": [{"type": "text", "text": "前半"}], "usage": {"input_tokens": 1000, "output_tokens": 50, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 0}}},
            {"type": "assistant", "uuid": "a2", "sessionId": "c-dedup", "cwd": "/p1", "timestamp": now_ms + 100, "message": {"id": "msg_dup", "model": "claude-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完整"}], "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 0}}},
            {"type": "assistant", "uuid": "a3", "sessionId": "c-dedup", "cwd": "/p1", "timestamp": now_ms + 200, "message": {"id": "msg_dup", "model": "claude-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完整"}], "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 500, "cache_creation_input_tokens": 0}}},
        ],
    )
    # Codex: 旧格式连续 3 条重复累计 token_count (2000 -> 2000 -> 3500)，总计必须严格等于 3500！
    write_jsonl(
        isolated_config.codex_dir / "sessions" / "2026" / "12" / "22" / "rollout-2026-12-22T01-00-00-01000000-0000-0000-0000-000000000001.jsonl",
        [
            {"timestamp": now_ms, "type": "session_meta", "payload": {"id": "01000000-0000-0000-0000-000000000001", "cwd": "/p1"}},
            {"timestamp": now_ms + 10, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 1800, "cached_input_tokens": 0, "output_tokens": 200, "total_tokens": 2000}, "last_token_usage": {"input_tokens": 1800, "output_tokens": 200, "total_tokens": 2000}}}},
            {"timestamp": now_ms + 20, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 1800, "cached_input_tokens": 0, "output_tokens": 200, "total_tokens": 2000}, "last_token_usage": {"input_tokens": 1800, "output_tokens": 200, "total_tokens": 2000}}}},
            {"timestamp": now_ms + 30, "type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 3100, "cached_input_tokens": 500, "output_tokens": 400, "total_tokens": 3500}, "last_token_usage": {"input_tokens": 1300, "output_tokens": 200, "total_tokens": 1500}}}},
        ],
    )

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    svc.refresh()
    ov_before = svc.get_analytics()["overview"]
    assert ov_before["today_tokens"] == 1700 + 3500
    assert ov_before["today_requests"] == 3  # 1 claude + 2 codex deltas
    assert ov_before["today_billed_sessions"] == 2

    # 新增一个零 Token 在线会话：验证列表增加但统计数不变！
    make_claude_session_reg(isolated_config.claude_dir, pid=8888, proc_start="777", session_id="zero-tok-online", cwd="/p1", status="idle", started_at_ms=now_ms)
    svc2 = CCDashService(
        isolated_config,
        proc_scanner=lambda: [ProcInfo(pid=8888, ppid=1, state="S", proc_start="777", tty="/dev/pts/88", cwd="/p1", cmdline="claude", argv=["claude"])],
        tmux_controller=DummyTmux(),
    )
    sessions2 = svc2.refresh()
    ov_after = svc2.get_analytics()["overview"]
    assert len(sessions2) == 3
    assert ov_after["today_tokens"] == ov_before["today_tokens"]
    assert ov_after["today_requests"] == ov_before["today_requests"]
    assert ov_after["today_billed_sessions"] == ov_before["today_billed_sessions"]


def test_pid_reuse_rejected_as_conflict(isolated_config):
    """T15：登记 procStart 与实时 /proc starttime 不一致时判定为 PID 复用冲突，禁止关联和跳转。"""
    make_claude_session_reg(isolated_config.claude_dir, pid=5555, proc_start="11111", session_id="old-sid", cwd="/p1", status="idle")
    procs = [ProcInfo(pid=5555, ppid=1, state="S", proc_start="99999", tty="/dev/pts/5", cwd="/p1", cmdline="claude", argv=["claude"])]
    tmux = DummyTmux(panes=[TmuxPaneInfo("cc-p1", "0", "%5", "/dev/pts/5", 5555, "claude", "/p1")])
    svc = CCDashService(isolated_config, proc_scanner=lambda: procs, tmux_controller=tmux)
    sessions = svc.refresh()
    assert len(sessions) == 1
    assert sessions[0].is_unlinked
    assert not sessions[0].can_jump
    assert "PID 复用" in sessions[0].runtime.association_reason
