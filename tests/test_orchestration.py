"""任务编排与总控调度测试：DAG 校验、依赖推进/优先级/并发、提示词注入、标记完成/失败重试、审批门、规划器与 Web/CLI 入口。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ccdash.config import CCDashConfig
from ccdash.core.orchestrator import (
    Orchestrator,
    build_planning_prompt,
    clean_result_summary,
    extract_marker,
    load_spec_file,
    normalize_spec,
)
from ccdash.core.service import CCDashService
from ccdash.db import CCDashDB
from ccdash.web.api import create_app

from conftest import DummyTmux


# ── 校验与标记解析 ────────────────────────────────────────────────────────────

def test_normalize_spec_and_validation_errors():
    norm = normalize_spec(
        {
            "name": "demo",
            "goal": "g",
            "cwd": "/repo",
            "max_concurrency": 3,
            "tasks": [
                {"key": "a", "title": "A", "prompt": "do a"},
                {"key": "b", "depends_on": ["a"], "prompt": "do b", "approval": True, "priority": 5, "max_retries": 2, "timeout_s": 60},
            ],
        }
    )
    assert norm["max_concurrency"] == 3
    assert [t["task_key"] for t in norm["tasks"]] == ["a", "b"]
    assert norm["tasks"][1]["depends_on"] == ["a"]
    assert norm["tasks"][1]["approval_required"] is True
    assert norm["tasks"][1]["priority"] == 5 and norm["tasks"][1]["max_retries"] == 2
    assert norm["tasks"][0]["timeout_s"] == 1800

    bad_cases = [
        {"tasks": []},
        {"tasks": [{"key": "a"}, {"key": "a"}]},
        {"tasks": [{"key": "a", "depends_on": ["missing"]}]},
        {"tasks": [{"key": "a", "depends_on": ["a"]}]},
        {"tasks": [{"key": "a", "depends_on": ["b"]}, {"key": "b", "depends_on": ["a"]}]},
        {"tasks": [{"key": "bad key"}]},
        {"tasks": [{"key": "a", "provider": "unknown"}]},
        {"tasks": [{"key": "a"}], "max_concurrency": 0},
    ]
    for spec in bad_cases:
        with pytest.raises(ValueError):
            normalize_spec(spec)

    # 字符串 depends_on 兼容
    n2 = normalize_spec({"tasks": [{"key": "a"}, {"key": "b", "depends_on": "a"}]})
    assert n2["tasks"][1]["depends_on"] == ["a"]


def test_extract_marker_and_clean_summary():
    assert extract_marker("hello\nCCDASH_TASK_DONE\n") == ("done", "")
    assert extract_marker("prefix\nCCDASH_TASK_FAIL: build broken\n") == ("fail", "build broken")
    assert extract_marker("CCDASH_TASK_FAIL：中文冒号") == ("fail", "中文冒号")
    # 最后出现的标记生效
    assert extract_marker("CCDASH_TASK_DONE\nlater CCDASH_TASK_FAIL: nope")[0] == "fail"
    assert extract_marker("no marker") is None
    assert clean_result_summary("已完成\nCCDASH_TASK_DONE") == "已完成"


def test_load_spec_file_json_and_missing(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text(json.dumps({"tasks": [{"key": "a", "prompt": "x"}]}))
    assert load_spec_file(p)["tasks"][0]["key"] == "a"
    with pytest.raises(ValueError):
        load_spec_file(tmp_path / "missing.json")
    bad = tmp_path / "bad.yaml"
    bad.write_text("tasks: [")
    # 无 PyYAML 时给出明确错误；有 PyYAML 时解析失败同样报错
    with pytest.raises(ValueError):
        load_spec_file(bad)


# ── 调度器核心 ────────────────────────────────────────────────────────────────

class FakeTmux:
    def __init__(self):
        self.socket = "ccdash-test"
        self.killed: list[str] = []
        self.injected: list[tuple[str, str]] = []

    def run(self, args, **kw):
        if args and args[0] == "kill-session":
            self.killed.append(args[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def inject_text(self, pane_id, text, *, buffer_name="ccdash-task"):
        self.injected.append((pane_id, text))


class FakeService:
    def __init__(self, tmp_path: Path):
        self.config = SimpleNamespace(
            data_dir=tmp_path / "data",
            managed_dir=tmp_path / "data" / "managed",
            tmux_socket="ccdash-test",
            desk_session_name="ccdash-desk",
        )
        self.db = CCDashDB(tmp_path / "data" / "ccdash.sqlite")
        self.tmux = FakeTmux()
        self.sessions: list = []
        self.messages: dict[tuple[str, str], list] = {}

    def refresh(self, **kw):
        return list(self.sessions)

    def get_messages(self, provider, sid, limit=200, **kw):
        return list(self.messages.get((provider, sid), [])[-limit:]), {"has_more": False}


def _session(provider: str, sid: str, tmux_session: str) -> SimpleNamespace:
    return SimpleNamespace(
        provider=provider,
        session_id=sid,
        is_online=True,
        is_unlinked=False,
        terminal=SimpleNamespace(tmux_session=tmux_session, tmux_pane="%1"),
    )


def _msg(text: str, ts_ms: int, ordinal: int = 1, role: str = "assistant", complete: bool = True) -> SimpleNamespace:
    return SimpleNamespace(role=role, is_complete=complete, timestamp_ms=ts_ms, ordinal=ordinal, text=text)


def test_orchestrator_dag_priority_injection_approval_retry_and_failure(isolated_config, tmp_path):
    svc = FakeService(tmp_path)
    launched: list[tuple[str, str]] = []
    sent: list[tuple[str, str]] = []

    def launcher(graph, task):
        sess = f"sess-{task['task_key']}-{len(launched)}"
        launched.append((task["task_key"], sess))
        return sess, f"%{len(launched)}"

    def sender(task, prompt):
        sent.append((task["task_key"], prompt))

    orch = Orchestrator(svc, launcher=launcher, prompt_sender=sender)
    graph = orch.create_graph(
        {
            "name": "demo",
            "goal": "测试编排",
            "max_concurrency": 1,
            "default_timeout_s": 60,
            "tasks": [
                {"key": "a", "title": "A", "prompt": "do a"},
                {"key": "b", "title": "B", "prompt": "do b", "priority": 10},
                {"key": "c", "title": "C", "prompt": "do c", "depends_on": ["a", "b"], "approval": True, "max_retries": 1},
                {"key": "d", "title": "D", "prompt": "do d", "depends_on": ["c"]},
            ],
        },
        activate=True,
        now_ts=1000,
    )
    gid = graph["id"]
    assert graph["status"] == "active"

    # tick1: a/b -> ready；并发 1 + 优先级 10 -> 只派发 b
    s1 = orch.tick(now_ts=1000)
    assert s1["dispatched"] == 1
    tasks = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}
    assert tasks["b"]["status"] == "running" and tasks["a"]["status"] == "ready"
    assert launched == [("b", "sess-b-0")]
    assert tasks["b"]["prompt_injected"] is False

    # tick2 (600ms 后): 注入提示词（包含完成/失败标记指令），且不重复派发 a
    orch.tick(now_ts=1000.7)
    assert len(sent) == 1 and sent[0][0] == "b"
    assert "CCDASH_TASK_DONE" in sent[0][1] and "CCDASH_TASK_FAIL" in sent[0][1]
    assert {t["task_key"]: t["status"] for t in orch.get_graph(gid)["tasks"]}["b"] == "running"

    # 绑定会话（首次 refresh 仅能看到无会话；下一 tick 绑定）
    svc.sessions = [_session("claude", "sid-b", "sess-b-0")]
    orch.tick(now_ts=1001.0)
    tb = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}["b"]
    assert tb["assigned_session_id"] == "sid-b"

    # b 输出 DONE -> 成功，并同 tick 派发 a
    svc.messages[("claude", "sid-b")] = [_msg("完成 b\nCCDASH_TASK_DONE", 1001_500)]
    orch.tick(now_ts=1001.6)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}
    assert tasks["b"]["status"] == "succeeded" and "完成 b" in tasks["b"]["result_summary"]
    assert tasks["a"]["status"] == "running" and launched[-1] == ("a", "sess-a-1")

    # a 注入并完成 -> c 需要审批进入 awaiting_approval
    orch.tick(now_ts=1002.5)  # 注入 a
    svc.sessions.append(_session("claude", "sid-a", "sess-a-1"))
    svc.messages[("claude", "sid-a")] = [_msg("完成 a\nCCDASH_TASK_DONE", 1002_900)]
    orch.tick(now_ts=1003.0)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}
    assert tasks["a"]["status"] == "succeeded"
    assert tasks["c"]["status"] == "awaiting_approval"

    # 未审批不派发
    orch.tick(now_ts=1004.0)
    assert all(k == "a" or k == "b" for k, _ in launched)
    # 审批通过 -> tick 派发 c
    orch.approve_task(gid, "c", now_ts=1004)
    orch.tick(now_ts=1004.1)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}
    assert tasks["c"]["status"] == "running"
    c_first_session = tasks["c"]["tmux_session"]

    # 注入 c：必须自动携带上游 a/b 的结果摘要（任务关联性）
    orch.tick(now_ts=1005.0)
    assert sent[-1][0] == "c"
    c_prompt = sent[-1][1]
    assert "上游依赖任务结果" in c_prompt
    assert "完成 a" in c_prompt and "完成 b" in c_prompt
    assert "[a]" in c_prompt or "任务 a" in c_prompt

    # 失败标记 -> 自动重试（max_retries=1），旧会话被清理
    svc.sessions.append(_session("claude", "sid-c1", c_first_session))
    svc.messages[("claude", "sid-c1")] = [_msg("失败\nCCDASH_TASK_FAIL: boom", 1005_500)]
    orch.tick(now_ts=1005.6)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}
    # 重试后同 tick 立即再次派发 c 新会话
    assert tasks["c"]["retry_count"] == 1 and tasks["c"]["status"] == "running"
    assert tasks["c"]["tmux_session"] != c_first_session
    assert any(c_first_session in k for k in svc.tmux.killed)

    # 第二次失败：重试耗尽 -> failed；d 因上游失败被阻断取消；图终态 failed
    c_second_session = tasks["c"]["tmux_session"]
    orch.tick(now_ts=1006.5)  # 注入第二次
    svc.sessions.append(_session("claude", "sid-c2", c_second_session))
    svc.messages[("claude", "sid-c2")] = [_msg("又失败\nCCDASH_TASK_FAIL: still broken", 1006_900)]
    orch.tick(now_ts=1007.3)
    final = orch.get_graph(gid)
    tasks = {t["task_key"]: t for t in final["tasks"]}
    assert tasks["c"]["status"] == "failed" and "still broken" in tasks["c"]["last_error"]
    assert tasks["d"]["status"] == "cancelled" and "c" in tasks["d"]["last_error"]
    assert final["status"] == "failed"
    kinds = [e["kind"] for e in final["events"]]
    for expected in ("graph_created", "task_dispatched", "prompt_injected", "task_succeeded", "task_awaiting_approval", "task_approved", "task_retry", "task_failed", "task_blocked", "graph_failed"):
        assert expected in kinds, f"missing event {expected}: {kinds}"


def test_orchestrator_timeout_session_exit_and_manual_controls(tmp_path):
    svc = FakeService(tmp_path)
    orch = Orchestrator(svc, launcher=lambda g, t: (f"sess-{t['task_key']}", "%1"), prompt_sender=lambda t, p: None)

    g = orch.create_graph(
        {
            "name": "timeouts",
            "tasks": [
                {"key": "slow", "prompt": "x", "timeout_s": 5, "max_retries": 0},
                {"key": "exit", "prompt": "y", "max_retries": 0},
                {"key": "manual", "prompt": "z", "depends_on": ["slow"], "max_retries": 0},
            ],
            "max_concurrency": 3,
        },
        activate=True,
        now_ts=100,
    )
    gid = g["id"]
    orch.tick(now_ts=100)
    assert {t["task_key"]: t["status"] for t in orch.get_graph(gid)["tasks"]}["slow"] == "running"

    # 会话已退出且无标记 -> 失败
    svc.sessions.append(SimpleNamespace(provider="claude", session_id="sid-exit", is_online=False, is_unlinked=False, terminal=SimpleNamespace(tmux_session="sess-exit", tmux_pane="%1")))
    svc.messages[("claude", "sid-exit")] = [_msg("部分输出但没有标记", 100_500)]
    # 先让 exit 绑定会话：先加一个在线会话再变 closed
    svc.sessions[-1].is_online = True
    orch.tick(now_ts=101)
    svc.sessions[-1].is_online = False
    orch.tick(now_ts=102)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}
    assert tasks["exit"]["status"] == "failed" and "已退出" in tasks["exit"]["last_error"]

    # slow 超时 -> failed；manual 阻断 cancelled
    orch.tick(now_ts=106)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid)["tasks"]}
    assert tasks["slow"]["status"] == "failed" and "超时" in tasks["slow"]["last_error"]
    assert tasks["manual"]["status"] == "cancelled"

    # 人工控制：重试/完成/暂停恢复/取消（用新图）
    g2 = orch.create_graph(
        {
            "name": "manual",
            "tasks": [
                {"key": "t1", "prompt": "p", "approval": True},
                {"key": "t2", "prompt": "p", "depends_on": ["t1"]},
            ],
            "max_concurrency": 1,
        },
        activate=True,
        now_ts=200,
    )
    gid2 = g2["id"]
    orch.tick(now_ts=200)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid2)["tasks"]}
    assert tasks["t1"]["status"] == "awaiting_approval"
    orch.reject_task(gid2, "t1", reason="不要做", now_ts=201)
    orch.tick(now_ts=202)
    tasks = {t["task_key"]: t for t in orch.get_graph(gid2)["tasks"]}
    assert tasks["t1"]["status"] == "cancelled" and tasks["t2"]["status"] == "cancelled"
    assert orch.get_graph(gid2)["status"] == "failed"
    orch.retry_task(gid2, "t1", now_ts=203)
    assert {t["task_key"]: t for t in orch.get_graph(gid2)["tasks"]}["t1"]["status"] == "ready"
    orch.complete_task(gid2, "t1", result="人工完成", now_ts=204)
    assert {t["task_key"]: t for t in orch.get_graph(gid2)["tasks"]}["t1"]["status"] == "succeeded"
    orch.pause_graph(gid2, now_ts=205)
    assert orch.get_graph(gid2)["status"] == "paused"
    orch.resume_graph(gid2, now_ts=206)
    assert orch.get_graph(gid2)["status"] == "active"
    orch.cancel_graph(gid2, now_ts=207)
    assert orch.get_graph(gid2)["status"] == "cancelled"
    # 非法状态转换报错
    with pytest.raises(ValueError):
        orch.activate_graph(gid2)


# ── 自然语言规划器 ────────────────────────────────────────────────────────────

def test_plan_goal_with_injected_runner_creates_draft(tmp_path):
    svc = FakeService(tmp_path)
    orch = Orchestrator(svc)

    async def _unused():
        pass

    raw = """```json
    {
      "name": "退款接口",
      "max_concurrency": 2,
      "tasks": [
        {"key": "api", "title": "实现接口", "prompt": "新增 refund API", "depends_on": []},
        {"key": "test", "title": "补测试", "prompt": "补单测", "depends_on": ["api"], "approval": true}
      ]
    }
    ```"""

    def runner(provider, prompt, cwd, timeout_s):
        assert provider == "claude"
        assert "退款接口" in prompt
        assert "CCDASH_TASK_DONE" in prompt
        return raw

    g = orch.plan_goal("给支付加退款接口", provider="claude", cwd=str(tmp_path), name="退款", runner=runner, now_ts=500)
    assert g["status"] == "draft"
    assert g["name"] == "退款" and g["goal"] == "给支付加退款接口"
    assert g["provider"] == "claude" and g["cwd"] == str(tmp_path)
    assert [t["task_key"] for t in g["tasks"]] == ["api", "test"]
    assert g["tasks"][1]["approval_required"] is True
    assert any(e["kind"] == "graph_planned" for e in g["events"])

    with pytest.raises(ValueError):
        orch.plan_goal("x", runner=lambda *a: "not json")
    with pytest.raises(ValueError):
        orch.plan_goal("  ", runner=runner)


def test_planning_prompt_mentions_schema_and_goal():
    p = build_planning_prompt("目标X", "/repo", "codex")
    assert "目标X" in p and "/repo" in p and "codex" in p
    assert "depends_on" in p and "max_concurrency" in p


# ── Web API 与 CLI ────────────────────────────────────────────────────────────

def test_web_orchestration_api_roundtrip(isolated_config):
    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    svc.orchestrator.launcher = lambda g, t: (f"sess-{t['task_key']}", "%1")
    svc.orchestrator.prompt_sender = lambda t, p: None
    app = create_app(isolated_config, service=svc)
    client = TestClient(app)

    # 声明式创建草稿
    r = client.post(
        "/api/orchestration/graphs",
        json={
            "activate": False,
            "spec": {
                "name": "web-dag",
                "tasks": [
                    {"key": "a", "title": "A", "prompt": "do a"},
                    {"key": "b", "title": "B", "prompt": "do b", "depends_on": ["a"], "approval": True},
                ],
            },
        },
    )
    assert r.status_code == 200
    g = r.json()["graph"]
    gid = g["id"]
    assert g["status"] == "draft"

    # 非法 spec 返回 400
    r_bad = client.post("/api/orchestration/graphs", json={"spec": {"tasks": []}})
    assert r_bad.status_code == 400

    assert client.get("/api/orchestration/graphs").json()["graphs"][0]["id"] == gid
    assert client.get(f"/api/orchestration/graphs/{gid}").json()["tasks"][0]["status"] == "pending"
    assert client.get("/api/orchestration/graphs/nope").status_code == 404

    # 激活 -> tick -> a running（600ms 内不注入）；模拟 a done -> b awaiting_approval
    assert client.post(f"/api/orchestration/graphs/{gid}/activate").status_code == 200
    r_tick = client.post("/api/orchestration/tick").json()
    assert r_tick["summary"]["dispatched"] == 1
    detail = client.get(f"/api/orchestration/graphs/{gid}").json()
    assert {t["task_key"]: t["status"] for t in detail["tasks"]}["a"] == "running"

    # 审批接口在非 awaiting 状态返回 400
    assert client.post(f"/api/orchestration/graphs/{gid}/tasks/b/approve").status_code == 400

    # 人工完成 a -> tick 推进 b 到 awaiting_approval -> 批准 b
    assert client.post(f"/api/orchestration/graphs/{gid}/tasks/a/complete", json={"result": "ok"}).status_code == 200
    client.post("/api/orchestration/tick")
    detail = client.get(f"/api/orchestration/graphs/{gid}").json()
    assert {t["task_key"]: t["status"] for t in detail["tasks"]}["b"] == "awaiting_approval"
    assert client.post(f"/api/orchestration/graphs/{gid}/tasks/b/approve").status_code == 200
    client.post("/api/orchestration/tick")
    detail = client.get(f"/api/orchestration/graphs/{gid}").json()
    assert {t["task_key"]: t["status"] for t in detail["tasks"]}["b"] == "running"

    # 暂停/恢复/取消
    assert client.post(f"/api/orchestration/graphs/{gid}/pause").status_code == 200
    assert client.post(f"/api/orchestration/graphs/{gid}/resume").status_code == 200
    assert client.post(f"/api/orchestration/graphs/{gid}/cancel").status_code == 200
    assert client.get(f"/api/orchestration/graphs/{gid}").json()["status"] == "cancelled"


def test_cli_orch_create_draft_list_show(tmp_path, monkeypatch, capsys):
    from ccdash import cli

    home = tmp_path / "home"
    data = tmp_path / "data"
    for d in (home / ".claude", home / ".codex", data):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CCDASH_USER_HOME", str(home))
    monkeypatch.setenv("CCDASH_DATA_DIR", str(data))
    monkeypatch.setenv("CCDASH_CLAUDE_DIR", str(home / ".claude"))
    monkeypatch.setenv("CCDASH_CODEX_DIR", str(home / ".codex"))
    monkeypatch.setenv("CCDASH_TMUX_SOCKET", f"ccdash-cli-test-{os.getpid()}")

    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"name": "cli-dag", "tasks": [{"key": "a", "prompt": "do a"}]}))
    assert cli.main(["orch", "create", str(spec_file), "--draft"]) == 0
    out = capsys.readouterr().out
    assert "cli-dag" in out and "draft" in out
    assert cli.main(["orch", "list"]) == 0
    out = capsys.readouterr().out
    assert "cli-dag" in out
    gid = out.split()[0]
    assert cli.main(["orch", "show", gid, "--json"]) == 0
    data_out = json.loads(capsys.readouterr().out)
    assert data_out["name"] == "cli-dag"


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("tmux") is None, reason="需要 Linux + tmux")
def test_orchestrator_real_tmux_launch_inject_and_marker_detection(tmp_path, monkeypatch):
    """真实 tmux + 真实 CCDashService：启动托管会话 → tmux 注入提示词 → 假 claude 写登记/JSONL → 调度器检测 DONE。"""
    sock = f"ccdash-orch-e2e-{os.getpid()}-{int(time.time() * 1000) % 10000}"
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    workdir = tmp_path / "work"
    for d in (home, data, data / "managed", claude_dir / "sessions", claude_dir / "projects" / "-work", codex_dir / "sessions", codex_dir / "thread-writer-locks", workdir):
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
        web_port=18994,
        refresh_interval_ms=500,
        message_poll_ms=200,
    )
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    os.symlink(sys.executable, bin_dir / "node")
    sid = "orch-e2e-sid-0001"
    reg_dir = str(claude_dir / "sessions")
    jsonl_path = str(claude_dir / "projects" / "-work" / f"{sid}.jsonl")
    prompt_file = tmp_path / "seen_prompt.txt"
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"""#!{shutil.which('env') or '/usr/bin/env'} node
import json, os, sys, time
pid = os.getpid()
stat = open(f"/proc/{{pid}}/stat").read().split(")")[-1].split()[19]
now = int(time.time() * 1000)
open({reg_dir!r} + f"/{{pid}}.json", "w").write(json.dumps({{
    "pid": pid, "procStart": stat, "sessionId": {sid!r}, "cwd": {str(workdir)!r},
    "status": "idle", "startedAt": now, "updatedAt": now, "statusUpdatedAt": now
}}))
lines = []
for ln in sys.stdin:
    lines.append(ln)
    if "CCDASH_TASK_FAIL" in ln:
        open({str(prompt_file)!r}, "w").write("".join(lines))
        rec = {{
            "type": "assistant", "uuid": "oe1", "sessionId": {sid!r}, "cwd": {str(workdir)!r},
            "timestamp": int(time.time() * 1000),
            "message": {{"id": "orch-msg-1", "role": "assistant", "stop_reason": "end_turn",
                         "content": [{{"type": "text", "text": "任务已完成\\nCCDASH_TASK_DONE"}}]}},
        }}
        with open({jsonl_path!r}, "w") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\\n")
        break
