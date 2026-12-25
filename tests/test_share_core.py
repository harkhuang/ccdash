"""核心功能验证：直接运行 claude/codex（shim）→ 自动共享 → 其他终端 attach / Web 投递看到同一个会话。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from ccdash.config import CCDashConfig
from ccdash.tmux_ctrl import launcher
from ccdash.tmux_ctrl.server import TmuxController

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="需要 tmux")

FAKE_AGENT = """#!/bin/sh
echo "FAKE-READY args=$*"
while IFS= read -r line; do echo "ECHO:$line"; done
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    sock = f"ccd-test-{uuid.uuid4().hex[:8]}"
    outer = f"outer-{uuid.uuid4().hex[:8]}"
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("# user rc\n")
    real_bin = tmp_path / "bin"
    real_bin.mkdir()
    for name in ("claude", "codex", "agy"):
        p = real_bin / name
        p.write_text(FAKE_AGENT)
        p.chmod(0o755)
    monkeypatch.setenv("CCDASH_TMUX_SOCKET", sock)
    monkeypatch.setenv("CCDASH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CCDASH_USER_HOME", str(home))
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
        time.sleep(0.15)
    return False


def _ccdash(*a: str) -> str:
    return f"{sys.executable} -m ccdash.cli {' '.join(a)}"


def test_passthrough_rules(env, monkeypatch):
    cfg, *_ = env
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert launcher.passthrough_reason(cfg, "claude", []) is None
    assert launcher.passthrough_reason(cfg, "claude", ["fix the bug"]) is None
    assert launcher.passthrough_reason(cfg, "claude", ["--resume", "abc"]) is None
    assert launcher.passthrough_reason(cfg, "codex", ["resume", "--last"]) is None
    assert launcher.passthrough_reason(cfg, "claude", ["-p", "hi"]) == "flag"
    assert launcher.passthrough_reason(cfg, "claude", ["--version"]) == "flag"
    assert launcher.passthrough_reason(cfg, "claude", ["mcp", "list"]) == "subcommand"
    assert launcher.passthrough_reason(cfg, "codex", ["exec", "ls"]) == "subcommand"
    monkeypatch.setenv("CCDASH_BYPASS", "1")
    assert launcher.passthrough_reason(cfg, "claude", []) == "CCDASH_BYPASS"
    monkeypatch.delenv("CCDASH_BYPASS")
    monkeypatch.setenv("TMUX", f"/tmp/tmux-1000/{cfg.tmux_socket},1,0")
    assert launcher.passthrough_reason(cfg, "claude", []) == "already-shared"
    monkeypatch.delenv("TMUX")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert launcher.passthrough_reason(cfg, "claude", []) == "non-interactive"


def test_setup_installs_and_removes_shims_idempotently(env):
    cfg, *_ = env
    assert launcher.setup(cfg) == 0
    assert launcher.setup(cfg) == 0
    shims = launcher.shim_dir(cfg)
    assert {p.name for p in shims.iterdir()} == {"claude", "codex", "agy"}
    rc = (cfg.home_dir / ".bashrc").read_text()
    assert rc.count("ccdash shims >>>") == 1 and "# user rc" in rc
    # shim 目录不会被当作“真实”二进制
    os.environ["PATH"] = f"{shims}:{os.environ['PATH']}"
    real = launcher.resolve_real_binary("claude", cfg)
    assert real and not real.startswith(str(shims))
    assert launcher.setup(cfg, uninstall=True) == 0
    assert not shims.exists()
    rc = (cfg.home_dir / ".bashrc").read_text()
    assert "ccdash shims" not in rc and "# user rc" in rc


def test_native_run_is_shared_between_terminals_and_web_delivery(env):
    cfg, sock, outer, real_bin = env
    # 终端 A：用户“原生”运行 claude（此处经 ccdash run，与 shim 完全等价）
    _outer(outer, "A", f"cd {real_bin} && {_ccdash('run', 'claude', '--model', 'x')}; sleep 30")
    assert _wait(lambda: "FAKE-READY args=--model x" in _screen(outer, "A")), _screen(outer, "A")

    ctrl = TmuxController(cfg)
    rows = launcher.list_sessions(cfg)
    assert len(rows) == 1 and rows[0]["provider"] == "claude"
    name = rows[0]["name"]

    # 终端 B：另一个终端 attach 同一个会话，看到同一屏幕
    _outer(outer, "B", _ccdash("attach", "claude"))
    assert _wait(lambda: "FAKE-READY" in _screen(outer, "B")), _screen(outer, "B")
    assert _wait(lambda: launcher.list_sessions(cfg)[0]["clients"] == "2")

    # 从 B 键入 → A 可见
    subprocess.run(["tmux", "-L", outer, "send-keys", "-t", "B", "from-B", "Enter"], check=True)
    assert _wait(lambda: "ECHO:from-B" in _screen(outer, "A")), _screen(outer, "A")

    # Web 侧投递（与 sender 使用同一 paste 通道）→ A、B 都可见
    pane = ctrl.list_panes()[0].pane_id
    ok, msg = ctrl.paste_text_to_pane(pane, "from-web", "t-buf")
    assert ok, msg
    ctrl.send_key_to_pane(pane, "Enter")
    assert _wait(lambda: "ECHO:from-web" in _screen(outer, "A") and "ECHO:from-web" in _screen(outer, "B"))

    # agent 退出 → 会话结束，不留空壳
    subprocess.run(["tmux", "-L", sock, "send-keys", "-t", name, "C-d"], check=True)
    assert _wait(lambda: launcher.list_sessions(cfg) == [])


def test_noninteractive_invocation_is_not_wrapped(env):
    cfg, sock, outer, real_bin = env
    out = subprocess.run(
        [sys.executable, "-m", "ccdash.cli", "run", "claude", "--version"], capture_output=True, text=True
    )
    assert "FAKE-READY args=--version" in out.stdout
    assert launcher.list_sessions(cfg) == []
