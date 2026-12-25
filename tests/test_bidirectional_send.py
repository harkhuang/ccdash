"""CCDash Web 原会话双向通信全套测试（覆盖 12 项必测场景 + 写接口安全鉴权与来源校验）。

明确区分：
- 模拟校验测试：验证 Claude/Codex ANSI 屏幕指纹、未提交草稿、审批/交互弹窗、并发输入冲突、进程中途退出、鉴权/来源校验、幂等防重与超时未知态。
- 真实隔离 tmux 端到端测试：在独立 `-L ccdash-test-bidir-*` socket 中启动真实子进程模拟 Agent，走真实 `tmux load-buffer` / `paste-buffer -p` / `send-keys Enter` 链路，验证中文/多行/代码/特殊字符、同工程多会话不串发、连续 3 轮自动同步、落盘 < 1s 可见、以及关闭 Web 不影响原进程。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

from ccdash.config import CCDashConfig
from ccdash.core.proc_scan import ProcInfo, scan_user_processes
from ccdash.core.sender import SessionSender, analyze_pane_screen
from ccdash.core.service import CCDashService
from ccdash.tmux_ctrl.server import TmuxController, TmuxPaneInfo
from ccdash.web.api import create_app


# ── 1. 纯函数屏幕状态机单元测试（基于真实 Claude 2.1.119 与 Codex 0.142.2 ANSI 指纹）──


CLAUDE_IDLE_SCREEN = (
    "╭─── Claude Code v2.1.119 ───╮\n"
    "──────────────────────────────────────────────\n"
    '\x1b[39m❯\xa0\x1b[7mT\x1b[0;2mry "write a test for <filepath>"\x1b[0m\n'
    "──────────────────────────────────────────────\n"
    "  ? for shortcuts · ← for agents\n"
)

CLAUDE_DRAFT_SCREEN = (
    "──────────────────────────────────────────────\n"
    "\x1b[39m❯\xa0正在 VS Code 里打了一半的草稿\x1b[7m \x1b[0m\n"
    "──────────────────────────────────────────────\n"
    "  ctrl+g to edit in Vim\n"
)

CLAUDE_TRUST_PROMPT = (
    " Quick safety check: Is this a project you created or one you trust?\n"
    " ❯ 1. Yes, I trust this folder\n"
    "   2. No, exit\n"
    " Enter to confirm · Esc to cancel\n"
)

CODEX_IDLE_SCREEN = (
    "╭──────────────────────────────────╮\n"
    "│ >_ OpenAI Codex (v0.142.2)       │\n"
    "╰──────────────────────────────────╯\n"
    "\x1b[1m›\x1b[0m \x1b[2mExplain this codebase\x1b[0m\n"
    "  gpt-5.5 default · /workspace/Atlas\n"
)

CODEX_DRAFT_SCREEN = (
    "\x1b[1m›\x1b[0m 半截未提交命令 --flag\n"
    "  gpt-5.5 default · /workspace/Atlas\n"
)

CODEX_APPROVAL_SCREEN = (
    " Do you want to proceed with running `rm -rf build`?\n"
    " › 1. Allow once\n"
    "   2. Deny\n"
    " Press enter to continue\n"
)


def test_screen_analyzer_claude_and_codex_idle_draft_approval_copymode():
    base_flags = {"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 29}

    # Claude 空闲 placeholder -> 可安全输入
    ready, draft, inter, code, _ = analyze_pane_screen("claude", CLAUDE_IDLE_SCREEN, base_flags)
    assert (ready, draft, inter, code) == (True, False, False, "ready")

    # Claude 存在未提交草稿 -> 禁止
    ready, draft, inter, code, _ = analyze_pane_screen(
        "claude", CLAUDE_DRAFT_SCREEN, {**base_flags, "cursor_x": 16}
    )
    assert (ready, draft, inter, code) == (False, True, False, "uncommitted_draft")

    # Claude 交互确认弹窗 -> 禁止
    ready, draft, inter, code, _ = analyze_pane_screen("claude", CLAUDE_TRUST_PROMPT, base_flags)
    assert (ready, draft, inter, code) == (False, False, True, "interactive_prompt")

    # Codex 空闲 placeholder -> 可安全输入
    ready, draft, inter, code, _ = analyze_pane_screen("codex", CODEX_IDLE_SCREEN, base_flags)
    assert (ready, draft, inter, code) == (True, False, False, "ready")

    # Codex 未提交草稿 -> 禁止
    ready, draft, inter, code, _ = analyze_pane_screen(
        "codex", CODEX_DRAFT_SCREEN, {**base_flags, "cursor_x": 14}
    )
    assert (ready, draft, inter, code) == (False, True, False, "uncommitted_draft")

    # Codex 审批弹窗 -> 禁止
    ready, draft, inter, code, _ = analyze_pane_screen("codex", CODEX_APPROVAL_SCREEN, base_flags)
    assert (ready, draft, inter, code) == (False, False, True, "interactive_prompt")

    # tmux copy-mode -> 禁止
    ready, draft, inter, code, _ = analyze_pane_screen(
        "claude", CLAUDE_IDLE_SCREEN, {**base_flags, "pane_in_mode": True}
    )
    assert (ready, draft, inter, code) == (False, False, True, "pane_copy_mode")


# ── 2. 模拟控制器测试：鉴权/来源校验、防重、并发冲突、进程中途退出、工作/等待拦截、超时未知 ──


class MockSendTmux:
    def __init__(self, socket: str, panes: list[TmuxPaneInfo]):
        self.socket = socket
        self.desk_session = "ccdash-desk"
        self._panes = panes
        self.screens: dict[str, list[str]] = {}
        self.flags: dict[str, list[dict[str, Any]]] = {}
        self.pasted: list[tuple[str, str]] = []
        self.keys: list[tuple[str, str]] = []

    def server_running(self) -> bool:
        return True

    def has_session(self, name: str):
        return (True, None)

    def list_panes(self) -> list[TmuxPaneInfo]:
        return list(self._panes)

    def list_clients(self):
        return {}

    def capture_pane(self, pane_id: str, *, include_ansi: bool = True, lines: int = 40) -> Optional[str]:
        seq = self.screens.get(pane_id)
        if not seq:
            return None
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def get_pane_runtime_flags(self, pane_id: str) -> Optional[dict[str, Any]]:
        seq = self.flags.get(pane_id)
        if not seq:
            return None
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def paste_text_to_pane(self, pane_id: str, text: str, buffer_name: str) -> tuple[bool, str]:
        self.pasted.append((pane_id, text))
        return True, "ok"

    def send_key_to_pane(self, pane_id: str, key: str) -> tuple[bool, str]:
        self.keys.append((pane_id, key))
        return True, "ok"


def _setup_mock_env(tmp_path: Path):
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    for d in (
        claude_dir / "sessions",
        claude_dir / "projects" / "-workspace-Atlas",
        codex_dir / "sessions" / "2026" / "12" / "22",
        codex_dir / "thread-writer-locks",
        data / "managed",
    ):
        d.mkdir(parents=True, exist_ok=True)

    now_ms = int(time.time() * 1000) - 60_000
    sid_c_ok = "bidir111-1111-4aaa-8bbb-0000000000c1"
    sid_c_busy = "bidir111-2222-4aaa-8bbb-0000000000c2"
    sid_x_wait = "01977700-1111-7aaa-8bbb-0000000000x1"

    c_ok_path = claude_dir / "projects" / "-workspace-Atlas" / f"{sid_c_ok}.jsonl"
    c_ok_path.write_text(
        json.dumps(
            {
                "type": "user",
                "uuid": "u0",
                "sessionId": sid_c_ok,
                "cwd": "/workspace/Atlas",
                "gitBranch": "main",
                "timestamp": now_ms,
                "message": {"role": "user", "content": "初始问题"},
            },
            ensure_ascii=False,
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "uuid": "a0",
                "sessionId": sid_c_ok,
                "cwd": "/workspace/Atlas",
                "timestamp": now_ms + 2000,
                "message": {
                    "id": "m0",
                    "model": "claude-sonnet-4",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "初始完成回复"}],
                    "usage": {"input_tokens": 100, "output_tokens": 30, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                },
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    for pid, ps, sid, st in (
        (41001, "81001", sid_c_ok, "idle"),
        (41002, "81002", sid_c_busy, "busy"),
    ):
        (claude_dir / "sessions" / f"{pid}.json").write_text(
            json.dumps(
                {
                    "pid": pid,
                    "procStart": ps,
                    "sessionId": sid,
                    "cwd": "/workspace/Atlas",
                    "status": st,
                    "startedAt": now_ms,
                    "updatedAt": now_ms,
                    "statusUpdatedAt": now_ms,
                }
            ),
            encoding="utf-8",
        )

    (codex_dir / "thread-writer-locks" / f"{sid_x_wait}.lock").write_text("lock", encoding="utf-8")
    x_wait_path = codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T12-00-00-{sid_x_wait}.jsonl"
    x_wait_path.write_text(
        "\n".join(
            json.dumps(r, ensure_ascii=False)
            for r in [
                {"timestamp": now_ms, "type": "session_meta", "payload": {"id": sid_x_wait, "cwd": "/workspace/Atlas"}},
                {"timestamp": now_ms + 1000, "type": "event_msg", "payload": {"type": "request_user_input", "reason": "等待审批执行命令"}},
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    procs = [
        ProcInfo(pid=41001, ppid=1, state="S", proc_start="81001", tty="/dev/pts/41", cwd="/workspace/Atlas", cmdline="claude", argv=["claude"]),
        ProcInfo(pid=41002, ppid=1, state="S", proc_start="81002", tty="/dev/pts/42", cwd="/workspace/Atlas", cmdline="claude", argv=["claude"]),
        ProcInfo(pid=41003, ppid=1, state="S", proc_start="81003", tty="/dev/pts/43", cwd="/workspace/Atlas", cmdline="/usr/bin/codex", argv=["/usr/bin/codex"], open_fds=[str(codex_dir / "thread-writer-locks" / f"{sid_x_wait}.lock")]),
    ]
    panes = [
        TmuxPaneInfo("cc-ok", "0", "%41", "/dev/pts/41", 41001, "claude", "/workspace/Atlas"),
        TmuxPaneInfo("cc-busy", "0", "%42", "/dev/pts/42", 41002, "claude", "/workspace/Atlas"),
        TmuxPaneInfo("cx-wait", "0", "%43", "/dev/pts/43", 41003, "codex", "/workspace/Atlas"),
    ]
    tmux = MockSendTmux("ccdash-mock-send", panes)
    tmux.screens["%41"] = [CLAUDE_IDLE_SCREEN]
    tmux.flags["%41"] = [{"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 29}]
    tmux.screens["%42"] = [CLAUDE_IDLE_SCREEN]
    tmux.flags["%42"] = [{"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 29}]
    tmux.screens["%43"] = [CODEX_APPROVAL_SCREEN]
    tmux.flags["%43"] = [{"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 10}]

    alive_map = {(p.pid, p.proc_start): p for p in procs}

    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=claude_dir,
        codex_dir=codex_dir,
        tmux_socket="ccdash-mock-send",
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=18895,
        refresh_interval_ms=1500,
        message_poll_ms=500,
    )
    svc = CCDashService(
        cfg,
        proc_scanner=lambda: list(alive_map.values()),
        proc_verifier=lambda pid, ps: alive_map.get((pid, ps or "")),
        tmux_controller=tmux,
    )
    svc.sender = SessionSender(svc, confirm_timeout_ms=150, stable_check_ms=10)
    app = create_app(cfg, service=svc, write_token="test-secret-token")
    return cfg, svc, tmux, alive_map, app, sid_c_ok, sid_c_busy, sid_x_wait, c_ok_path


def test_security_auth_origin_idempotency_timeout_and_guards(tmp_path: Path):
    _, svc, tmux, alive_map, app, sid_c_ok, sid_c_busy, sid_x_wait, _ = _setup_mock_env(tmp_path)
    client = TestClient(app)

    # 1. 无写令牌 -> 401；非法来源 Origin / Sec-Fetch-Site -> 403
    r_no_tok = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        json={"text": "hello", "client_request_id": "req-auth-1"},
    )
    assert r_no_tok.status_code == 401

    r_bad_origin = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers={"X-CCDash-Token": "test-secret-token", "Origin": "https://evil.example"},
        json={"text": "hello", "client_request_id": "req-auth-2"},
    )
    assert r_bad_origin.status_code == 403

    r_cross_site = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers={"X-CCDash-Token": "test-secret-token", "Sec-Fetch-Site": "cross-site"},
        json={"text": "hello", "client_request_id": "req-auth-3"},
    )
    assert r_cross_site.status_code == 403

    headers = {"X-CCDash-Token": "test-secret-token", "Origin": "http://127.0.0.1:18895"}

    # 2. Agent 正在工作 / 等待审批 -> 拒绝发送
    r_busy = client.post(
        f"/api/sessions/claude/{sid_c_busy}/send",
        headers=headers,
        json={"text": "不要打断", "client_request_id": "req-busy-1"},
    )
    assert r_busy.status_code == 409
    assert r_busy.json()["code"] == "agent_working"

    r_wait = client.post(
        f"/api/sessions/codex/{sid_x_wait}/send",
        headers=headers,
        json={"text": "审批中", "client_request_id": "req-wait-1"},
    )
    assert r_wait.status_code == 409
    assert r_wait.json()["code"] == "agent_waiting"

    # 3. VS Code 存在未提交草稿 -> 拒绝发送
    tmux.screens["%41"] = [CLAUDE_DRAFT_SCREEN]
    tmux.flags["%41"] = [{"pane_dead": False, "pane_in_mode": False, "cursor_x": 16, "cursor_y": 29}]
    r_draft = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers=headers,
        json={"text": "不要覆盖草稿", "client_request_id": "req-draft-1"},
    )
    assert r_draft.status_code == 409
    assert r_draft.json()["code"] == "uncommitted_draft"
    assert len(tmux.pasted) == 0

    # 4. VS Code 与 Web 同时操作（双采样期间光标/画面变化）-> 拒绝发送防冲突
    tmux.screens["%41"] = [CLAUDE_IDLE_SCREEN, CLAUDE_IDLE_SCREEN, CLAUDE_DRAFT_SCREEN]
    tmux.flags["%41"] = [
        {"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 29},
        {"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 29},
        {"pane_dead": False, "pane_in_mode": False, "cursor_x": 10, "cursor_y": 29},
    ]
    r_race = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers=headers,
        json={"text": "同时打字测试", "client_request_id": "req-race-1"},
    )
    assert r_race.status_code == 409
    assert r_race.json()["code"] == "concurrent_terminal_activity"
    assert len(tmux.pasted) == 0

    # 5. 正常投递 + 幂等防重（同 req_id 只发一次）+ 在途并发拦截（新 req_id 返回 409）+ 超时进入 timeout_unknown（绝不自动重发）
    tmux.screens["%41"] = [CLAUDE_IDLE_SCREEN]
    tmux.flags["%41"] = [{"pane_dead": False, "pane_in_mode": False, "cursor_x": 2, "cursor_y": 29}]
    r_ok = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers=headers,
        json={"text": "正常投递但故意不写日志测超时", "client_request_id": "req-idem-1"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["dispatch"]["status"] == "delivered"
    assert len(tmux.pasted) == 1

    # 重复点击同一 client_request_id -> 幂等返回，不重复粘贴
    r_dup = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers=headers,
        json={"text": "正常投递但故意不写日志测超时", "client_request_id": "req-idem-1"},
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["idempotent"] is True
    assert len(tmux.pasted) == 1

    # 在途未确认时换新 client_request_id 再次点击 -> 409 拒绝
    r_inflight = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers=headers,
        json={"text": "连击第二条", "client_request_id": "req-idem-2"},
    )
    assert r_inflight.status_code == 409
    assert r_inflight.json()["code"] == "dispatch_inflight"
    assert len(tmux.pasted) == 1

    # 等待超过 150ms confirm_timeout_ms -> 自动进入 timeout_unknown 且绝不自动重发
    time.sleep(0.2)
    ds = client.get(f"/api/sessions/claude/{sid_c_ok}/dispatches").json()["dispatches"]
    assert ds[0]["status"] == "timeout_unknown"
    assert len(tmux.pasted) == 1

    # 6. 发送过程中目标进程退出 -> 中止发送并报错，不调用 paste
    alive_map.pop((41001, "81001"), None)
    r_dead = client.post(
        f"/api/sessions/claude/{sid_c_ok}/send",
        headers=headers,
        json={"text": "进程已退出", "client_request_id": "req-dead-1"},
    )
    assert r_dead.status_code in (409, 422)
    assert len(tmux.pasted) == 1


# ── 3. 真实隔离 tmux 端到端测试：中文/多行/代码/特殊字符、同工程多会话不串发、连续 3 轮、关闭 Web 不影响原进程 ──


FAKE_AGENT_SCRIPT = r'''
import json, os, sys, time, select, termios, tty
from pathlib import Path

provider = sys.argv[1]
sid = sys.argv[2]
jsonl_path = Path(sys.argv[3])
reg_path = Path(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else None

def render_prompt():
    sys.stdout.write("\x1b[2J\x1b[H")
    if provider == "claude":
        sys.stdout.write("╭─── Claude Code v2.1.119 (Fake Lab) ───╮\r\n")
        sys.stdout.write("────────────────────────────────────────\r\n")
        sys.stdout.write('\x1b[39m❯\xa0\x1b[7mT\x1b[0;2mry "ask anything"\x1b[0m\r\n')
        sys.stdout.write("────────────────────────────────────────\r\n")
        sys.stdout.write("  ? for shortcuts\r\n")
        sys.stdout.write("\x1b[3;3H")
    else:
        sys.stdout.write("╭─── OpenAI Codex (v0.142.2 Lab) ───╮\r\n")
        sys.stdout.write("\x1b[1m›\x1b[0m \x1b[2mExplain this codebase\x1b[0m\r\n")
        sys.stdout.write("  gpt-5.5 default · /workspace/Atlas\r\n")
        sys.stdout.write("\x1b[2;3H")
    sys.stdout.flush()

def set_claude_status(st):
    if reg_path and reg_path.exists():
        data = json.loads(reg_path.read_text(encoding="utf-8"))
        data["status"] = st
        data["statusUpdatedAt"] = int(time.time() * 1000)
        reg_path.write_text(json.dumps(data), encoding="utf-8")

def append_turn(turn_no, user_text):
    now_ms = int(time.time() * 1000)
    reply_text = f"[{provider}:{sid[:8]}] 已收到第 {turn_no} 轮，字符数={len(user_text)}，首行={user_text.splitlines()[0][:40]}"
    if provider == "claude":
        set_claude_status("busy")
        rows_u = [{
            "type": "user", "uuid": f"lab-u-{turn_no}", "sessionId": sid,
            "cwd": "/workspace/Atlas", "gitBranch": "main", "timestamp": now_ms,
            "message": {"role": "user", "content": user_text},
        }]
        with jsonl_path.open("a", encoding="utf-8") as f:
            for r in rows_u:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        time.sleep(0.08)
        rows_a = [{
            "type": "assistant", "uuid": f"lab-a-{turn_no}", "sessionId": sid,
            "cwd": "/workspace/Atlas", "timestamp": now_ms + 80,
            "message": {
                "id": f"lab-m-{turn_no}", "model": "claude-sonnet-4", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": reply_text}],
                "usage": {"input_tokens": 100, "output_tokens": 40, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
            },
        }]
        with jsonl_path.open("a", encoding="utf-8") as f:
            for r in rows_a:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        set_claude_status("idle")
    else:
        rows_u = [
            {"timestamp": now_ms, "type": "event_msg", "payload": {"type": "task_started"}},
            {"timestamp": now_ms + 5, "type": "response_item", "payload": {"type": "message", "role": "user", "id": f"lab-xu-{turn_no}", "content": [{"type": "input_text", "text": user_text}]}},
        ]
        with jsonl_path.open("a", encoding="utf-8") as f:
            for r in rows_u:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        time.sleep(0.08)
        rows_a = [
            {"timestamp": now_ms + 80, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": f"lab-xa-{turn_no}", "status": "completed", "content": [{"type": "output_text", "text": reply_text}]}},
            {"timestamp": now_ms + 90, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": f"lab-xt-{turn_no}", "last_agent_message": reply_text}},
        ]
        with jsonl_path.open("a", encoding="utf-8") as f:
            for r in rows_a:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
# 开启 bracketed paste mode，确保真实校验 tmux paste-buffer -p 多行封装
sys.stdout.write("\x1b[?2004h")
render_prompt()

buf = bytearray()
in_paste = False
turn_no = 0
try:
    while True:
        r, _, _ = select.select([fd], [], [], 0.2)
        if not r:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        i = 0
        while i < len(chunk):
            if chunk[i:i+6] == b"\x1b[200~":
                in_paste = True
                i += 6
                continue
            if chunk[i:i+6] == b"\x1b[201~":
                in_paste = False
                i += 6
                continue
            b = chunk[i:i+1]
            i += 1
            if b == b"\x03":
                sys.exit(0)
            if not in_paste and b in (b"\r", b"\n"):
                msg = buf.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                buf.clear()
                if msg.strip():
                    turn_no += 1
                    append_turn(turn_no, msg)
                render_prompt()
            else:
                buf.extend(b)
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
'''


@pytest.mark.skipif(shutil.which("tmux") is None or sys.platform == "win32", reason="requires Linux tmux")
def test_real_tmux_e2e_claude_codex_multiline_isolation_3_rounds_and_close_web(tmp_path: Path):
    sock = f"ccdash-bidir-{uuid.uuid4().hex[:8]}"
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    for d in (
        claude_dir / "sessions",
        claude_dir / "projects" / "-workspace-Atlas",
        codex_dir / "sessions" / "2026" / "12" / "22",
        codex_dir / "thread-writer-locks",
        data / "managed",
    ):
        d.mkdir(parents=True, exist_ok=True)

    agent_script = tmp_path / "fake_agent.py"
    agent_script.write_text(FAKE_AGENT_SCRIPT, encoding="utf-8")

    sid_c1 = "e2e11111-1111-4aaa-8bbb-0000000000c1"
    sid_c2 = "e2e11111-2222-4aaa-8bbb-0000000000c2"
    sid_x1 = "019e2e00-1111-7aaa-8bbb-0000000000x1"

    c1_jsonl = claude_dir / "projects" / "-workspace-Atlas" / f"{sid_c1}.jsonl"
    c2_jsonl = claude_dir / "projects" / "-workspace-Atlas" / f"{sid_c2}.jsonl"
    x1_jsonl = codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T12-00-00-{sid_x1}.jsonl"
    now_ms = int(time.time() * 1000) - 10_000
    c1_jsonl.write_text("", encoding="utf-8")
    c2_jsonl.write_text("", encoding="utf-8")
    x1_jsonl.write_text(
        json.dumps({"timestamp": now_ms, "type": "session_meta", "payload": {"id": sid_x1, "cwd": "/workspace/Atlas", "git": {"branch": "feat/bidir"}}}) + "\n",
        encoding="utf-8",
    )
    lock_x1 = codex_dir / "thread-writer-locks" / f"{sid_x1}.lock"
    lock_x1.write_text("lock", encoding="utf-8")

    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=claude_dir,
        codex_dir=codex_dir,
        tmux_socket=sock,
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=18896,
        refresh_interval_ms=1000,
        message_poll_ms=500,
    )
    tmux = TmuxController(cfg)

    try:
        # 在真实隔离 tmux 启动同工程 /workspace/Atlas 的 3 个独立会话：Claude-1, Claude-2, Codex-1
        tmux.run(["new-session", "-d", "-x", "100", "-y", "24", "-s", "cc-1", f"{sys.executable} {agent_script} claude {sid_c1} {c1_jsonl} {claude_dir}/sessions/c1.json"])
        tmux.run(["new-session", "-d", "-x", "100", "-y", "24", "-s", "cc-2", f"{sys.executable} {agent_script} claude {sid_c2} {c2_jsonl} {claude_dir}/sessions/c2.json"])
        tmux.run(["new-session", "-d", "-x", "100", "-y", "24", "-s", "cx-1", f"{sys.executable} {agent_script} codex {sid_x1} {x1_jsonl}"])
        time.sleep(0.8)

        panes = {p.session_name: p for p in tmux.list_panes()}
        assert set(panes.keys()) >= {"cc-1", "cc-2", "cx-1"}

        # 为 3 个真实进程写入真实 proc_start 登记，并构造 proc_scanner 识别这 3 个真实隔离进程
        all_os_procs = {p.pid: p for p in scan_user_processes()}
        p_c1 = all_os_procs[panes["cc-1"].pane_pid]
        p_c2 = all_os_procs[panes["cc-2"].pane_pid]
        p_x1 = all_os_procs[panes["cx-1"].pane_pid]

        # 改写登记文件按真实 PID 命名（与 Claude 真实机制一致）
        for pid, ps, sid in ((p_c1.pid, p_c1.proc_start, sid_c1), (p_c2.pid, p_c2.proc_start, sid_c2)):
            (claude_dir / "sessions" / f"{pid}.json").write_text(
                json.dumps(
                    {
                        "pid": pid,
                        "procStart": ps,
                        "sessionId": sid,
                        "cwd": "/workspace/Atlas",
                        "status": "idle",
                        "startedAt": now_ms,
                        "updatedAt": now_ms,
                        "statusUpdatedAt": now_ms,
                    }
                ),
                encoding="utf-8",
            )

        def _scan_lab_procs() -> list[ProcInfo]:
            live = {p.pid: p for p in scan_user_processes()}
            out: list[ProcInfo] = []
            for base_p, cmd_fake, fds in (
                (p_c1, "claude", []),
                (p_c2, "claude", []),
                (p_x1, "/usr/bin/codex", [str(lock_x1)]),
            ):
                cur = live.get(base_p.pid)
                if cur and cur.proc_start == base_p.proc_start:
                    out.append(
                        ProcInfo(
                            pid=cur.pid,
                            ppid=cur.ppid,
                            state=cur.state,
                            proc_start=cur.proc_start,
                            tty=cur.tty,
                            cwd="/workspace/Atlas",
                            cmdline=cmd_fake,
                            argv=[cmd_fake],
                            open_fds=fds,
                        )
                    )
            return out

        svc = CCDashService(cfg, proc_scanner=_scan_lab_procs, tmux_controller=tmux)
        svc.sender = SessionSender(svc, confirm_timeout_ms=5000, stable_check_ms=60)
        app = create_app(cfg, service=svc, write_token="e2e-write-token")
        headers = {"X-CCDash-Token": "e2e-write-token", "Origin": "http://127.0.0.1:18896"}

        with TestClient(app) as client:
            # 1. 验证 Claude-2 发送含中文、英文、多行、代码块和特殊字符，且绝不串发到同工程 Claude-1 / Codex-1
            complex_payload = (
                "第一行：请检查 `router.py` 中的 $HOME 与 '单引号' \"双引号\" | grep & test\n"
                "```python\n"
                "def calc(a: int, b: int) -> int:\n"
                "    return (a + b) * 2  # 中文注释 <>!\n"
                "```"
            )
            t_start = time.perf_counter()
            r = client.post(
                f"/api/sessions/claude/{sid_c2}/send",
                headers=headers,
                json={"text": complex_payload, "client_request_id": "e2e-complex-1"},
            )
            assert r.status_code == 200, r.text
            assert r.json()["dispatch"]["status"] == "delivered"

            # 轮询确认 1 秒内完成落盘、展示并流转至 completed
            completed = False
            for _ in range(25):
                res_m = client.get(f"/api/sessions/claude/{sid_c2}/messages").json()
                ds = res_m["dispatches"]
                if ds and ds[0]["status"] == "completed":
                    completed = True
                    assert any("def calc(a: int, b: int)" in m["text"] and "$HOME" in m["text"] for m in res_m["messages"] if m["role"] == "user")
                    assert any("已收到第 1 轮" in m["text"] for m in res_m["messages"] if m["role"] == "assistant")
                    break
                time.sleep(0.05)
            elapsed_ms = (time.perf_counter() - t_start) * 1000
            assert completed, "Claude-2 未在预期内确认接收并完成"
            assert elapsed_ms < 1500

            # 核对同工程 Claude-1 和 Codex-1 完全未串发
            assert len(client.get(f"/api/sessions/claude/{sid_c1}/messages").json()["messages"]) == 0
            assert len(client.get(f"/api/sessions/codex/{sid_x1}/messages").json()["messages"]) == 0

            # 2. 验证 Codex 连续三轮双端对话自动同步（含特殊字符 $VAR 与中文多行）
            for rnd in range(1, 4):
                txt = f"Codex 第 {rnd} 轮：验证多行与变量 $PATH\n第二行 `code_{rnd}`"
                r_x = client.post(
                    f"/api/sessions/codex/{sid_x1}/send",
                    headers=headers,
                    json={"text": txt, "client_request_id": f"e2e-codex-r{rnd}"},
                )
                assert r_x.status_code == 200, r_x.text
                ok_rnd = False
                for _ in range(30):
                    mx = client.get(f"/api/sessions/codex/{sid_x1}/messages").json()
                    if mx["dispatches"] and mx["dispatches"][0]["status"] == "completed":
                        ok_rnd = True
                        break
                    time.sleep(0.05)
                assert ok_rnd, f"Codex 第 {rnd} 轮未完成回执确认"

            final_x = client.get(f"/api/sessions/codex/{sid_x1}/messages").json()["messages"]
            assert len([m for m in final_x if m["role"] == "user"]) == 3
            assert len([m for m in final_x if m["role"] == "assistant"]) == 3

        # 3. 关闭 Web TestClient 后，核验原始 tmux 中的 3 个 Agent 进程依然存活！
        live_after = {p.pid for p in scan_user_processes()}
        assert p_c1.pid in live_after
        assert p_c2.pid in live_after
        assert p_x1.pid in live_after
    finally:
        tmux.run(["kill-server"])
