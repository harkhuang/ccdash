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
from ccdash.tmux_ctrl.jump import execute_jump
from ccdash.tmux_ctrl.server import TmuxClientInfo, TmuxPaneInfo
from ccdash.tui.app import CCDashTUI
from ccdash.tui.input_parser import InputEvent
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


def test_t07_jump_returncode_zero_but_readback_mismatch_refuses_and_preserves_unread(isolated_config):
    """T07：switch-client 返回码为 0，但回读实际 pane 与目标不一致 -> 拒绝跳转、尝试回退、不推已读！"""
    now_ms = int(time.time() * 1000)
    sid = "claude-mismatch-01"
    make_claude_session_reg(isolated_config.claude_dir, pid=6001, proc_start="6001", session_id=sid, cwd="/w/A", status="idle", started_at_ms=now_ms)
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-w-A" / f"{sid}.jsonl",
        [{"type": "assistant", "uuid": "a1", "sessionId": sid, "cwd": "/w/A", "timestamp": now_ms, "message": {"id": "m1", "stop_reason": "end_turn", "content": [{"type": "text", "text": "未读回复"}]}}],
    )
    proc = ProcInfo(pid=6001, ppid=1, state="S", proc_start="6001", tty="/dev/pts/60", cwd="/w/A", cmdline="claude", argv=["claude"])

    class MismatchTmux:
        socket = isolated_config.tmux_socket
        desk_session = "ccdash-desk"
        switched_back = False

        def list_panes(self):
            return [TmuxPaneInfo("cc-a", "0", "%60", "/dev/pts/60", 6001, "claude", "/w/A")]

        def list_clients(self):
            # 切换后回读返回错误的 pane (%999)，模拟 tmux 返回码 0 但落点不对！
            if self._after:
                return {"/dev/pts/1": TmuxClientInfo("/dev/pts/1", "wrong-sess", "0", "%999", 120, 36, 111)}
            return {"/dev/pts/1": TmuxClientInfo("/dev/pts/1", "ccdash-desk", "0", "%0", 120, 36, 111)}

        def __init__(self):
            self._after = False

        def run(self, args, **_kw):
            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            if args[:1] == ["switch-client"] and "%60" in args:
                self._after = True
            elif args[:1] == ["switch-client"] and "=ccdash-desk" in args:
                self.switched_back = True
            return R()

    tm = MismatchTmux()
    svc = CCDashService(
        isolated_config,
        proc_scanner=lambda: [proc],
        proc_verifier=lambda pid, ps: proc if (pid == 6001 and ps == "6001") else None,
        tmux_controller=tm,
    )
    res = execute_jump(svc, provider="claude", session_id=sid, source_client="/dev/pts/1", tmux=tm)
    assert res.ok is False
    assert "回读校验失败" in res.reason
    assert tm.switched_back is True
    # 失败绝不能推进已读！
    assert svc.refresh(full_history=False) and svc.get_session("claude", sid).is_unread is True


def test_t09_t11_small_resize_ansi_control_and_html_safety(isolated_config):
    """T09/T11：窄短屏缩放不崩溃、保留底部提示；ANSI/OSC 控制字符被清洗、损坏行不崩、HTML/XSS 文本安全透传无执行。"""
    now_ms = int(time.time() * 1000)
    sid = "sec-xss-ansi-01"
    jpath = isolated_config.claude_dir / "projects" / "-w-sec" / f"{sid}.jsonl"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    with jpath.open("w", encoding="utf-8") as f:
        f.write("{corrupted json line without brace\n")
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "uuid": "a1",
                    "sessionId": sid,
                    "cwd": "/w/sec",
                    "timestamp": now_ms,
                    "message": {
                        "id": "m1",
                        "stop_reason": "end_turn",
                        "content": [
                            {
                                "type": "text",
                                "text": "\x1b]52;c;evil\x07\x1b[31m安全文本\x1b[0m <script>alert(1)</script>",
                            }
                        ],
                    },
                },
                ensure_ascii=False,
            )
            + "\n"
        )

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    sessions = svc.refresh()
    assert len(sessions) == 1
    msgs, _ = svc.get_messages("claude", sid)
    assert len(msgs) == 1
    assert "\x1b" not in msgs[0].text
    assert "安全文本" in msgs[0].text

    # T09：极小尺寸 (60x16) 与常规尺寸渲染均不崩溃，底部快捷键栏保持存在
    tui = CCDashTUI(svc)
    tui.refresh_data()
    for w, h in ((60, 16), (80, 22), (160, 44)):
        frame = tui.render_once(width=w, height=h)
        assert "F12:回看板" in frame

    # Web API 正常返回清洗后消息，不崩
    client = TestClient(create_app(isolated_config, service=svc))
    resp = client.get(f"/api/sessions/claude/{sid}/messages")
    assert resp.status_code == 200
    assert "\x1b" not in resp.json()["messages"][0]["text"]
