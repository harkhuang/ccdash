"""Antigravity CLI (`agy`) Provider、默认启动参数、TUI/Web 展示与双向发送安全检测测试。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from ccdash.core.proc_scan import ProcInfo
from ccdash.core.sender import analyze_pane_screen
from ccdash.core.service import CCDashService
from ccdash.models import Provider, RuntimeStatus
from ccdash.providers.agy import AgyProvider
from ccdash.tmux_ctrl.launcher import start_managed_session
from ccdash.tmux_ctrl.server import TmuxPaneInfo
from ccdash.tui.app import CCDashTUI
from ccdash.tui.input_parser import InputEvent
from ccdash.web.api import create_app
from conftest import DummyTmux, write_jsonl


def _make_agy_summaries_db(agy_dir: Path, rows: list[dict[str, Any]]) -> None:
    db_path = agy_dir / "conversation_summaries.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            preview TEXT NOT NULL DEFAULT '',
            step_count INTEGER NOT NULL DEFAULT 0,
            last_modified_time TEXT NOT NULL DEFAULT '',
            workspace_uris TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            parent_conversation_id TEXT NOT NULL DEFAULT '',
            nesting_depth INTEGER NOT NULL DEFAULT 0,
            not_fully_idle INTEGER NOT NULL DEFAULT 0,
            killed INTEGER NOT NULL DEFAULT 0,
            last_user_input_time TEXT NOT NULL DEFAULT '',
            app_data_dir TEXT NOT NULL DEFAULT ''
        )
        """
    )
    for r in rows:
        con.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                r["conversation_id"],
                r.get("title", ""),
                r.get("preview", ""),
                r.get("step_count", 0),
                r.get("last_modified_time", ""),
                r.get("workspace_uris", ""),
                r.get("status", ""),
                r.get("parent_conversation_id", ""),
                r.get("nesting_depth", 0),
                r.get("not_fully_idle", 0),
                r.get("killed", 0),
                r.get("last_user_input_time", ""),
                r.get("app_data_dir", "antigravity-cli"),
            ),
        )
    con.commit()
    con.close()


def test_agy_process_discovery_and_filtering(isolated_config):
    agy_dir = isolated_config.agy_dir
    provider = AgyProvider(agy_dir)

    cid1 = "0acc726c-83a2-403f-9ee8-4257eca11cf1"
    cid2 = "44e3c44d-38fa-4cc5-a5cb-a9863b0fd88a"
    procs = [
        # 1. 通过 presence/*.lock 精确关联的交互 agy
        ProcInfo(
            pid=1001,
            ppid=1,
            state="S",
            proc_start="111",
            tty="/dev/pts/11",
            cwd="/home/dev/ccdash",
            cmdline="agy --dangerously-skip-permissions",
            argv=["agy", "--dangerously-skip-permissions"],
            open_fds=[
                "/dev/pts/11",
                f"{agy_dir}/presence/{cid1}.lock",
            ],
        ),
        # 2. 通过 conversations/*.db 回退关联的交互 agy
        ProcInfo(
            pid=1002,
            ppid=1,
            state="S",
            proc_start="222",
            tty="/dev/pts/12",
            cwd="/home/dev/app",
            cmdline="/home/dev/.local/bin/agy --dangerously-skip-permissions",
            argv=["/home/dev/.local/bin/agy", "--dangerously-skip-permissions"],
            open_fds=[
                "/dev/pts/12",
                f"{agy_dir}/conversations/{cid2}.db",
            ],
        ),
        # 3. 刚启动未打开锁文件的待关联实例
        ProcInfo(
            pid=1003,
            ppid=1,
            state="S",
            proc_start="333",
            tty="/dev/pts/13",
            cwd="/home/dev/newproj",
            cmdline="agy --dangerously-skip-permissions",
            argv=["agy", "--dangerously-skip-permissions"],
            open_fds=["/dev/pts/13"],
        ),
        # 4. 应过滤的非交互 / 后台进程
        ProcInfo(
            pid=2001,
            ppid=1,
            state="S",
            proc_start="444",
            tty=None,
            cwd="/home/dev",
            cmdline="/home/dev/.antigravity-hub-server/bin/language_server --standalone",
            argv=["/home/dev/.antigravity-hub-server/bin/language_server", "--standalone"],
        ),
        ProcInfo(
            pid=2002,
            ppid=1,
            state="S",
            proc_start="555",
            tty=None,
            cwd="/home/dev",
            cmdline="agy usage --json",
            argv=["agy", "usage", "--json"],
        ),
        ProcInfo(
            pid=2003,
            ppid=1,
            state="S",
            proc_start="666",
            tty=None,
            cwd="/home/dev",
            cmdline="agy --print hello",
            argv=["agy", "--print", "hello"],
        ),
    ]

    instances = provider.discover_runtime_instances(procs)
    assert len(instances) == 3
    by_pid = {i.pid: i for i in instances}

    assert by_pid[1001].session_id == cid1
    assert by_pid[1001].association_state == "verified"
    assert by_pid[1002].session_id == cid2
    assert by_pid[1002].association_state == "verified"
    assert by_pid[1003].session_id is None
    assert by_pid[1003].association_state == "unlinked"


