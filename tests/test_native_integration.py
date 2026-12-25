"""原生集成测试：tmux 版本/能力、shell 透明钩子、外部会话接管、Web/TUI 接管入口与透明启动 e2e。"""

from __future__ import annotations

import json
import os
import pty
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ccdash.config import CCDashConfig
from ccdash.core.hooks import (
    HOOK_BEGIN,
    HOOK_END,
    build_hook_block,
    find_conflicts,
    hook_status,
    install_hooks,
    uninstall_hooks,
)
from ccdash.core.proc_scan import ProcInfo
from ccdash.core.service import CCDashService
from ccdash.core.takeover import TakeoverResult, takeover_external
from ccdash.models import RuntimeStatus, Session, TerminalBinding
from ccdash.tmux_ctrl.launcher import start_transparent_session
from ccdash.tmux_ctrl.server import (
    MIN_TMUX_VERSION,
    TmuxController,
    TmuxPaneInfo,
    parse_tmux_version,
    resolve_tmux_binary,
)
from ccdash.tui.app import CCDashTUI
from ccdash.tui.input_parser import InputEvent
from ccdash.web.api import create_app

from conftest import DummyTmux, make_claude_session_reg, write_jsonl


# ── tmux 版本检查 / 二进制解析 ────────────────────────────────────────────────

def test_parse_tmux_version_variants():
    assert parse_tmux_version("tmux 3.4") == (3, 4)
    assert parse_tmux_version("tmux 3.2a") == (3, 2)
    assert parse_tmux_version("tmux next-3.5") == (3, 5)
    assert parse_tmux_version("tmux 2.9") == (2, 9)
    assert parse_tmux_version("garbage") is None
    assert MIN_TMUX_VERSION == (3, 2)


def test_tmux_controller_min_version_check(isolated_config, monkeypatch):
    ctrl = TmuxController(isolated_config)

    for raw, ok in [("tmux 3.2a", True), ("tmux next-3.4", True), ("tmux 3.1a", False), ("bad", False)]:
        monkeypatch.setattr(
            ctrl,
            "run",
            lambda args, _raw=raw, **kw: subprocess.CompletedProcess(["tmux"], 0, _raw + "\n", ""),
        )
        if ok:
            assert ctrl.ensure_min_version() >= (3, 2)
        else:
            with pytest.raises(Exception):
                ctrl.ensure_min_version()


def test_resolve_tmux_binary_priority(isolated_config, monkeypatch, tmp_path):
    monkeypatch.delenv("CCDASH_TMUX_BIN", raising=False)
    managed = isolated_config.data_dir / "tools" / "tmux" / "bin" / "tmux"
    managed.parent.mkdir(parents=True, exist_ok=True)
    managed.write_text("#!/bin/sh\nexit 0\n")
    managed.chmod(0o755)
    assert resolve_tmux_binary(isolated_config) == str(managed)

    monkeypatch.setenv("CCDASH_TMUX_BIN", "/custom/tmux")
    assert resolve_tmux_binary(isolated_config) == "/custom/tmux"

    monkeypatch.delenv("CCDASH_TMUX_BIN")
    managed.unlink()
    assert resolve_tmux_binary(isolated_config).endswith("tmux")


# ── shell 透明托管钩子 ────────────────────────────────────────────────────────

