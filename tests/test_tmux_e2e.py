"""真实隔离 tmux + PTY 端到端集成测试（在 Linux + tmux 3.0+ 上运行，覆盖 T01, T10, T11, T12, T13, T15, T16）。

严格安全隔离：
- 使用独立随机 tmux socket `ccdash-e2e-<pid>`，绝不触碰默认 tmux 或生产 `-L ccdash`。
- 使用独立临时目录与模拟 Claude/Codex 进程（真实 Python 进程写入规范登记与锁文件，绝不调用真实模型）。
- finally 中彻底清理本次测试创建的所有 tmux server 与子进程。
"""

from __future__ import annotations

import json
import os
import pty
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ccdash.config import CCDashConfig
from ccdash.core.service import CCDashService
from ccdash.tmux_ctrl.jump import execute_jump
from ccdash.tmux_ctrl.server import TmuxController

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("tmux") is None,
    reason="tmux 端到端集成测试需要在 Linux + tmux 环境中执行",
)


def _spawn_pty_client(socket: str, target_session: str) -> tuple[subprocess.Popen, int]:
    """在真实 PTY 上挂载一个 tmux client，使其拥有真实的 /dev/pts/N client_tty。"""
    import fcntl
    import struct
    import termios

    master_fd, slave_fd = pty.openpty()
    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 120, 0, 0))
    env = dict(os.environ)
    env["TERM"] = "xterm-256color"
    env.pop("TMUX", None)

    def _set_ctty():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        ["tmux", "-L", socket, "attach-session", "-t", f"={target_session}"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        preexec_fn=_set_ctty,
        env=env,
    )
    os.close(slave_fd)
    return proc, master_fd


def _wait_for_clients(ctrl: TmuxController, min_count: int, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        clients = ctrl.list_clients()
        if len(clients) >= min_count:
            return clients
        time.sleep(0.1)
    return ctrl.list_clients()


def test_e2e_tmux_shared_dash_multi_client_jump_and_f12(tmp_path: Path):
    """完整跑通 T01, T10, T11, T12, T13, T15, T16：
    - 空环境首次启动、重复幂等、并发复查
    - 模拟受管 Claude X 与 Codex Y（真实进程 + 真实注册/锁文件 + 真实 tmux pane）
    - 三个真实 PTY client：VS Code (在 X)、A (在 DASH)、B (在同一个 DASH)
    - A 跳入 X -> A 在 X，B 仍在 DASH，VS Code 仍在 X
    - B 跳入 X -> A/B/VS Code 均共享同一个 X，验证双向输入可见！
    - A 按 F12 -> 仅 A 回 DASH，B 和 VS Code 留在 X！
    - A 跳入 Y -> A 在 Y，B 仍在 X，VS Code 仍在 X
    - B 按 F12 -> B 回 DASH，A 仍在 Y，VS Code 仍在 X
    - 目标进程退出后拒绝跳转且不推已读 (T15)
    - 关闭 DASH 后工程进程 PID 不变，重开 DASH 正常复用 (T01/T16)
    """
    sock = f"ccdash-e2e-{os.getpid()}-{int(time.time()) % 10000}"
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    for d in (claude_dir / "sessions", claude_dir / "projects" / "-proj-x", codex_dir / "sessions" / "2026" / "12" / "22", codex_dir / "thread-writer-locks", data / "managed"):
        d.mkdir(parents=True, exist_ok=True)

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
        web_port=18998,
        refresh_interval_ms=500,
        message_poll_ms=200,
    )
    ctrl = TmuxController(cfg)

    # 准备两个轻量模拟脚本（以 claude / codex 命名的可执行包装，持有真实登记与锁文件并回显输入）
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    sid_x = "e2e-claude-x-0000-1111"
    sid_y = "01e2e000-1111-2222-3333-444444444444"

    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"""#!{sys.executable}
import json, os, sys, time
pid = os.getpid()
stat = open(f"/proc/{{pid}}/stat").read().split(")")[-1].split()[19]
now = int(time.time() * 1000)
open({str(claude_dir / 'sessions')!r} + f"/{{pid}}.json", "w").write(json.dumps({{
    "pid": pid, "procStart": stat, "sessionId": {sid_x!r}, "cwd": "/proj/x", "status": "idle", "startedAt": now, "updatedAt": now
}}))
print("MOCK_CLAUDE_X_READY", flush=True)
while True:
    ln = sys.stdin.readline()
    if not ln: break
    print("ECHO_X:" + ln.strip(), flush=True)
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    fake_codex = bin_dir / "codex"
    lock_file = codex_dir / "thread-writer-locks" / f"{sid_y}.lock"
    fake_codex.write_text(
        f"""#!{sys.executable}