def test_agy_sync_messages_tokens_and_fullstack_integration(isolated_config):
    agy_dir = isolated_config.agy_dir
    cid = "0acc726c-83a2-403f-9ee8-4257eca11cf1"
    sub_cid = "subagent-1111-2222-3333-444444444444"
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    tp = agy_dir / "brain" / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
    write_jsonl(
        tp,
        [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": now_iso,
                "content": "<USER_REQUEST>\n接入 agy 支持\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntime\n</ADDITIONAL_METADATA>",
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": now_iso,
                "model": "gemini-4-neon-high",
                "input_tokens": 1000,
                "cache_read_tokens": 2000,
                "output_tokens": 150,
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": '"/home/dev/ccdash/src/ccdash/cli.py"'}}
                ],
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "DONE",
                "created_at": now_iso,
                "content": "file content...",
            },
            {
                "step_index": 3,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": now_iso,
                "model": "gemini-4-neon-high",
                "input_tokens": 500,
                "cache_read_tokens": 3000,
                "output_tokens": 200,
                "content": "已完成 agy Provider 接入与验证。",
            },
        ],
    )
    # 子代理目录（应被跳过）
    sub_tp = agy_dir / "brain" / sub_cid / ".system_generated" / "logs" / "transcript_full.jsonl"
    write_jsonl(
        sub_tp,
        [
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": now_iso,
                "content": "subagent task",
            }
        ],
    )

    _make_agy_summaries_db(
        agy_dir,
        [
            {
                "conversation_id": cid,
                "title": "Add Agy Provider",
                "preview": "接入 agy 支持",
                "step_count": 4,
                "last_modified_time": now_iso,
                "workspace_uris": '["file:///home/dev/ccdash"]',
                "status": "CASCADE_RUN_STATUS_IDLE",
                "not_fully_idle": 0,
                "last_user_input_time": now_iso,
                "app_data_dir": "antigravity-cli",
            },
            {
                "conversation_id": sub_cid,
                "title": "Subagent",
                "parent_conversation_id": cid,
                "nesting_depth": 1,
                "workspace_uris": '["file:///home/dev/ccdash"]',
                "app_data_dir": "antigravity-cli",
            },
            {
                "conversation_id": "old-ide-session-12345678",
                "title": "Old IDE Session",
                "workspace_uris": '["file:///home/dev/old"]',
                "app_data_dir": "antigravity",
            },
        ],
    )

    procs = [
        ProcInfo(
            pid=3001,
            ppid=1,
            state="S",
            proc_start="999",
            tty="/dev/pts/20",
            cwd="/home/dev/ccdash",
            cmdline="agy --dangerously-skip-permissions",
            argv=["agy", "--dangerously-skip-permissions"],
            open_fds=["/dev/pts/20", f"{agy_dir}/presence/{cid}.lock"],
        )
    ]
    panes = [
        TmuxPaneInfo(
            session_name="ag-ccdash-123456",
            window_index="0",
            pane_id="%9",
            pane_tty="/dev/pts/20",
            pane_pid=3001,
            pane_current_command="agy",
            pane_current_path="/home/dev/ccdash",
        )
    ]
    svc = CCDashService(
        isolated_config,
        proc_scanner=lambda: procs,
        proc_verifier=lambda pid, ps: procs[0] if pid == 3001 and ps == "999" else None,
        tmux_controller=DummyTmux(socket=isolated_config.tmux_socket, panes=panes),
    )

    sessions = svc.refresh(full_history=True)
    agy_sessions = [s for s in sessions if s.provider == Provider.AGY.value]
    assert len(agy_sessions) == 1
    s = agy_sessions[0]
    assert s.session_id == cid
    assert s.cwd == "/home/dev/ccdash"
    assert s.project_name == "ccdash"
    assert s.is_online is True
    assert s.can_jump is True
    assert s.status == RuntimeStatus.IDLE
    assert s.is_unread is True
    assert s.model == "gemini-4-neon-high"
    # Token: step1=(1000+2000+150=3150) + step3=(500+3000+200=3700) = 6850
    assert s.usage.total_tokens == 6850
    assert s.usage.input_tokens == 1500
    assert s.usage.cache_read_tokens == 5000
    assert s.usage.output_tokens == 350
    assert s.usage.requests == 2
    assert s.tool_stats.get("read_file") == 1
    assert s.file_reads.get("/home/dev/ccdash/src/ccdash/cli.py") == 1

    # 二次刷新不应重复累加 Token
    sessions2 = svc.refresh(full_history=True)
    s2 = [x for x in sessions2 if x.provider == "agy"][0]
    assert s2.usage.total_tokens == 6850

    # 读取消息清洗结果
    msgs, meta = svc.get_messages("agy", cid)
    assert len(msgs) == 3
    assert msgs[0].role == "user"
    assert msgs[0].text == "接入 agy 支持"
    assert msgs[0].is_real_user_input is True
    assert msgs[1].role == "assistant"
    assert msgs[1].is_complete is False
    assert msgs[1].tool_calls[0].name == "read_file"
    assert msgs[2].role == "assistant"
    assert msgs[2].text == "已完成 agy Provider 接入与验证。"
    assert msgs[2].is_complete is True
    assert meta["status"] == "idle"

    # Doctor & Analytics & TUI & Web API 全链路
    doc = svc.doctor()
    assert doc["discovery"]["os_agy_procs"] == 1
    assert doc["discovery"]["agy_sessions"] == 1
    assert doc["discovery"]["agy_jumpable"] == 1
    assert doc["storage"]["agy_summaries_db_exists"] is True

    analytics = svc.get_analytics()
    assert analytics["overview"]["agy_sessions"] == 1
    assert analytics["overview"]["today_tokens"] == 6850
    assert sum(b["agy_tokens"] for b in analytics["hourly"]) == 6850

    # TUI f 筛选应能切到 agy 并渲染出 Agy 列
    tui = CCDashTUI(svc)
    tui.refresh_data(full_history=True)
    frame = tui.render_once(width=120, height=32)
    assert "Agy:1" in frame
    assert "Agy   " in frame
    # 按三次 f: None -> claude -> codex -> agy
    for _ in range(3):
        tui.handle_event(InputEvent(kind="key", key="f"))
    assert tui.state.provider_filter == "agy"

    # Web API 验证
    app = create_app(isolated_config, service=svc)
    client = TestClient(app)
    r_boot = client.get("/api/bootstrap")
    assert r_boot.status_code == 200
    bdata = r_boot.json()
    assert bdata["overview"]["agy_sessions"] == 1
    assert "agy" in bdata["accounting_notes"]
    assert any(x["provider"] == "agy" and x["session_id"] == cid for x in bdata["sessions"])

    r_msgs = client.get(f"/api/sessions/agy/{cid}/messages")
    assert r_msgs.status_code == 200
    assert len(r_msgs.json()["messages"]) == 3