time.sleep(20)
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")

    svc = CCDashService(cfg)
    orch = svc.orchestrator
    try:
        g = orch.create_graph(
            {
                "name": "e2e",
                "cwd": str(workdir),
                "tasks": [
                    {"key": "build", "title": "实现", "prompt": "实现一个功能", "provider": "claude", "timeout_s": 60, "max_retries": 0}
                ],
            },
            activate=True,
            now_ts=1000,
        )
        gid = g["id"]
        orch.tick(now_ts=1000)
        task = orch.get_graph(gid)["tasks"][0]
        assert task["status"] == "running" and task["tmux_session"]
        assert task["prompt_injected"] is False

        # 第二次 tick 注入提示词（tmux paste-buffer + Enter）
        orch.tick(now_ts=1001)
        task = orch.get_graph(gid)["tasks"][0]
        assert task["prompt_injected"] is True, f"prompt_injected=False, last_error={task.get('last_error')!r}"

        # 给假 claude 一点真实时间读取 stdin 并落盘
        deadline = time.time() + 4.0
        while time.time() < deadline and not os.path.exists(prompt_file):
            time.sleep(0.1)
        assert os.path.exists(prompt_file), "提示词未被注入到托管 pane"
        seen = Path(prompt_file).read_text()
        assert "实现一个功能" in seen and "CCDASH_TASK_DONE" in seen and "CCDASH_TASK_FAIL" in seen
        deadline = time.time() + 3.0
        while time.time() < deadline and not os.path.exists(jsonl_path):
            time.sleep(0.1)
        assert os.path.exists(jsonl_path)

        # 刷新会话并检测完成标记 -> 任务成功、任务图完成
        orch.tick(now_ts=1003)
        detail = orch.get_graph(gid)
        task = detail["tasks"][0]
        assert task["status"] == "succeeded", f"task={task}"
        assert task["assigned_session_id"] == sid
        assert "任务已完成" in task["result_summary"]
        assert detail["status"] == "completed"
    finally:
        try:
            svc.tmux.run(["kill-server"])
        except Exception:
            pass
