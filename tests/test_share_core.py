"""核心功能验证：
1. 直接运行 claude（shim）→ 自动在专用 tmux 中共享（且正确兼容 .bashrc 中 `exec zsh` 的前置注入）
2. 本地终端 A 与另一终端 B `ccdash attach` 实时共享同一屏幕
3. Web 原生 PTY WebSocket (`/api/sessions/claude/<sid>/pty`) 与本地终端双向实时同步（画面一致、双向输入同步、中文 UTF-8 无损、窗口尺寸动态自适应、鉴权保护、断开 Web 不影响后台 Claude）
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

import pytest
from fastapi.testclient import TestClient

from ccdash.config import CCDashConfig
from ccdash.core.proc_scan import scan_user_processes
from ccdash.core.service import CCDashService
from ccdash.tmux_ctrl import launcher
from ccdash.tmux_ctrl.server import TmuxController
from ccdash.web.api import create_app

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="需要 tmux")

FAKE_CLAUDE = """#!/bin/sh
echo "CLAUDE-NATIVE-READY args=$*"
while IFS= read -r line; do echo "SYNC:$line"; done
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    sock = f"ccd-test-{uuid.uuid4().hex[:8]}"
    outer = f"outer-{uuid.uuid4().hex[:8]}"
    home = tmp_path / "home"
    claude_dir = home / ".claude"
    (claude_dir / "sessions").mkdir(parents=True)
    (claude_dir / "projects").mkdir(parents=True)
    (home / ".bashrc").write_text(
        "# user rc\nif [ -t 1 ] && [ -x /usr/bin/zsh ]; then\n    exec /usr/bin/zsh\nfi\nexport TAIL=1\n"
    )
    (home / ".zshrc").write_text("# user zshrc\n")
    real_bin = tmp_path / "bin"
    real_bin.mkdir()
    p = real_bin / "claude"
    p.write_text(FAKE_CLAUDE)
    p.chmod(0o755)
    monkeypatch.setenv("CCDASH_TMUX_SOCKET", sock)
    monkeypatch.setenv("CCDASH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CCDASH_USER_HOME", str(home))
    monkeypatch.setenv("CCDASH_CLAUDE_DIR", str(claude_dir))
    monkeypatch.setenv("PATH", f"{real_bin}:{os.environ['PATH']}")
    cfg = CCDashConfig.from_env()
    yield cfg, sock, outer, real_bin
    for s in (sock, outer):
        subprocess.run(["tmux", "-L", s, "kill-server"], capture_output=True)


def _outer(outer: str, name: str, cmd: str):
    subprocess.run(
        ["tmux", "-L", outer, "-f", "/dev/null", "new-session", "-d", "-s", name, "-x", "110", "-y", "30", cmd],
        check=True,
    )


def _screen(outer: str, name: str) -> str:
    return subprocess.run(["tmux", "-L", outer, "capture-pane", "-p", "-t", name], capture_output=True, text=True).stdout