def test_hooks_install_conflict_force_uninstall_and_syntax(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    bashrc = home / ".bashrc"
    bashrc.write_text("export FOO=1\nalias ll='ls -l'\n", encoding="utf-8")
    zshrc = home / ".zshrc"
    zshrc.write_text("# zsh config\n", encoding="utf-8")

    res = install_hooks(home, ccdash_bin="/opt/ccdash", force=False)
    assert res.ok, res.message
    assert len(res.installed) == 2
    btext = bashrc.read_text()
    assert HOOK_BEGIN in btext and HOOK_END in btext and "/opt/ccdash" in btext
    assert "claude()" in btext and "codex()" in btext
    assert "export FOO=1" in btext

    # 幂等：重复安装不重复堆积
    res2 = install_hooks(home, ccdash_bin="/opt/ccdash", force=False)
    assert res2.ok
    assert bashrc.read_text().count(HOOK_BEGIN) == 1

    # 冲突检测：已有同名 alias 拒绝覆盖
    conflict_home = tmp_path / "conflict"
    conflict_home.mkdir()
    (conflict_home / ".bashrc").write_text("alias claude='claude --dangerously-skip-permissions'\n")
    c = install_hooks(conflict_home, ccdash_bin="/opt/ccdash", force=False)
    assert not c.ok and c.conflicts
    assert HOOK_BEGIN not in (conflict_home / ".bashrc").read_text()

    f = install_hooks(conflict_home, ccdash_bin="/opt/ccdash", force=True)
    assert f.ok and HOOK_BEGIN in (conflict_home / ".bashrc").read_text()

    # 冲突扫描也覆盖 .bash_aliases，且忽略托管块内部
    (conflict_home / ".bash_aliases").write_text("claude() { echo hi; }\n")
    assert find_conflicts(conflict_home, "bash")
    assert hook_status(conflict_home)["installed"] is True

    # 卸载整段移除，不破坏用户内容
    u = uninstall_hooks(home)
    assert u.ok and len(u.removed) == 2
    assert HOOK_BEGIN not in bashrc.read_text()
    assert "export FOO=1" in bashrc.read_text()

    # 生成的 shell 代码必须能通过 bash/zsh 语法检查
    block = build_hook_block("/opt/ccdash")
    for sh in ("bash", "zsh"):
        if shutil.which(sh):
            p = subprocess.run([sh, "-n"], input=block, text=True, capture_output=True)
            assert p.returncode == 0, f"{sh}: {p.stderr}"


def test_hook_runtime_passthrough_and_tmux_skip(tmp_path):
    """在真实交互 shell (pty) 中验证：普通原生命令透传、用户自有 tmux 跳过托管、版本查询透传。"""
    if not shutil.which("bash"):
        pytest.skip("bash missing")
    home = tmp_path / "home"
    home.mkdir()
    call_log = tmp_path / "calls.log"
    fake_ccdash = tmp_path / "ccdash"
    fake_ccdash.write_text(f"#!/usr/bin/env bash\necho \"CCDASH_CALLED $*\" >> {call_log}\n")
    fake_ccdash.chmod(0o755)
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    fake_claude = fakebin / "claude"
    fake_claude.write_text(f"#!/usr/bin/env bash\necho \"REAL_CLAUDE $*\" >> {call_log}\n")
    fake_claude.chmod(0o755)
    install_hooks(home, ccdash_bin=str(fake_ccdash), shell="bash", force=True)

    def run_interactive(extra_env: dict[str, str], cmdline: str) -> None:
        env = dict(os.environ)
        env.update(
            {
                "HOME": str(home),
                "PATH": f"{fakebin}:{env['PATH']}",
                "TERM": "xterm-256color",
            }
        )
        env.pop("TMUX", None)
        env.pop("CCDASH_MANAGED", None)
        env.update(extra_env)
        code = f"source {home}/.bashrc\n{cmdline}\nexit 0\n"
        master, slave = pty.openpty()
        proc = subprocess.Popen(
            ["bash", "--norc", "-i"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            close_fds=True,
        )
        os.close(slave)
        try:
            # 通过 pty 驱动交互 shell；stdin 是 tty 才满足钩子的交互式判定
            time.sleep(0.2)
            os.write(master, code.encode())
            proc.wait(timeout=8)
        finally:
            try:
                os.close(master)
            except OSError:
                pass
            if proc.poll() is None:
                proc.kill()

    # 1) 普通交互调用 -> 转交 ccdash start --transparent
    run_interactive({}, "claude --model sonnet")
    log = call_log.read_text()
    assert "CCDASH_CALLED start claude --transparent --cwd" in log
    assert "--model sonnet" in log
    call_log.write_text("")

    # 1b) --permission-mode 等长参数不应被 -p* 误判为非交互
    call_log.write_text("")
    run_interactive({}, "claude --permission-mode acceptEdits")
    log = call_log.read_text()
    assert "CCDASH_CALLED start claude --transparent" in log
    assert "--permission-mode acceptEdits" in log
    call_log.write_text("")

    # 2) --version 非交互查询 -> 真二进制透传
    run_interactive({}, "claude --version")
    log = call_log.read_text()
    assert "REAL_CLAUDE --version" in log and "CCDASH_CALLED" not in log
    call_log.write_text("")

    # 3) 已在用户自有 tmux ($TMUX 非 ccdash socket) -> 直跑原生，不托管
    run_interactive({"TMUX": "/tmp/tmux-1000/default,123,0"}, "claude")
    log = call_log.read_text()
    assert "REAL_CLAUDE" in log and "CCDASH_CALLED" not in log
    call_log.write_text("")

    # 4) 已在托管 pane (CCDASH_MANAGED=1) -> 防递归直跑原生
    run_interactive({"CCDASH_MANAGED": "1"}, "claude")
    log = call_log.read_text()
    assert "REAL_CLAUDE" in log and "CCDASH_CALLED" not in log
    call_log.write_text("")

    # 5) claude 非交互子命令 mcp -> 透传
    run_interactive({}, "claude mcp list")
    log = call_log.read_text()
    assert "REAL_CLAUDE mcp list" in log and "CCDASH_CALLED" not in log


# ── 外部只读会话识别与接管 ────────────────────────────────────────────────────

def _make_external_service(isolated_config, *, status: str = "idle"):
    now_ms = int(time.time() * 1000)
    sid = "external-sid-1234"
    make_claude_session_reg(
        isolated_config.claude_dir,
        pid=5010,
        proc_start="777001",
        session_id=sid,
        cwd="/work/ext",
        status=status,
        started_at_ms=now_ms,
    )
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-work-ext" / f"{sid}.jsonl",
        [
            {"type": "user", "uuid": "u1", "sessionId": sid, "cwd": "/work/ext", "timestamp": now_ms - 2000, "message": {"role": "user", "content": "hi"}},
            {"type": "assistant", "uuid": "a1", "sessionId": sid, "cwd": "/work/ext", "timestamp": now_ms - 1000, "message": {"id": "m1", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}},
        ],
    )
    proc = ProcInfo(pid=5010, ppid=1, state="S", proc_start="777001", tty="/dev/pts/77", cwd="/work/ext", cmdline="claude", argv=["claude"])
    svc = CCDashService(isolated_config, proc_scanner=lambda: [proc], tmux_controller=DummyTmux())
    return svc, sid, proc


def test_service_marks_external_sessions_takeover_capable_and_working_strong_confirm(isolated_config):
    svc, sid, _ = _make_external_service(isolated_config, status="busy")
    sessions = svc.refresh(full_history=True)
    s = next(x for x in sessions if x.session_id == sid)
    assert not s.can_jump
    assert s.can_takeover is True
    assert s.takeover_requires_strong_confirm is True
    assert "外部启动" in s.jump_reason and "普通 SSH / VS Code" in s.jump_reason

    doc = svc.doctor()
    detail = next(x for x in doc["online_details"] if x["stable_key"] == s.stable_key)
    assert detail["can_takeover"] is True
    assert "hooks" in doc and "version_ok" in doc["tmux"]


def test_takeover_requires_force_when_working():
    now_ms = int(time.time() * 1000)
    sess = Session(
        provider="claude",
        session_id="sid-w",
        project_key="/p",
        project_name="p",
        cwd="/p",
        can_takeover=True,
        takeover_requires_strong_confirm=True,
        status=RuntimeStatus.WORKING,
        is_online=True,
        runtime=SimpleNamespace(pid=4242, proc_start="111", cmdline="claude", tty="/dev/pts/9"),
    )
    svc = SimpleNamespace(
        config=SimpleNamespace(),
        refresh=lambda **kw: [sess],
        verify_live_process=lambda pid, ps: SimpleNamespace(pid=pid, proc_start=ps, cmdline="claude"),
    )
    called = []
    res = takeover_external(svc, "claude", "sid-w", force=False, kill_fn=lambda *a: called.append(a))
    assert not res.ok and res.requires_force
    assert called == []


def test_takeover_kill_order_force_sigkill_and_abort_on_failure():
    sess = Session(
        provider="claude",
        session_id="sid-t",
        project_key="/p",
        project_name="p",
        cwd="/p",
        can_takeover=True,
        status=RuntimeStatus.IDLE,
        is_online=True,
        runtime=SimpleNamespace(pid=4242, proc_start="111", cmdline="claude", tty="/dev/pts/9"),
    )

    class FakeSvc:
        config = SimpleNamespace()

        def __init__(self, stubborn: bool, never_die: bool = False):
            self.alive = True
            self.stubborn = stubborn
            self.never_die = never_die
            self.clock = 0.0
            self.events: list[str] = []

        def refresh(self, **kw):
            return [sess]

        def verify_live_process(self, pid, ps):
            if not self.alive:
                return None
            return SimpleNamespace(pid=pid, proc_start=ps, cmdline="claude")

        def kill(self, pid, sig):
            self.events.append(f"sig:{sig}")
            assert self.alive, "必须在进程存活时终止"
            if sig == signal.SIGKILL:
                if not self.never_die:
                    self.alive = False
            elif sig == signal.SIGTERM and not self.stubborn:
                self.alive = False

        def sleep(self, s):
            self.clock += 0.5

        def now(self):
            return self.clock

    # a) 正常 SIGTERM 即退出 -> 不 SIGKILL；launcher 必须在进程死亡后调用
    svc = FakeSvc(stubborn=False)
    launch_state = []
    res = takeover_external(
        svc,
        "claude",
        "sid-t",
        kill_fn=svc.kill,
        sleep_fn=svc.sleep,
        now_fn=svc.now,
        launcher=lambda cfg, prov, sid, cwd: (launch_state.append(svc.alive) or ("cc-resume", "%9")),
    )
    assert res.ok and res.killed_pid == 4242 and res.tmux_pane == "%9"
    assert svc.events == [f"sig:{signal.SIGTERM}"]
    assert launch_state == [False]

    # b) SIGTERM 不退出 -> SIGKILL -> 仍在等待期死亡后才 resume
    svc2 = FakeSvc(stubborn=True)
    res2 = takeover_external(
        svc2,
        "claude",
        "sid-t",
        kill_fn=svc2.kill,
        sleep_fn=svc2.sleep,
        now_fn=svc2.now,
        launcher=lambda cfg, prov, sid, cwd: ("cc-resume2", "%10"),
    )
    assert res2.ok
    assert svc2.events == [f"sig:{signal.SIGTERM}", f"sig:{signal.SIGKILL}"]

    # c) 怎么都杀不掉 -> 中止，绝不启动 resume
    svc3 = FakeSvc(stubborn=True, never_die=True)
    launched = []
    res3 = takeover_external(
        svc3,
        "claude",
        "sid-t",
        kill_fn=svc3.kill,
        sleep_fn=svc3.sleep,
        now_fn=svc3.now,
        launcher=lambda *a: launched.append(1),
    )
    assert not res3.ok and "仍未退出" in res3.reason and launched == []


def test_web_takeover_endpoint(monkeypatch):
    import ccdash.web.api as api_mod

    captured = {}

    def fake_takeover(svc, provider, session_id, *, force=False):
        captured.update(provider=provider, session_id=session_id, force=force)
        return TakeoverResult(ok=True, provider=provider, session_id=session_id, killed_pid=99, tmux_session="cc-x", tmux_pane="%1")

    monkeypatch.setattr(api_mod, "takeover_external", fake_takeover)
    app = create_app(service=object())
    client = TestClient(app)
    r = client.post("/api/sessions/claude/ext-sid/takeover", json={"force": True})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True and data["tmux_pane"] == "%1"
    assert captured == {"provider": "claude", "session_id": "ext-sid", "force": True}


def test_tui_takeover_button_confirm_flow_and_strong_confirm(isolated_config, monkeypatch):
    svc, sid, proc = _make_external_service(isolated_config, status="idle")
    tui = CCDashTUI(svc)
    tui.refresh_data()

    calls = []

    def fake_takeover(service, provider, session_id, *, force=False):
        calls.append((provider, session_id, force))
        return TakeoverResult(ok=True, provider=provider, session_id=session_id, killed_pid=5010, tmux_session="cc-res", tmux_pane="%7")

    monkeypatch.setattr("ccdash.tui.app.takeover_external", fake_takeover)

    # 详情页应出现 [接管 T] 按钮
    tui.state.page = "session_detail"
    tui.state.active_session_key = f"claude:{sid}"
    tui.state.selected_session_key = f"claude:{sid}"
    tui.render_once(width=120, height=40)
    tk_btn = next(r for r in tui.hitmap.regions if r.kind == "takeover_btn")
    assert tk_btn.session_id == sid
    tui.handle_event(InputEvent(kind="mouse_down", x=tk_btn.x1, y=tk_btn.y, source_client="/dev/pts/1"))
    assert tui.state.page == "takeover_confirm"
    assert tui.state.takeover_confirm_stage == 1

    tui.render_once(width=120, height=40)
    confirm_btn = next(r for r in tui.hitmap.regions if r.kind == "takeover_confirm_btn")
    tui.handle_event(InputEvent(kind="mouse_down", x=confirm_btn.x1, y=confirm_btn.y, source_client="/dev/pts/1"))
    assert calls == [("claude", sid, False)]
    assert tui.state.page == "session_detail"
    assert "接管成功" in tui.state.status_banner

    # working 状态：第一次确认只进入 2/2 强确认，不调用；第二次才 force=True
    proc.status = "busy"  # 仅用于构造新服务状态
    svc2, sid2, _ = _make_external_service(isolated_config, status="busy")
    # 清掉旧会话文件避免重复
    tui2 = CCDashTUI(svc2)
    tui2.refresh_data()
    calls.clear()
    tui2.state.selected_session_key = f"claude:{sid2}"
    tui2.state.page = "home"
    tui2.handle_event(InputEvent(kind="key", key="T", source_client="/dev/pts/1"))
    assert tui2.state.page == "takeover_confirm"
    tui2.handle_event(InputEvent(kind="key", key="ENTER", source_client="/dev/pts/1"))
    assert tui2.state.takeover_confirm_stage == 2 and calls == []
    frame = tui2.render_once(width=120, height=40)
    assert "强确认警告" in frame
    tui2.handle_event(InputEvent(kind="key", key="ENTER", source_client="/dev/pts/1"))
    assert calls == [("claude", sid2, True)]


# ── 透明托管 e2e（真实 tmux + PTY） ──────────────────────────────────────────

pytestmark_e2e = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("tmux") is None,
    reason="需要 Linux + tmux",
)