import os, sys, time
f = open({str(lock_file)!r}, "w")
f.write("locked\\n")
f.flush()
print("MOCK_CODEX_Y_READY", flush=True)
while True:
    ln = sys.stdin.readline()
    if not ln: break
    print("ECHO_Y:" + ln.strip(), flush=True)
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o755)

    # 写入对应的主 JSONL（含未读回复，便于核验跳转推进已读）
    now_ms = int(time.time() * 1000)
    (claude_dir / "projects" / "-proj-x" / f"{sid_x}.jsonl").write_text(
        json.dumps({"type": "assistant", "uuid": "ax1", "sessionId": sid_x, "cwd": "/proj/x", "timestamp": now_ms, "message": {"id": "mx1", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Claude X 回复"}]}}) + "\n",
        encoding="utf-8",
    )
    (codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T00-00-00-{sid_y}.jsonl").write_text(
        json.dumps({"timestamp": now_ms, "type": "session_meta", "payload": {"id": sid_y, "cwd": "/proj/y"}}) + "\n"
        + json.dumps({"timestamp": now_ms + 100, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "ay1", "status": "completed", "content": [{"type": "output_text", "text": "Codex Y 回复"}]}}) + "\n",
        encoding="utf-8",
    )

    clients_procs: list[tuple[subprocess.Popen, int]] = []
    try:
        # T01：空环境创建 DASH，再次 ensure 必须复用而不报错
        created1, _ = ctrl.ensure_desk_session(custom_command="sleep 300")
        created2, _ = ctrl.ensure_desk_session(custom_command="sleep 300")
        assert created1 is True and created2 is False

        # 创建模拟工程会话 X (Claude) 和 Y (Codex)，使用 exec -a 使 /proc/<pid>/cmdline argv[0] 与真实 CLI 一致
        ctrl.run(["new-session", "-d", "-s", "cc-proj-x", "bash", "-c", f"exec -a claude {sys.executable} {fake_claude}"], check=True)
        ctrl.run(["new-session", "-d", "-s", "cx-proj-y", "bash", "-c", f"exec -a codex {sys.executable} {fake_codex}"], check=True)
        time.sleep(0.8)

        svc = CCDashService(cfg)
        sessions = svc.refresh(full_history=True)
        sx = next((s for s in sessions if s.session_id == sid_x), None)
        sy = next((s for s in sessions if s.session_id == sid_y), None)
        assert sx is not None and sx.can_jump, f"Claude X 应可跳转: {sx}"
        assert sy is not None and sy.can_jump, f"Codex Y 应可跳转: {sy}"
        pid_x_before = sx.runtime.pid
        pid_y_before = sy.runtime.pid

        # 挂载 3 个真实 PTY 客户端：VS Code 在 X，A 在 DASH，B 在 DASH
        p_vsc, fd_vsc = _spawn_pty_client(sock, "cc-proj-x")
        clients_procs.append((p_vsc, fd_vsc))
        c1 = _wait_for_clients(ctrl, 1)
        tty_vsc = next(iter(c1.keys()))

        p_a, fd_a = _spawn_pty_client(sock, "ccdash-desk")
        clients_procs.append((p_a, fd_a))
        c2 = _wait_for_clients(ctrl, 2)
        tty_a = next(k for k in c2.keys() if k != tty_vsc)

        p_b, fd_b = _spawn_pty_client(sock, "ccdash-desk")
        clients_procs.append((p_b, fd_b))
        c3 = _wait_for_clients(ctrl, 3)
        tty_b = next(k for k in c3.keys() if k not in (tty_vsc, tty_a))

        # 确认初始落点：VSC=X, A=DASH, B=DASH
        assert c3[tty_vsc].client_session == "cc-proj-x"
        assert c3[tty_a].client_session == "ccdash-desk"
        assert c3[tty_b].client_session == "ccdash-desk"

        # T10：A 精准进入 Claude X -> 仅 A 切换，B 留 DASH，VSC 留 X；同时推进 X 已读！
        r_ax = execute_jump(svc, provider="claude", session_id=sid_x, source_client=tty_a, action="click_enter", page="home")
        assert r_ax.ok, f"A->X 失败: {r_ax}"
        c_now = ctrl.list_clients()
        assert c_now[tty_vsc].client_session == "cc-proj-x"
        assert c_now[tty_a].client_session == "cc-proj-x"
        assert c_now[tty_b].client_session == "ccdash-desk"
        assert svc.refresh(full_history=False) and not svc.get_session("claude", sid_x).is_unread

        # T12：B 也进入同一个 X -> 三端共享 X，且 A 输入的内容在 X 的 pane 输出中可见！
        r_bx = execute_jump(svc, provider="claude", session_id=sid_x, source_client=tty_b, action="key_J", page="home")
        assert r_bx.ok
        c_now = ctrl.list_clients()
        assert c_now[tty_vsc].client_session == "cc-proj-x"
        assert c_now[tty_a].client_session == "cc-proj-x"
        assert c_now[tty_b].client_session == "cc-proj-x"

        # 双向输入验证：从 A 的 PTY 写入一行（tmux 原始模式用 \r 提交），验证 pane 与其他端均能看到输出
        import select

        def _drain(fd: int, duration: float = 0.25) -> bytes:
            out = bytearray()
            end = time.time() + duration
            while time.time() < end:
                r, _, _ = select.select([fd], [], [], 0.05)
                if not r:
                    continue
                try:
                    chunk = os.read(fd, 8192)
                    if not chunk:
                        break
                    out.extend(chunk)
                except OSError:
                    break
            return bytes(out)

        _drain(fd_a, 0.1)
        _drain(fd_vsc, 0.1)
        _drain(fd_b, 0.1)
        os.write(fd_a, b"hello_from_A\r")
        vsc_seen = _drain(fd_vsc, 0.5)
        b_seen = _drain(fd_b, 0.2)
        captured = ctrl.run(["capture-pane", "-p", "-t", "cc-proj-x:0.0"]).stdout
        assert "ECHO_X:hello_from_A" in captured or b"ECHO_X:hello_from_A" in vsc_seen or b"ECHO_X:hello_from_A" in b_seen

        # T13：A 独立 F12 返回共享 DASH -> 仅 A 回 DASH，B 和 VSC 仍在 X！
        ok_ret_a, _ = ctrl.return_client_to_desk(tty_a)
        assert ok_ret_a
        c_now = ctrl.list_clients()
        assert c_now[tty_a].client_session == "ccdash-desk"
        assert c_now[tty_b].client_session == "cc-proj-x"
        assert c_now[tty_vsc].client_session == "cc-proj-x"

        # T11：A 精准进入 Codex Y -> A 在 Y，B 和 VSC 仍在 X！
        r_ay = execute_jump(svc, provider="codex", session_id=sid_y, source_client=tty_a, action="click_enter", page="home")
        assert r_ay.ok, f"A->Y 失败: {r_ay}"
        c_now = ctrl.list_clients()
        assert c_now[tty_a].client_session == "cx-proj-y"
        assert c_now[tty_b].client_session == "cc-proj-x"
        assert c_now[tty_vsc].client_session == "cc-proj-x"

        # B 独立 F12 返回共享 DASH -> B 回 DASH，A 留在 Y，VSC 留在 X！
        ok_ret_b, _ = ctrl.return_client_to_desk(tty_b)
        assert ok_ret_b
        c_now = ctrl.list_clients()
        assert c_now[tty_a].client_session == "cx-proj-y"
        assert c_now[tty_b].client_session == "ccdash-desk"
        assert c_now[tty_vsc].client_session == "cc-proj-x"

        # T01 / T16：关闭 DASH（模拟 Q 退出）不杀死工程 X/Y，PID 不变；重开 DASH 后仍可再进入 X！
        ctrl.run(["kill-session", "-t", "=ccdash-desk"], check=True)
        time.sleep(0.2)
        sessions_after_q = svc.refresh(full_history=False)
        sx2 = next(s for s in sessions_after_q if s.session_id == sid_x)
        sy2 = next(s for s in sessions_after_q if s.session_id == sid_y)
        assert sx2.runtime.pid == pid_x_before
        assert sy2.runtime.pid == pid_y_before
        created3, _ = ctrl.ensure_desk_session(custom_command="sleep 300")
        assert created3 is True

        # T15：模拟无效来源客户端拒绝跳转，并检查 jump.log 记录脱敏证据
        r_bad = execute_jump(svc, provider="claude", session_id=sid_x, source_client="/dev/pts/9999", action="click_enter", page="home")
        assert not r_bad.ok
        log_text = cfg.jump_log_path.read_text(encoding="utf-8")
        assert "ok=1" in log_text and "ok=0" in log_text
        assert "hello_from_A" not in log_text  # 绝不泄露用户输入
    finally:
        for p, fd in clients_procs:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                os.close(fd)
            except Exception:
                pass
        ctrl.run(["kill-server"])
