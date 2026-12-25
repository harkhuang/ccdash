"""隔离双向通信浏览验收服务 (默认端口 18892，使用独立 tmux socket `ccdash-bidir-qa`)。

构造真实隔离 tmux 内的 6 个典型会话，覆盖全部 Web 交互与边界验收，绝不触碰生产会话：
1. Claude / Atlas (cc-atlas-ready)  — 在线托管空闲、真实隔离 tmux 双向模拟 Agent（可安全回复，绿按钮）
2. Codex  / Atlas (cx-atlas-ready)  — 同工程在线托管空闲、真实隔离 tmux 双向模拟 Agent（可安全回复，验证不串发）
3. Claude / Beacon (cc-beacon-draft) — 在线托管但原终端存在未提交草稿（禁止发送，明示草稿原因）
4. Codex  / Beacon (cx-beacon-wait)  — 在线托管但处于真实审批确认状态 waiting（禁止发送，明示审批原因）
5. Claude / Cedar  (ordinary SSH)    — 在线非托管普通 SSH 只读会话（禁止发送，明示只读原因）
6. Codex  / Delta  (closed)          — 历史已关闭会话（禁止发送，明示已关闭原因）
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import time
from pathlib import Path

import uvicorn

from ccdash.config import CCDashConfig
from ccdash.core.proc_scan import ProcInfo, scan_user_processes
from ccdash.core.sender import SessionSender
from ccdash.core.service import CCDashService
from ccdash.tmux_ctrl.server import TmuxController
from ccdash.web.api import create_app

SID_CLAUDE_READY = "bidira01-1111-4aaa-8bbb-0000000000c1"
SID_CODEX_READY = "019b1d01-1111-7aaa-8bbb-0000000000x1"
SID_CLAUDE_DRAFT = "bidirb02-2222-4aaa-8bbb-0000000000c2"
SID_CODEX_WAIT = "019b1d02-2222-7aaa-8bbb-0000000000x2"
SID_CLAUDE_SSH = "bidirc03-3333-4aaa-8bbb-0000000000c3"
SID_CODEX_CLOSED = "019b1d04-4444-7aaa-8bbb-0000000000x4"

FAKE_LAB_AGENT = r'''
import json, os, sys, time, select, termios, tty
from pathlib import Path

mode = sys.argv[1]      # ready | draft | wait
provider = sys.argv[2]  # claude | codex
sid = sys.argv[3]
cwd = sys.argv[4]
jsonl_path = Path(sys.argv[5])
reg_path = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] else None

def render():
    sys.stdout.write("\x1b[2J\x1b[H")
    if mode == "draft":
        sys.stdout.write("────────────────────────────────────────\r\n")
        sys.stdout.write("\x1b[39m❯\xa0VS Code 里正在打字的未提交草稿\x1b[7m \x1b[0m\r\n")
        sys.stdout.write("────────────────────────────────────────\r\n")
        sys.stdout.write("  ctrl+g to edit in Vim\r\n")
        sys.stdout.write("\x1b[2;18H")
    elif mode == "wait":
        sys.stdout.write(" Do you want to proceed with running pytest?\r\n")
        sys.stdout.write(" › 1. Allow once\r\n   2. Deny\r\n Press enter to continue\r\n")
    elif provider == "claude":
        sys.stdout.write("╭─── Claude Code v2.1.119 (Bidir QA) ───╮\r\n")
        sys.stdout.write("────────────────────────────────────────\r\n")
        sys.stdout.write('\x1b[39m❯\xa0\x1b[7mT\x1b[0;2mry "ask anything"\x1b[0m\r\n')
        sys.stdout.write("────────────────────────────────────────\r\n")
        sys.stdout.write("  ? for shortcuts\r\n")
        sys.stdout.write("\x1b[3;3H")
    else:
        sys.stdout.write("╭─── OpenAI Codex (v0.142.2 Bidir QA) ───╮\r\n")
        sys.stdout.write("\x1b[1m›\x1b[0m \x1b[2mExplain this codebase\x1b[0m\r\n")
        sys.stdout.write(f"  gpt-5.5 default · {cwd}\r\n")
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
    first_line = user_text.splitlines()[0][:60] if user_text.splitlines() else ""
    reply = f"【原终端已收到并完成第 {turn_no} 轮】\n\n已处理你的指令（共 {len(user_text)} 字符）：`{first_line}`\n\n- 会话：`{provider}:{sid[:8]}`\n- 模式：双向实时同步验证通过"
    if provider == "claude":
        set_claude_status("busy")
        with jsonl_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user", "uuid": f"qa-u-{turn_no}-{now_ms}", "sessionId": sid,
                "cwd": cwd, "gitBranch": "release/v1.5", "timestamp": now_ms,
                "message": {"role": "user", "content": user_text},
            }, ensure_ascii=False) + "\n")
            f.flush(); os.fsync(f.fileno())
        time.sleep(0.25)
        with jsonl_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant", "uuid": f"qa-a-{turn_no}-{now_ms}", "sessionId": sid,
                "cwd": cwd, "timestamp": now_ms + 250,
                "message": {
                    "id": f"qa-m-{turn_no}-{now_ms}", "model": "claude-sonnet-4", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": reply}],
                    "usage": {"input_tokens": 300, "output_tokens": 90, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 0},
                },
            }, ensure_ascii=False) + "\n")
            f.flush(); os.fsync(f.fileno())
        set_claude_status("idle")
    else:
        with jsonl_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"timestamp": now_ms, "type": "event_msg", "payload": {"type": "task_started"}}, ensure_ascii=False) + "\n")
            f.write(json.dumps({
                "timestamp": now_ms + 10, "type": "response_item",
                "payload": {"type": "message", "role": "user", "id": f"qa-xu-{turn_no}-{now_ms}", "content": [{"type": "input_text", "text": user_text}]},
            }, ensure_ascii=False) + "\n")
            f.flush(); os.fsync(f.fileno())
        time.sleep(0.25)
        with jsonl_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "timestamp": now_ms + 250, "type": "response_item",
                "payload": {"type": "message", "role": "assistant", "id": f"qa-xa-{turn_no}-{now_ms}", "status": "completed", "content": [{"type": "output_text", "text": reply}]},
            }, ensure_ascii=False) + "\n")
            f.write(json.dumps({
                "timestamp": now_ms + 260, "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": f"qa-xt-{turn_no}-{now_ms}", "last_agent_message": reply[:80]},
            }, ensure_ascii=False) + "\n")
            f.flush(); os.fsync(f.fileno())

fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
sys.stdout.write("\x1b[?2004h")
render()

buf = bytearray()
in_paste = False
turn_no = 0
try:
    while True:
        r, _, _ = select.select([fd], [], [], 0.25)
        if not r:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        if mode != "ready":
            continue
        i = 0
        while i < len(chunk):
            if chunk[i:i+6] == b"\x1b[200~":
                in_paste = True; i += 6; continue
            if chunk[i:i+6] == b"\x1b[201~":
                in_paste = False; i += 6; continue
            b = chunk[i:i+1]; i += 1
            if b == b"\x03":
                sys.exit(0)
            if not in_paste and b in (b"\r", b"\n"):
                msg = buf.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                buf.clear()
                if msg.strip():
                    turn_no += 1
                    append_turn(turn_no, msg)
                render()
            else:
                buf.extend(b)
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
'''


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18892)
    ap.add_argument("--dir", type=str, default="/tmp/ccdash_bidir_qa_srv")
    ap.add_argument("--socket", type=str, default="ccdash-bidir-qa")
    ns = ap.parse_args()

    os.environ.setdefault("CCDASH_SSH_TARGET", "dev@192.168.3.101")
    base = Path(ns.dir)
    if base.exists():
        shutil.rmtree(base)
    home = base / "home"
    data = base / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    for d in (
        claude_dir / "sessions",
        claude_dir / "projects" / "-workspace-Atlas",
        claude_dir / "projects" / "-workspace-Beacon",
        claude_dir / "projects" / "-workspace-Cedar",
        codex_dir / "sessions" / "2026" / "12" / "22",
        codex_dir / "thread-writer-locks",
        data / "managed",
    ):
        d.mkdir(parents=True, exist_ok=True)

    agent_py = base / "fake_lab_agent.py"
    agent_py.write_text(FAKE_LAB_AGENT, encoding="utf-8")

    now_ms = int(time.time() * 1000) - 180_000
    c_ready_jsonl = claude_dir / "projects" / "-workspace-Atlas" / f"{SID_CLAUDE_READY}.jsonl"
    x_ready_jsonl = codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T12-00-00-{SID_CODEX_READY}.jsonl"
    c_draft_jsonl = claude_dir / "projects" / "-workspace-Beacon" / f"{SID_CLAUDE_DRAFT}.jsonl"
    x_wait_jsonl = codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T12-05-00-{SID_CODEX_WAIT}.jsonl"
    c_ssh_jsonl = claude_dir / "projects" / "-workspace-Cedar" / f"{SID_CLAUDE_SSH}.jsonl"
    x_closed_jsonl = codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T11-00-00-{SID_CODEX_CLOSED}.jsonl"

    c_ready_jsonl.write_text(
        json.dumps({"type": "user", "uuid": "init-cu1", "sessionId": SID_CLAUDE_READY, "cwd": "/workspace/Atlas", "gitBranch": "release/v1.5", "timestamp": now_ms, "message": {"role": "user", "content": "检查 Atlas 发布分支状态"}}, ensure_ascii=False) + "\n"
        + json.dumps({"type": "assistant", "uuid": "init-ca1", "sessionId": SID_CLAUDE_READY, "cwd": "/workspace/Atlas", "timestamp": now_ms + 8000, "message": {"id": "init-cm1", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Atlas `release/v1.5` 就绪，等待你的下一条指令。"}], "usage": {"input_tokens": 900, "output_tokens": 180, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 0}}}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    x_ready_jsonl.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in [
            {"timestamp": now_ms, "type": "session_meta", "payload": {"id": SID_CODEX_READY, "cwd": "/workspace/Atlas", "git": {"branch": "feat/bidir"}}},
            {"timestamp": now_ms + 1000, "type": "response_item", "payload": {"type": "message", "role": "user", "id": "init-xu1", "content": [{"type": "input_text", "text": "准备 Atlas Codex 双向验证"}]}},
            {"timestamp": now_ms + 5000, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "init-xa1", "status": "completed", "content": [{"type": "output_text", "text": "Codex Atlas 原终端已空闲就绪，可直接从 Web 发送指令。"}]}},
            {"timestamp": now_ms + 6000, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "init-xt1", "last_agent_message": "Codex Atlas 原终端已空闲就绪"}},
        ]) + "\n",
        encoding="utf-8",
    )
    c_draft_jsonl.write_text(
        json.dumps({"type": "user", "uuid": "dr-u1", "sessionId": SID_CLAUDE_DRAFT, "cwd": "/workspace/Beacon", "gitBranch": "fix/draft", "timestamp": now_ms, "message": {"role": "user", "content": "排查 Beacon 草稿冲突"}}, ensure_ascii=False) + "\n"
        + json.dumps({"type": "assistant", "uuid": "dr-a1", "sessionId": SID_CLAUDE_DRAFT, "cwd": "/workspace/Beacon", "timestamp": now_ms + 5000, "message": {"id": "dr-m1", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Beacon 原终端已输入半截未提交草稿，用于验证防误发拦截。"}], "usage": {"input_tokens": 400, "output_tokens": 100, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    x_wait_jsonl.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in [
            {"timestamp": now_ms, "type": "session_meta", "payload": {"id": SID_CODEX_WAIT, "cwd": "/workspace/Beacon", "git": {"branch": "feat/approve"}}},
            {"timestamp": now_ms + 2000, "type": "response_item", "payload": {"type": "message", "role": "user", "id": "wt-u1", "content": [{"type": "input_text", "text": "运行完整压测脚本"}]}},
            {"timestamp": now_ms + 5000, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "wt-a1", "status": "completed", "content": [{"type": "output_text", "text": "执行压测命令前需要你在原终端批准。"}]}},
            {"timestamp": now_ms + 6000, "type": "event_msg", "payload": {"type": "request_user_input", "reason": "需要人工审批执行 pytest 压测"}},
        ]) + "\n",
        encoding="utf-8",
    )
    c_ssh_jsonl.write_text(
        json.dumps({"type": "user", "uuid": "ssh-u1", "sessionId": SID_CLAUDE_SSH, "cwd": "/workspace/Cedar", "gitBranch": "main", "timestamp": now_ms, "message": {"role": "user", "content": "普通 SSH 只读会话"}}, ensure_ascii=False) + "\n"
        + json.dumps({"type": "assistant", "uuid": "ssh-a1", "sessionId": SID_CLAUDE_SSH, "cwd": "/workspace/Cedar", "timestamp": now_ms + 3000, "message": {"id": "ssh-m1", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "该会话不在专用 tmux 中，仅可阅读与复制指令。"}], "usage": {"input_tokens": 200, "output_tokens": 50, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    x_closed_jsonl.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in [
            {"timestamp": now_ms - 600_000, "type": "session_meta", "payload": {"id": SID_CODEX_CLOSED, "cwd": "/workspace/Delta", "git": {"branch": "main"}}},
            {"timestamp": now_ms - 590_000, "type": "response_item", "payload": {"type": "message", "role": "user", "id": "cl-u1", "content": [{"type": "input_text", "text": "历史已关闭会话"}]}},
            {"timestamp": now_ms - 580_000, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "cl-a1", "status": "completed", "content": [{"type": "output_text", "text": "进程已退出，禁止 resume 或新建副本。"}]}},
        ]) + "\n",
        encoding="utf-8",
    )

    lock_x_ready = codex_dir / "thread-writer-locks" / f"{SID_CODEX_READY}.lock"
    lock_x_wait = codex_dir / "thread-writer-locks" / f"{SID_CODEX_WAIT}.lock"
    lock_x_ready.write_text("lock", encoding="utf-8")
    lock_x_wait.write_text("lock", encoding="utf-8")

    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=claude_dir,
        codex_dir=codex_dir,
        tmux_socket=ns.socket,
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=ns.port,
        refresh_interval_ms=1000,
        message_poll_ms=500,
    )
    tmux = TmuxController(cfg)
    tmux.run(["kill-server"])

    tmux.run(["new-session", "-d", "-x", "100", "-y", "24", "-s", "qa-cc-ready", f"{sys.executable} {agent_py} ready claude {SID_CLAUDE_READY} /workspace/Atlas {c_ready_jsonl} {claude_dir}/sessions/pending_c1.json"])
    tmux.run(["new-session", "-d", "-x", "100", "-y", "24", "-s", "qa-cx-ready", f"{sys.executable} {agent_py} ready codex {SID_CODEX_READY} /workspace/Atlas {x_ready_jsonl}"])
    tmux.run(["new-session", "-d", "-x", "100", "-y", "24", "-s", "qa-cc-draft", f"{sys.executable} {agent_py} draft claude {SID_CLAUDE_DRAFT} /workspace/Beacon {c_draft_jsonl}"])
    tmux.run(["new-session", "-d", "-x", "100", "-y", "24", "-s", "qa-cx-wait", f"{sys.executable} {agent_py} wait codex {SID_CODEX_WAIT} /workspace/Beacon {x_wait_jsonl}"])
    time.sleep(0.9)

    panes = {p.session_name: p for p in tmux.list_panes()}
    all_os = {p.pid: p for p in scan_user_processes()}
    p_cr = all_os[panes["qa-cc-ready"].pane_pid]
    p_xr = all_os[panes["qa-cx-ready"].pane_pid]
    p_cd = all_os[panes["qa-cc-draft"].pane_pid]
    p_xw = all_os[panes["qa-cx-wait"].pane_pid]

    for pid, ps, sid, cwd in (
        (p_cr.pid, p_cr.proc_start, SID_CLAUDE_READY, "/workspace/Atlas"),
        (p_cd.pid, p_cd.proc_start, SID_CLAUDE_DRAFT, "/workspace/Beacon"),
        (99003, "99003", SID_CLAUDE_SSH, "/workspace/Cedar"),
    ):
        (claude_dir / "sessions" / f"{pid}.json").write_text(
            json.dumps({"pid": pid, "procStart": ps, "sessionId": sid, "cwd": cwd, "status": "idle", "startedAt": now_ms, "updatedAt": now_ms, "statusUpdatedAt": now_ms}),
            encoding="utf-8",
        )

    def _scan_procs() -> list[ProcInfo]:
        live = {p.pid: p for p in scan_user_processes()}
        out: list[ProcInfo] = []
        for bp, cwd, cmd, fds in (
            (p_cr, "/workspace/Atlas", "claude", []),
            (p_xr, "/workspace/Atlas", "/usr/bin/codex", [str(lock_x_ready)]),
            (p_cd, "/workspace/Beacon", "claude", []),
            (p_xw, "/workspace/Beacon", "/usr/bin/codex", [str(lock_x_wait)]),
        ):
            cur = live.get(bp.pid)
            if cur and cur.proc_start == bp.proc_start:
                out.append(ProcInfo(pid=cur.pid, ppid=cur.ppid, state=cur.state, proc_start=cur.proc_start, tty=cur.tty, cwd=cwd, cmdline=cmd, argv=[cmd], open_fds=fds))
        # 普通 SSH 只读进程
        out.append(ProcInfo(pid=99003, ppid=1, state="S", proc_start="99003", tty="/dev/pts/99", cwd="/workspace/Cedar", cmdline="claude", argv=["claude"]))
        return out

    svc = CCDashService(cfg, proc_scanner=_scan_procs, tmux_controller=tmux)
    svc.sender = SessionSender(svc, confirm_timeout_ms=15000, stable_check_ms=80)
    app = create_app(cfg, service=svc)

    def _cleanup(*_args):
        tmux.run(["kill-server"])
        sys.exit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    uvicorn.run(app, host="127.0.0.1", port=ns.port, log_level="warning")


if __name__ == "__main__":
    main()