@pytestmark_e2e
def test_transparent_start_e2e_forwards_env_direct_pane_and_cleans_up(tmp_path, monkeypatch):
    sock = f"ccdash-native-e2e-{os.getpid()}-{int(time.time() * 1000) % 10000}"
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    for d in (home, data, data / "managed", claude_dir / "sessions", claude_dir / "projects", codex_dir / "sessions", codex_dir / "thread-writer-locks"):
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
        web_port=18997,
        refresh_interval_ms=500,
        message_poll_ms=200,
    )
    out_file = tmp_path / "env.json"
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"""#!{sys.executable}
import json, os, time
payload = {{
    "pid": os.getpid(),
    "argv": os.sys.argv,
    "cwd": os.getcwd(),
    "my_env": os.environ.get("MY_TRANSPARENT_ENV"),
    "ccdash_managed": os.environ.get("CCDASH_MANAGED"),
    "ccdash_launch_tty": os.environ.get("CCDASH_LAUNCH_TTY"),
    "has_tmux": "TMUX" in os.environ,
}}
open({str(out_file)!r}, "w").write(json.dumps(payload))
time.sleep(0.6)
print("FAKE_CLAUDE_DONE", flush=True)
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    env = dict(os.environ)
    env.update(
        {
            "CCDASH_USER_HOME": str(home),
            "CCDASH_DATA_DIR": str(data),
            "CCDASH_CLAUDE_DIR": str(claude_dir),
            "CCDASH_CODEX_DIR": str(codex_dir),
            "CCDASH_TMUX_SOCKET": sock,
            "MY_TRANSPARENT_ENV": "forwarded-value",
            "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            "PYTHONPATH": f"{Path(__file__).resolve().parents[1] / 'src'}:{env.get('PYTHONPATH', '')}",
        }
    )
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)

    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "ccdash.cli",
                "start",
                "claude",
                "--transparent",
                "--cwd",
                str(tmp_path),
                "--",
                "--model",
                "sonnet",
            ],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            close_fds=True,
            preexec_fn=os.setsid,
        )
        os.close(slave)
        slave = -1
        rc = proc.wait(timeout=15)
        assert rc == 0, f"transparent start 退出码 {rc}"
    finally:
        if slave >= 0:
            os.close(slave)
        os.close(master)

    # 1) 环境变量完整透传 + 防递归标记 + 无 TMUX 污染传入（pane 内 tmux 会自己设 TMUX）
    payload = json.loads(out_file.read_text())
    assert payload["my_env"] == "forwarded-value"
    assert payload["ccdash_managed"] == "1"
    assert payload["ccdash_launch_tty"].startswith("/dev/pts/")
    assert payload["cwd"] == str(tmp_path)
    assert "--model" in payload["argv"] and "sonnet" in payload["argv"]

    # 2) 退出后 session 自动清理，且 pane 直接运行 AI 进程（不是留在交互 shell）
    time.sleep(0.3)
    lst = subprocess.run(["tmux", "-L", sock, "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True)
    assert lst.stdout.strip() == ""

    # 3) tmux server 能力选项与 F12 绑定生效
    # server 因无会话已退出；重新起一个临时会话检查 configure 逻辑
    ctrl = TmuxController(cfg)
    ctrl.ensure_desk_session(custom_command="sleep 30")
    ctrl.configure_server_bindings()
    opts_s = ctrl.run(["show-options", "-s"]).stdout
    assert "default-terminal tmux-256color" in opts_s
    assert "extended-keys on" in opts_s
    assert "set-clipboard on" in opts_s
    assert "xterm*:RGB:extended-keys:clipboard" in opts_s
    keys = ctrl.run(["list-keys", "-T", "root"]).stdout
    assert "F12" in keys
    # 重复 configure 不重复追加 terminal-features
    ctrl.configure_server_bindings()
    assert ctrl.run(["show-options", "-s"]).stdout.count("xterm*:RGB:extended-keys:clipboard") == 1
    ctrl.run(["kill-server"])


def _spawn_attach_client(sock: str, session: str) -> tuple[subprocess.Popen, int]:
    import fcntl
    import termios

    master_fd, slave_fd = pty.openpty()
    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct_pack_36x120())
    env = dict(os.environ)
    env["TERM"] = "xterm-256color"
    env.pop("TMUX", None)

    def _set_ctty():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        ["tmux", "-L", sock, "attach-session", "-t", f"={session}"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        preexec_fn=_set_ctty,
        env=env,
    )
    os.close(slave_fd)
    return proc, master_fd


def struct_pack_36x120() -> bytes:
    import struct

    return struct.pack("HHHH", 36, 120, 0, 0)


def _wait_clients(ctrl: TmuxController, n: int, timeout: float = 5.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        cs = ctrl.list_clients()
        if len(cs) >= n:
            return cs
        time.sleep(0.1)
    return ctrl.list_clients()


@pytestmark_e2e
def test_pane_exit_switches_other_clients_to_desk_and_launch_client_detaches(tmp_path, monkeypatch):
    sock = f"ccdash-exit-e2e-{os.getpid()}-{int(time.time() * 1000) % 10000}"
    home = tmp_path / "home"
    data = tmp_path / "data"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    data.mkdir(parents=True)
    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=home / ".claude",
        codex_dir=home / ".codex",
        tmux_socket=sock,
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=18996,
        refresh_interval_ms=500,
        message_poll_ms=200,
    )
    ctrl = TmuxController(cfg)
    procs: list[tuple[subprocess.Popen, int]] = []
    try:
        ctrl.ensure_desk_session(custom_command="sleep 60")
        ctrl.run(["new-session", "-d", "-s", "agent-1", "sleep", "60"], check=True)
        pane = next(p for p in ctrl.list_panes() if p.session_name == "agent-1")

        p_a, fd_a = _spawn_attach_client(sock, "agent-1")
        procs.append((p_a, fd_a))
        c1 = _wait_clients(ctrl, 1)
        tty_a = next(iter(c1.keys()))

        p_b, fd_b = _spawn_attach_client(sock, "ccdash-desk")
        procs.append((p_b, fd_b))
        c2 = _wait_clients(ctrl, 2)
        tty_b = next(k for k in c2 if k != tty_a)
        # B 从 DASH 切换进 agent-1（模拟 [进入]）
        ctrl.run(["switch-client", "-c", tty_b, "-t", pane.pane_id], check=True)
        time.sleep(0.2)
        c3 = ctrl.list_clients()
        assert c3[tty_a].client_session == "agent-1"
        assert c3[tty_b].client_session == "agent-1"

        # 在 pane 退出上下文中执行清理：B 切回 DASH，A（发起终端）保留在 agent-1 以便自然 detach
        monkeypatch.setenv("TMUX_PANE", pane.pane_id)
        monkeypatch.setenv("CCDASH_LAUNCH_TTY", tty_a)
        ctrl.cleanup_after_pane_exit()
        time.sleep(0.2)
        c4 = ctrl.list_clients()
        assert c4[tty_b].client_session == "ccdash-desk"
        assert c4[tty_a].client_session == "agent-1"

        # 目标 pane 结束：发起终端 A 的 tmux attach 进程结束并回到原 shell
        ctrl.run(["kill-session", "-t", "=agent-1"], check=True)
        p_a.wait(timeout=5)
        assert p_a.poll() is not None
        # B 仍存活在 DASH
        assert p_b.poll() is None
    finally:
        for p, fd in procs:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                os.close(fd)
            except Exception:
                pass
        ctrl.run(["kill-server"])


@pytestmark_e2e
def test_f12_lazy_creates_desk_when_missing(tmp_path):
    sock = f"ccdash-f12-e2e-{os.getpid()}-{int(time.time() * 1000) % 10000}"
    home = tmp_path / "home"
    data = tmp_path / "data"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    data.mkdir(parents=True)
    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=home / ".claude",
        codex_dir=home / ".codex",
        tmux_socket=sock,
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=18995,
        refresh_interval_ms=500,
        message_poll_ms=200,
    )
    ctrl = TmuxController(cfg)
    procs: list[tuple[subprocess.Popen, int]] = []
    try:
        ctrl.run(["new-session", "-d", "-s", "agent-2", "sleep", "60"], check=True)
        p_a, fd_a = _spawn_attach_client(sock, "agent-2")
        procs.append((p_a, fd_a))
        c = _wait_clients(ctrl, 1)
        tty = next(iter(c.keys()))
        exists, err = ctrl.has_session("ccdash-desk")
        assert not exists and err is None

        ok, msg = ctrl.return_client_to_desk(tty)
        assert ok, msg
        c_after = ctrl.list_clients()
        assert c_after[tty].client_session == "ccdash-desk"
        exists2, _ = ctrl.has_session("ccdash-desk")
        assert exists2
    finally:
        for p, fd in procs:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                os.close(fd)
            except Exception:
                pass
        ctrl.run(["kill-server"])