def _wait(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


def _ccdash(*a: str) -> str:
    return f"{sys.executable} -m ccdash.cli {' '.join(a)}"


def test_passthrough_rules_claude_only(env, monkeypatch):
    cfg, *_ = env
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert launcher.PROVIDERS == ("claude",)
    assert launcher.passthrough_reason(cfg, "claude", []) is None
    assert launcher.passthrough_reason(cfg, "claude", ["fix the bug"]) is None
    assert launcher.passthrough_reason(cfg, "claude", ["--resume", "abc"]) is None
    assert launcher.passthrough_reason(cfg, "claude", ["-p", "hi"]) == "flag"
    assert launcher.passthrough_reason(cfg, "claude", ["--version"]) == "flag"
    assert launcher.passthrough_reason(cfg, "claude", ["mcp", "list"]) == "subcommand"
    monkeypatch.setenv("CCDASH_BYPASS", "1")
    assert launcher.passthrough_reason(cfg, "claude", []) == "CCDASH_BYPASS"
    monkeypatch.delenv("CCDASH_BYPASS")
    monkeypatch.setenv("TMUX", f"/tmp/tmux-1000/{cfg.tmux_socket},1,0")
    assert launcher.passthrough_reason(cfg, "claude", []) == "already-shared"
    monkeypatch.delenv("TMUX")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert launcher.passthrough_reason(cfg, "claude", []) == "non-interactive"


def test_setup_claude_only_and_bashrc_exec_zsh_placement(env):
    cfg, *_ = env
    shims = launcher.shim_dir(cfg)
    shims.mkdir(parents=True, exist_ok=True)
    # 模拟遗留的旧 shim，验证 setup 会主动清理
    (shims / "codex").write_text("# old")
    (shims / "agy").write_text("# old")

    assert launcher.setup(cfg) == 0
    assert launcher.setup(cfg) == 0
    assert {p.name for p in shims.iterdir()} == {"claude"}

    bashrc = (cfg.home_dir / ".bashrc").read_text()
    zshrc = (cfg.home_dir / ".zshrc").read_text()
    assert bashrc.count("ccdash shims >>>") == 1
    assert zshrc.count("ccdash shims >>>") == 1
    # 关键：在 .bashrc 中 PATH 块必须位于 `exec /usr/bin/zsh` 之前
    assert bashrc.index("ccdash shims >>>") < bashrc.index("exec /usr/bin/zsh")

    os.environ["PATH"] = f"{shims}:{os.environ['PATH']}"
    real = launcher.resolve_real_binary("claude", cfg)
    assert real and not real.startswith(str(shims))

    assert launcher.setup(cfg, uninstall=True) == 0
    assert not shims.exists()
    assert "ccdash shims" not in (cfg.home_dir / ".bashrc").read_text()
    assert "ccdash shims" not in (cfg.home_dir / ".zshrc").read_text()


def test_native_terminal_and_web_live_pty_bidirectional_sync(env):
    cfg, sock, outer, real_bin = env
    # 1. 本地 Terminal A 直接运行 claude
    _outer(outer, "A", f"cd {real_bin} && {_ccdash('run', 'claude', '--continue')}; sleep 30")
    assert _wait(lambda: "CLAUDE-NATIVE-READY args=--continue" in _screen(outer, "A")), _screen(outer, "A")

    ctrl = TmuxController(cfg)
    panes = ctrl.list_panes()
    assert len(panes) == 1
    pane = panes[0]

    # 写入真实 Claude <pid>.json 会话登记，供 Web 服务发现绑定
    procs = {p.pid: p for p in scan_user_processes()}
    target_proc = next(
        (p for p in procs.values() if p.tty == pane.pane_tty and "claude" in p.cmdline.lower()),
        procs[pane.pane_pid],
    )
    sid = "11112222-3333-4444-8888-99990000aaaa"
    (cfg.claude_dir / "sessions" / f"{target_proc.pid}.json").write_text(
        json.dumps(
            {
                "pid": target_proc.pid,
                "procStart": target_proc.proc_start,
                "sessionId": sid,
                "cwd": str(real_bin),
                "status": "idle",
                "startedAt": int(time.time() * 1000),
            }
        ),
        encoding="utf-8",
    )

    svc = CCDashService(cfg)
    app = create_app(cfg, service=svc, write_token="pty-secret-tok")

    with TestClient(app) as client:
        # 鉴权校验：无 token 或错误 token 被拒绝 (4401)
        with pytest.raises(Exception):
            with client.websocket_connect(f"/api/sessions/claude/{sid}/pty?token=wrong"):
                pass

        # 2. Web 页面通过原生 PTY WebSocket 连接同一个 Claude 会话
        with client.websocket_connect(
            f"/api/sessions/claude/{sid}/pty?cols=124&rows=34&token=pty-secret-tok"
        ) as ws:
            def _drain_ws_bytes(deadline_s: float = 2.5, expect: str = "") -> str:
                buf = bytearray()
                end = time.time() + deadline_s
                while time.time() < end:
                    ws.send_text('{"type":"ping"}')
                    msg = ws.receive()
                    if msg.get("type") == "websocket.close":
                        raise AssertionError(f"WebSocket unexpectedly closed: {msg}")
                    if msg.get("bytes"):
                        buf.extend(msg["bytes"])
                        decoded = buf.decode("utf-8", errors="ignore")
                        if expect and expect in decoded:
                            return decoded
                    elif msg.get("text"):
                        txt = msg["text"]
                        if '"type": "error"' in txt or '"type":"error"' in txt:
                            raise AssertionError(f"PTY WS returned error: {txt}")
                        if expect and expect in buf.decode("utf-8", errors="ignore"):
                            return buf.decode("utf-8", errors="ignore")
                    time.sleep(0.03)
                return buf.decode("utf-8", errors="ignore")

            # Web 打开即看到与 Terminal A 一模一样的初始原生画面
            init_screen = _drain_ws_bytes(3.0, "CLAUDE-NATIVE-READY")
            assert "CLAUDE-NATIVE-READY args=--continue" in init_screen

            # 3. Web 端敲入中文与指令 → 本地 Terminal A 实时同步显示！
            ws.send_bytes("网页同步输入中文OK\r".encode("utf-8"))
            assert _wait(lambda: "SYNC:网页同步输入中文OK" in _screen(outer, "A")), _screen(outer, "A")
            web_after = _drain_ws_bytes(2.5, "SYNC:网页同步输入中文OK")
            assert "SYNC:网页同步输入中文OK" in web_after

            # 4. 本地 Terminal A 敲入内容 → Web 页面实时同步收到！
            subprocess.run(["tmux", "-L", outer, "send-keys", "-t", "A", "终端本地输入99", "Enter"], check=True)
            web_from_term = _drain_ws_bytes(3.0, "SYNC:终端本地输入99")
            assert "SYNC:终端本地输入99" in web_from_term

            # 5. Web 端调整窗口尺寸 → tmux 窗口尺寸实时自适应为 132x38
            ws.send_text(json.dumps({"type": "resize", "cols": 132, "rows": 38, "force": True}))
            def _check_size() -> bool:
                out = ctrl.run(["display-message", "-t", pane.pane_id, "-p", "#{window_width}x#{window_height}"]).stdout.strip()
                return out == "132x38"
            assert _wait(_check_size, timeout=3.0)

    # 6. 关闭 Web 页面连接后，本地 Terminal A 中的 Claude 会话完好无损继续运行
    subprocess.run(["tmux", "-L", outer, "send-keys", "-t", "A", "still-alive", "Enter"], check=True)
    assert _wait(lambda: "SYNC:still-alive" in _screen(outer, "A")), _screen(outer, "A")


def test_noninteractive_invocation_is_not_wrapped(env):
    cfg, *_ = env
    out = subprocess.run(
        [sys.executable, "-m", "ccdash.cli", "run", "claude", "--version"], capture_output=True, text=True
    )
    assert "CLAUDE-NATIVE-READY args=--version" in out.stdout
    assert launcher.list_sessions(cfg) == []


def test_closed_session_auto_resumes_in_web_pty_and_cli_resume_joins_same_terminal(env):
    """网页点开已关闭的历史会话时，无感自动 `--resume` 拉起原生终端；随后命令行执行 `claude --resume <sid>` 自动共享接入同一终端。"""
    cfg, sock, outer, real_bin = env
    hist_sid = "99998888-7777-4666-8555-444433332222"
    proj_jsonl = cfg.claude_dir / "projects" / "-hist-proj" / f"{hist_sid}.jsonl"
    proj_jsonl.parent.mkdir(parents=True, exist_ok=True)
    proj_jsonl.write_text(
        json.dumps(
            {
                "type": "user",
                "uuid": "hu-1",
                "sessionId": hist_sid,
                "cwd": str(real_bin),
                "timestamp": int(time.time() * 1000) - 5000,
                "message": {"role": "user", "content": "之前的历史问题"},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    svc = CCDashService(cfg)
    app = create_app(cfg, service=svc, write_token="auto-resume-tok")

    with TestClient(app) as client:
        with client.websocket_connect(
            f"/api/sessions/claude/{hist_sid}/pty?cols=120&rows=32&token=auto-resume-tok"
        ) as ws:
            buf = bytearray()
            end = time.time() + 3.0
            while time.time() < end:
                ws.send_text('{"type":"ping"}')
                msg = ws.receive()
                if msg.get("bytes"):
                    buf.extend(msg["bytes"])
                    if f"CLAUDE-NATIVE-READY args=--resume {hist_sid}".encode() in buf:
                        break
                time.sleep(0.03)
            assert f"CLAUDE-NATIVE-READY args=--resume {hist_sid}" in buf.decode("utf-8", errors="ignore")

            # 给自动唤醒的进程写入 <pid>.json 登记，验证命令行执行 `claude --resume <sid>` 直接接入同一个终端（不新建第 2 个会话）
            ctrl = TmuxController(cfg)
            panes = ctrl.list_panes()
            assert len(panes) == 1
            procs = {p.pid: p for p in scan_user_processes()}
            tp = next(
                (p for p in procs.values() if p.tty == panes[0].pane_tty and "claude" in p.cmdline.lower()),
                procs[panes[0].pane_pid],
            )
            (cfg.claude_dir / "sessions" / f"{tp.pid}.json").write_text(
                json.dumps(
                    {
                        "pid": tp.pid,
                        "procStart": tp.proc_start,
                        "sessionId": hist_sid,
                        "cwd": str(real_bin),
                        "status": "idle",
                        "startedAt": int(time.time() * 1000),
                    }
                ),
                encoding="utf-8",
            )

            _outer(outer, "CLI", _ccdash("run", "claude", "--resume", hist_sid))
            assert _wait(lambda: f"CLAUDE-NATIVE-READY args=--resume {hist_sid}" in _screen(outer, "CLI"))
            # 确认依然只有 1 个共享 tmux 会话，且网页与命令行完全共享同一屏幕
            assert len(ctrl.list_panes()) == 1
            ws.send_bytes(b"shared-both-ways\r")
            assert _wait(lambda: "SYNC:shared-both-ways" in _screen(outer, "CLI"))


def test_intranet_shell_rc_env_inheritance_and_takeover(env):
    """验证内网 systemd 场景：自动继承 ~/.zshrc 中的 ANTHROPIC_* / nvm node PATH / 离线 tmux TERMINFO，且支持一键接管旧独立会话。"""
    cfg, sock, outer, real_bin = env
    # 模拟用户在 ~/.zshrc 中配置了内网网关与 token，并安装了 nvm node 和离线 tmux
    (cfg.home_dir / ".zshrc").write_text(
        'export ANTHROPIC_BASE_URL="http://10.88.0.10:3000/api"\n'
        "export ANTHROPIC_AUTH_TOKEN='intranet-tok-123'\n"
        "# export ANTHROPIC_BASE_URL=\"http://commented-out\"\n",
        encoding="utf-8",
    )
    nvm_bin = cfg.home_dir / ".nvm" / "versions" / "node" / "v20.18.0" / "bin"
    nvm_bin.mkdir(parents=True, exist_ok=True)
    tinfo_dir = cfg.home_dir / ".local" / "tmux" / "share" / "terminfo"
    (tinfo_dir / "x").mkdir(parents=True, exist_ok=True)
    (tinfo_dir / "x" / "xterm-256color").write_bytes(b"dummy")
    tlib_dir = cfg.home_dir / ".local" / "tmux" / "lib"
    tlib_dir.mkdir(parents=True, exist_ok=True)

    built_env = launcher.build_agent_launch_env(cfg, real_bin=str(real_bin / "claude"))
    assert built_env["ANTHROPIC_BASE_URL"] == "http://10.88.0.10:3000/api"
    assert built_env["ANTHROPIC_AUTH_TOKEN"] == "intranet-tok-123"
    assert str(nvm_bin) in built_env["PATH"].split(os.pathsep)
    assert built_env["TERMINFO"] == str(tinfo_dir)
    assert str(tlib_dir) in built_env["LD_LIBRARY_PATH"].split(":")

    # 移除模拟空 terminfo 文件以便后续真实系统 tmux 命令正常执行
    (tinfo_dir / "x" / "xterm-256color").unlink()

    # 测试一键接管接口 /takeover
    sid = "77776666-5555-4444-8333-222211110000"
    p_jsonl = cfg.claude_dir / "projects" / "-takeover-proj" / f"{sid}.jsonl"
    p_jsonl.parent.mkdir(parents=True, exist_ok=True)
    p_jsonl.write_text(
        json.dumps(
            {
                "type": "user",
                "uuid": "tu-1",
                "sessionId": sid,
                "cwd": str(real_bin),
                "timestamp": int(time.time() * 1000) - 2000,
                "message": {"role": "user", "content": "旧终端独立对话"},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    svc = CCDashService(cfg)
    app = create_app(cfg, service=svc, write_token="takeover-tok")
    with TestClient(app) as client:
        r = client.post(
            f"/api/sessions/claude/{sid}/takeover",
            headers={"X-CCDash-Token": "takeover-tok", "Origin": "http://127.0.0.1:18799"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["tmux_session"].startswith("ccr-")
        assert launcher.find_running_tmux_session_for_sid(cfg, sid) == body["tmux_session"]