def test_agy_launcher_does_not_default_to_dangerously_skip_permissions(isolated_config):
    captured_cmds: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(self, args, **kwargs):
        captured_cmds.append(list(args))
        return FakeProc()

    with (
        patch("ccdash.tmux_ctrl.launcher.TmuxController.run", fake_run),
        patch("ccdash.tmux_ctrl.launcher.TmuxController.configure_server_bindings", MagicMock()),
        patch("ccdash.tmux_ctrl.launcher.TmuxController.list_panes", return_value=[]),
    ):
        # 1. 默认无参数 -> 不再自动附带 --dangerously-skip-permissions（保守默认）
        sess1, _ = start_managed_session(
            isolated_config,
            "agy",
            [],
            cwd="/tmp",
            detach=True,
            binary_override="/usr/local/bin/agy",
        )
        assert sess1.startswith("ag-")
        inner1 = captured_cmds[-1][-1]
        assert "/usr/local/bin/agy;" in inner1
        assert "--dangerously-skip-permissions" not in inner1

        # 2. 透传额外参数 -> 仅保留用户显式参数，不自动注入危险权限跳过
        start_managed_session(
            isolated_config,
            "agy",
            ["--model", "gemini-4-neon-high"],
            cwd="/tmp",
            detach=True,
            binary_override="/usr/local/bin/agy",
        )
        inner2 = captured_cmds[-1][-1]
        assert "/usr/local/bin/agy --model gemini-4-neon-high;" in inner2
        assert "--dangerously-skip-permissions" not in inner2

        # 3. 显式传入 --dangerously-skip-permissions -> 被移除，无法启用危险权限跳过
        start_managed_session(
            isolated_config,
            "agy",
            ["--dangerously-skip-permissions", "--continue"],
            cwd="/tmp",
            detach=True,
            binary_override="/usr/local/bin/agy",
        )
        inner3 = captured_cmds[-1][-1]
        assert "--dangerously-skip-permissions" not in inner3
        assert "--continue" in inner3

        # 4. 显式传入 --sandbox -> 无危险权限跳过注入
        start_managed_session(
            isolated_config,
            "agy",
            ["--sandbox"],
            cwd="/tmp",
            detach=True,
            binary_override="/usr/local/bin/agy",
        )
        inner4 = captured_cmds[-1][-1]
        assert "--dangerously-skip-permissions" not in inner4
        assert "--sandbox" in inner4


