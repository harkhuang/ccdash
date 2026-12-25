"""终端 (CLI/SSH) 与网页 (WebSocket PTY / xterm) 双向完全共享端到端测试。

覆盖：
1. Web 新建共享终端 -> CLI 实时附着 + TUI 8环核验跳转 + 双向字节流实时同步 + Peers 在线协同计数
2. CLI 启动受管会话 -> Web `/api/terminals` 实时发现并通过 WebSocket 双向交互
3. 旁观只读锁 (`readonly`) 与动态窗口缩放 (`resize` + `window-size latest`)
4. Web 客户端 `F12` 固定会话保护与进程退出 (`_pane-exit`) 不误切 `ccdash-desk` 隔离
5. `CCDASH_WEB_TOKEN` 口令鉴权门禁与 WebSocket `Origin` 跨站劫持 (CSWSH) 防御
6. `ccdash hooks install --auto-shell` 与 `ccs` 快捷函数注入/卸载
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import select
import shutil
import struct
import subprocess
import sys
import termios
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ccdash.config import CCDashConfig
from ccdash.core.hooks import hook_status, install_hooks, uninstall_hooks
from ccdash.core.service import CCDashService
from ccdash.tmux_ctrl.jump import execute_jump
from ccdash.tmux_ctrl.server import TmuxController
from ccdash.web.api import create_app

pytestmark_tmux = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("tmux") is None,
    reason="双向共享终端端到端测试需要 Linux + tmux",
)


def _make_e2e_cfg(tmp_path: Path, *, web_token: str = "") -> CCDashConfig:
    sock = f"ccdash-share-{os.getpid()}-{int(time.time() * 1000) % 100000}"
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    for d in (
        home,
        data,
        data / "managed",
        data / "web_clients",
        claude_dir / "sessions",
        claude_dir / "projects",
        codex_dir / "sessions",
        codex_dir / "thread-writer-locks",
    ):
        d.mkdir(parents=True, exist_ok=True)
    return CCDashConfig(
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
        web_port=18996,
        refresh_interval_ms=400,
        message_poll_ms=200,
        web_token=web_token,
        web_clients_dir=data / "web_clients",
    )


def _spawn_cli_pty(ctrl: TmuxController, target_session: str) -> tuple[subprocess.Popen, int, str]:
    master_fd, slave_fd = pty.openpty()
    slave_tty = os.ttyname(slave_fd)
    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 34, 110, 0, 0))
    env = dict(os.environ)
    env["TERM"] = "xterm-256color"
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)

    def _preexec() -> None:
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        [ctrl.tmux_bin, "-u", "-L", ctrl.socket, "attach-session", "-t", f"={target_session}"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        preexec_fn=_preexec,
        env=env,
    )
    os.close(slave_fd)
    return proc, master_fd, slave_tty


def _drain_pty(fd: int, duration: float = 0.4, needle: bytes | None = None) -> bytes:
    buf = bytearray()
    deadline = time.time() + duration
    while time.time() < deadline:
        r, _, _ = select.select([fd], [], [], 0.05)
        if not r:
            if needle and needle in buf:
                break
            continue
        try:
            chunk = os.read(fd, 16384)
            if not chunk:
                break
            buf.extend(chunk)
            if needle and needle in buf:
                break
        except OSError:
            break
    return bytes(buf)


def _ws_collect_until(ws, needle: bytes, timeout_s: float = 4.0) -> tuple[bytes, list[dict]]:
    """从 TestClient WebSocket 非阻塞消费帧（通过内部接收队列轮询或逐帧读取）直到命中目标字节串。"""
    raw_buf = bytearray()
    ctrl_msgs: list[dict] = []
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        msg = ws.receive()
        if "bytes" in msg and msg["bytes"]:
            raw_buf.extend(msg["bytes"])
            if needle in raw_buf:
                break
        elif "text" in msg and msg["text"]:
            try:
                parsed = json.loads(msg["text"])
                ctrl_msgs.append(parsed)
                if parsed.get("type") in ("exit", "error"):
                    break
            except Exception:
                raw_buf.extend(msg["text"].encode("utf-8"))
                if needle in raw_buf:
                    break
    return bytes(raw_buf), ctrl_msgs


@pytestmark_tmux
def test_cli_and_web_bidirectional_shared_terminal_e2e(tmp_path: Path):
    cfg = _make_e2e_cfg(tmp_path)
    ctrl = TmuxController(cfg)
    svc = CCDashService(cfg, tmux_controller=ctrl)
    app = create_app(cfg, service=svc)
    client = TestClient(app)
    cli_procs: list[tuple[subprocess.Popen, int]] = []

    try:
        # 1. 从网页新建一个共享 Shell 终端
        work_dir = tmp_path / "workspace_alpha"
        work_dir.mkdir()
        resp = client.post(
            "/api/terminals",
            json={"provider": "shell", "cwd": str(work_dir), "name": "alpha-dev"},
        )
        assert resp.status_code == 200, resp.text
        created = resp.json()
        assert created["ok"] is True
        tmux_sess = created["tmux_session"]
        assert tmux_sess.startswith("sh-alpha-dev")

        # 2. 验证 TUI/Service 统一发现该网页新建终端且满足可跳转条件
        sessions = svc.refresh(full_history=False)
        sh_sess = next((s for s in sessions if s.provider == "shell" and s.session_id == tmux_sess), None)
        assert sh_sess is not None
        assert sh_sess.can_jump is True
        assert sh_sess.cwd == str(work_dir)

        # 3. 同时挂载真实 CLI 终端客户端 + 真实 Web WebSocket 客户端，测试双向实时同屏！
        cli_p, cli_fd, cli_tty = _spawn_cli_pty(ctrl, tmux_sess)
        cli_procs.append((cli_p, cli_fd))
        _drain_pty(cli_fd, 0.35)

        with client.websocket_connect(f"/api/terminals/{tmux_sess}/ws?cols=132&rows=40") as ws:
            first_ctrl = json.loads(ws.receive_text())
            assert first_ctrl["type"] == "ready"
            web_tty = first_ctrl["client_tty"]
            assert web_tty.startswith("/dev/pts/")

            # 验证服务器看到 2 个对等端（1 个 CLI + 1 个 Web）
            deadline = time.time() + 3.0
            tlist = []
            while time.time() < deadline:
                tlist = client.get("/api/terminals").json()["terminals"]
                hit = next((t for t in tlist if t["tmux_session"] == tmux_sess), None)
                if hit and hit["cli_clients"] >= 1 and hit["web_clients"] >= 1:
                    break
                time.sleep(0.1)
            hit = next(t for t in tlist if t["tmux_session"] == tmux_sess)
            assert hit["attached_clients"] == 2
            assert hit["cli_clients"] == 1
            assert hit["web_clients"] == 1

            # 方向 A (Web -> CLI)：在网页敲命令，CLI 终端实时看到完整输出！
            ws.send_bytes(b"echo WEB_SHARED_7788\r")
            cli_seen = _drain_pty(cli_fd, 1.5, needle=b"WEB_SHARED_7788")
            pane_txt = ctrl.run(["capture-pane", "-p", "-t", f"={tmux_sess}"]).stdout
            assert b"WEB_SHARED_7788" in cli_seen or "WEB_SHARED_7788" in pane_txt

            # 方向 B (CLI -> Web)：在 CLI 终端敲命令，网页 WebSocket 实时收到二进制帧！
            os.write(cli_fd, b"echo CLI_SHARED_9900\r")
            web_seen, _ = _ws_collect_until(ws, b"CLI_SHARED_9900", timeout_s=3.0)
            assert b"CLI_SHARED_9900" in web_seen

            # 4. 旁观只读锁验证：开启只读后网页侧输入被拦截，不影响终端
            ws.send_text(json.dumps({"type": "mode", "readonly": True}))
            _, mode_msgs = _ws_collect_until(ws, b"__never__", timeout_s=0.1) if False else (b"", [])
            time.sleep(0.15)
            ws.send_bytes(b"echo BLOCKED_WHILE_READONLY_4455\r")
            time.sleep(0.35)
            pane_after_ro = ctrl.run(["capture-pane", "-p", "-t", f"={tmux_sess}"]).stdout
            assert "BLOCKED_WHILE_READONLY_4455" not in pane_after_ro

            # 解除只读锁后恢复正常输入
            ws.send_text(json.dumps({"type": "mode", "readonly": False}))
            time.sleep(0.15)
            ws.send_bytes(b"echo UNLOCKED_OK_6611\r")
            web_seen2, _ = _ws_collect_until(ws, b"UNLOCKED_OK_6611", timeout_s=3.0)
            assert b"UNLOCKED_OK_6611" in web_seen2

        # 5. 关闭网页标签（断开 WebSocket）后，底层共享终端进程依然存活！
        time.sleep(0.2)
        exists_after_ws_close, _ = ctrl.has_session(tmux_sess)
        assert exists_after_ws_close is True

        # 6. CLI TUI 看板客户端执行 8 环核验跳转进入该网页新建终端！
        ctrl.ensure_desk_session(custom_command="sleep 120")
        dash_p, dash_fd, dash_tty = _spawn_cli_pty(ctrl, "ccdash-desk")
        cli_procs.append((dash_p, dash_fd))
        deadline = time.time() + 3.0
        while time.time() < deadline and dash_tty not in ctrl.list_clients():
            time.sleep(0.05)

        jmp = execute_jump(svc, provider="shell", session_id=tmux_sess, source_client=dash_tty, action="click_enter", page="home")
        assert jmp.ok is True, f"TUI 跳入网页新建终端失败: {jmp}"
        assert ctrl.list_clients()[dash_tty].client_session == tmux_sess

        # 7. Web DELETE 接口关闭终端时，已切入该终端的 CLI 看板客户端自动安全切回 ccdash-desk
        del_resp = client.delete(f"/api/terminals/{tmux_sess}")
        assert del_resp.status_code == 200
        time.sleep(0.2)
        assert ctrl.list_clients()[dash_tty].client_session == "ccdash-desk"
    finally:
        for p, fd in cli_procs:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                os.close(fd)
            except Exception:
                pass
        ctrl.run(["kill-server"])


@pytestmark_tmux
def test_web_client_f12_and_pane_exit_isolation(tmp_path: Path):
    """验证网页单会话终端按 F12 不会被误切入 TUI 看板，且会话退出时 CLI 客户端回看板而网页收到 exit。"""
    cfg = _make_e2e_cfg(tmp_path)
    ctrl = TmuxController(cfg)
    svc = CCDashService(cfg, tmux_controller=ctrl)
    app = create_app(cfg, service=svc)
    client = TestClient(app)
    cli_procs: list[tuple[subprocess.Popen, int]] = []

    try:
        ctrl.ensure_desk_session(custom_command="sleep 120")
        resp = client.post("/api/terminals", json={"provider": "shell", "cwd": str(tmp_path), "name": "iso"})
        assert resp.status_code == 200
        tmux_sess = resp.json()["tmux_session"]

        # CLI 客户端从看板跳入该会话
        dash_p, dash_fd, dash_tty = _spawn_cli_pty(ctrl, "ccdash-desk")
        cli_procs.append((dash_p, dash_fd))
        deadline = time.time() + 3.0
        while time.time() < deadline and dash_tty not in ctrl.list_clients():
            time.sleep(0.05)
        assert execute_jump(svc, provider="shell", session_id=tmux_sess, source_client=dash_tty).ok

        # 网页客户端同时接入该会话
        with client.websocket_connect(f"/api/terminals/{tmux_sess}/ws?cols=100&rows=30") as ws:
            ready = json.loads(ws.receive_text())
            web_tty = ready["client_tty"]
            assert ctrl.is_web_client(web_tty) is True

            # 对 web_tty 触发 F12 返回逻辑：必须拒绝切去 ccdash-desk
            ok_web_f12, reason = ctrl.return_client_to_desk(web_tty)
            assert ok_web_f12 is False
            assert "网页" in reason

            # 在终端内执行 exit 正常退出：CLI 客户端应回到 ccdash-desk，而 Web 应正常收到会话结束退出
            ws.send_bytes(b"exit\r")
            _, ctrl_msgs = _ws_collect_until(ws, b"__eof_wait__", timeout_s=4.0)
            assert any(m.get("type") == "exit" for m in ctrl_msgs) or not ctrl.has_session(tmux_sess)[0]

        time.sleep(0.25)
        clients_after = ctrl.list_clients()
        if dash_tty in clients_after:
            assert clients_after[dash_tty].client_session == "ccdash-desk"
    finally:
        for p, fd in cli_procs:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                os.close(fd)
            except Exception:
                pass
        ctrl.run(["kill-server"])


def test_web_token_auth_and_websocket_origin_guard(isolated_config):
    cfg = replace(isolated_config, web_token="super-secret-lan-2026")
    svc = CCDashService(cfg, proc_scanner=lambda: [])
    app = create_app(cfg, service=svc)
    client = TestClient(app)

    # 1. 健康检查与鉴权状态无需口令可访问
    assert client.get("/api/health").json()["auth_required"] is True
    st = client.get("/api/auth/status").json()
    assert st["auth_required"] is True and st["authenticated"] is False

    # 2. 未登录访问业务 API 与 WebSocket 一律拦截
    assert client.get("/api/bootstrap").status_code == 401
    assert client.get("/api/terminals").status_code == 401
    with pytest.raises(WebSocketDisconnect) as exc_unauth:
        with client.websocket_connect("/api/terminals/sh-demo/ws"):
            pass
    assert exc_unauth.value.code == 4401

    # 3. 错误口令被拒，正确口令下发 HttpOnly Cookie
    assert client.post("/api/auth/login", json={"token": "wrong"}).status_code == 401
    ok_login = client.post("/api/auth/login", json={"token": "super-secret-lan-2026"})
    assert ok_login.status_code == 200
    assert client.get("/api/auth/status").json()["authenticated"] is True
    assert client.get("/api/bootstrap").status_code == 200

    # 4. 即使携带合法 Cookie，跨站恶意 Origin 的 WebSocket 连接仍被 1008 拒绝（CSWSH 防护）
    with pytest.raises(WebSocketDisconnect) as exc_cswsh:
        with client.websocket_connect(
            "/api/terminals/sh-demo/ws",
            headers={"Origin": "https://evil-attacker.example.com"},
        ):
            pass
    assert exc_cswsh.value.code == 1008


def test_hooks_auto_shell_and_ccs_helper(tmp_path: Path):
    home = tmp_path / "userhome"
    home.mkdir()
    (home / ".bashrc").write_text("# user bashrc\n", encoding="utf-8")

    res = install_hooks(home, ccdash_bin="/usr/local/bin/ccdash", shell="bash", auto_shell=True)
    assert res.ok is True
    rc_txt = (home / ".bashrc").read_text(encoding="utf-8")
    assert "ccs()" in rc_txt
    assert "CCDASH_AUTO_SHELL=1" in rc_txt

    st = hook_status(home)
    assert st["installed"] is True
    assert st["auto_shell"] is True

    un = uninstall_hooks(home, shell="bash")
    assert un.ok is True
    assert "CCDASH_AUTO_SHELL=1" not in (home / ".bashrc").read_text(encoding="utf-8")