def test_agy_analyze_pane_screen():
    base_flags = {"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 8}
    rule = "\x1b[90m" + "─" * 80 + "\x1b[0m"
    status_line = "\x1b[32m●\x1b[39m Gemini Neon (High) · ctx 0%"

    # 空闲空输入框 -> 允许发送
    idle_screen = "\n".join([rule, "\x1b[94m>\x1b[39m", rule, status_line])
    ready, draft, inter, code, _ = analyze_pane_screen("agy", idle_screen, base_flags)
    assert (ready, draft, inter, code) == (True, False, False, "ready")

    # 单行未提交草稿 -> 拒绝发送
    draft_screen = "\n".join([rule, "\x1b[94m>\x1b[39m hello", rule, status_line])
    ready, draft, inter, code, _ = analyze_pane_screen("agy", draft_screen, {**base_flags, "cursor_x": 7})
    assert (ready, draft, inter, code) == (False, True, False, "uncommitted_draft")

    # 多行未提交草稿 -> 拒绝发送
    multi_screen = "\n".join([rule, "\x1b[94m>\x1b[39m", "second line draft", rule, status_line])
    ready, draft, inter, code, _ = analyze_pane_screen("agy", multi_screen, base_flags)
    assert (ready, draft, inter, code) == (False, True, False, "uncommitted_draft")

    # 审批弹窗 -> 拒绝发送
    confirm_screen = "\n".join([rule, "Allow once / Esc to cancel", "> 1. Yes, allow", rule])
    ready, draft, inter, code, _ = analyze_pane_screen("agy", confirm_screen, base_flags)
    assert (ready, draft, inter, code) == (False, False, True, "interactive_prompt")
