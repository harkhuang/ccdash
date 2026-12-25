"""对话式总控 Bot 测试：LLM 动作预览/人工确认/执行、规则降级、Web/CLI 入口与任务补充指令。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ccdash.core.service import CCDashService
from ccdash.web.api import create_app

from conftest import DummyTmux


def _mk_bot(isolated_config):
    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    injected: list[tuple[str, str]] = []

    def _inject(pane_id, text, *, buffer_name="ccdash-task"):
        injected.append((pane_id, text))

    svc.tmux.inject_text = _inject  # type: ignore[attr-defined]
    svc.orchestrator.launcher = lambda g, t: (f"sess-{t['task_key']}", "%1")
    svc.orchestrator.prompt_sender = lambda t, p: None
    return svc, injected


def _make_approval_graph(svc):
    g = svc.orchestrator.create_graph(
        {
            "name": "bot-demo",
            "cwd": "/tmp",
            "max_concurrency": 1,
            "tasks": [
                {"key": "a", "title": "设计", "prompt": "do a", "approval": True, "priority": 1},
                {"key": "b", "title": "实现", "prompt": "do b", "depends_on": ["a"], "priority": 2},
                {"key": "c", "title": "测试", "prompt": "do c", "depends_on": ["b"]},
            ],
        },
        activate=True,
        now_ts=1000,
    )
    gid = g["id"]
    svc.orchestrator.tick(now_ts=1000)
    return gid


def test_control_bot_llm_preview_confirm_and_execution(isolated_config):
    svc, injected = _mk_bot(isolated_config)
    bot = svc.control_bot
    gid = _make_approval_graph(svc)
    assert {t["task_key"]: t["status"] for t in svc.orchestrator.get_graph(gid)["tasks"]}["a"] == "awaiting_approval"

    llm_calls = []

    def runner(provider, prompt, cwd, timeout_s):
        llm_calls.append(prompt)
        return json.dumps(
            {
                "reply": "a 正在等待审批；先批准 a，并把 b 的优先级提到 20。",
                "actions": [
                    {"action": "approve_task", "graph_id": gid, "task_key": "a"},
                    {"action": "set_priority", "graph_id": gid, "task_key": "b", "args": {"priority": 20}},
                ],
            },
            ensure_ascii=False,
        )

    msg = bot.ask("批准 a 并提高 b 优先级", graph_id=gid, provider="claude", runner=runner, now_ts=1001)
    assert msg["brain_source"] == "llm"
    assert msg["status"] == "pending_confirm"
    assert "批准" in msg["bot_reply"]
    assert len(msg["proposed_actions"]) == 2
    assert all(a["valid"] for a in msg["proposed_actions"])
    assert "批准审批任务" in msg["proposed_actions"][0]["summary"]
    assert "优先级" in msg["proposed_actions"][1]["summary"]
    assert llm_calls and "当前任务图快照" in llm_calls[0]

    # 未确认前绝不能改变调度状态
    tasks = {t["task_key"]: t for t in svc.orchestrator.get_graph(gid)["tasks"]}
    assert tasks["a"]["status"] == "awaiting_approval"
    assert tasks["b"]["priority"] == 2

    confirmed = bot.confirm(int(msg["id"]), now_ts=1002)
    assert confirmed["status"] == "executed"
    assert all(r["ok"] for r in confirmed["results"]), confirmed["results"]
    tasks = {t["task_key"]: t for t in svc.orchestrator.get_graph(gid)["tasks"]}
    assert tasks["a"]["status"] == "ready"  # 批准后进入 ready，等待调度派发
    assert tasks["b"]["priority"] == 20
    kinds = [e["kind"] for e in svc.orchestrator.get_graph(gid)["events"]]
    assert "task_approved" in kinds and "task_priority_changed" in kinds

    # 已执行的响应不能再确认/取消
    with pytest.raises(ValueError):
        bot.confirm(int(msg["id"]))
    with pytest.raises(ValueError):
        bot.cancel(int(msg["id"]))

    # 推进：tick 派发 a -> 模拟 a 完成 -> tick 派发 b -> 向运行中的 b 追加总控指令
    svc.orchestrator.tick(now_ts=1003)
    tasks = {t["task_key"]: t for t in svc.orchestrator.get_graph(gid)["tasks"]}
    assert tasks["a"]["status"] == "running"
    svc.orchestrator.complete_task(gid, "a", result="设计完成", now_ts=1004)
    svc.orchestrator.tick(now_ts=1005)
    tasks = {t["task_key"]: t for t in svc.orchestrator.get_graph(gid)["tasks"]}
    assert tasks["b"]["status"] == "running" and tasks["b"]["tmux_pane"] == "%1"

    def runner2(provider, prompt, cwd, timeout_s):
        return json.dumps(
            {
                "reply": "已准备向运行中的 b 追加指令。",
                "actions": [
                    {"action": "send_instruction", "graph_id": gid, "task_key": "b", "args": {"message": "改用 pytest 并补边界用例"}}
                ],
            },
            ensure_ascii=False,
        )

    msg2 = bot.ask("告诉 b 改用 pytest", graph_id=gid, runner=runner2, now_ts=1006)
    assert msg2["status"] == "pending_confirm"
    assert msg2["proposed_actions"][0]["risk"] == "high"
    assert injected == []
    confirmed2 = bot.confirm(int(msg2["id"]), now_ts=1007)
    assert confirmed2["results"][0]["ok"]
    assert len(injected) == 1
    assert injected[0][0] == "%1" and "改用 pytest 并补边界用例" in injected[0][1]
    assert "总控补充指令" in injected[0][1]
    assert any(e["kind"] == "instruction_sent" for e in svc.orchestrator.get_graph(gid)["events"])

    # update_prompt 动作（针对 pending 的 c：当前 c 依赖 b，可修改提示词）
    def runner3(provider, prompt, cwd, timeout_s):
        return json.dumps(
            {
                "reply": "将更新 c 的提示词。",
                "actions": [{"action": "update_prompt", "graph_id": gid, "task_key": "c", "args": {"prompt": "新的测试提示词"}}],
            },
            ensure_ascii=False,
        )

    msg3 = bot.ask("改 c 提示词", graph_id=gid, runner=runner3)
    assert bot.confirm(int(msg3["id"]))["results"][0]["ok"]
    assert {t["task_key"]: t for t in svc.orchestrator.get_graph(gid)["tasks"]}["c"]["prompt"] == "新的测试提示词"


def test_control_bot_invalid_action_preview_and_cancel(isolated_config):
    svc, _ = _mk_bot(isolated_config)
    bot = svc.control_bot
    gid = _make_approval_graph(svc)

    def runner(provider, prompt, cwd, timeout_s):
        return json.dumps(
            {
                "reply": "尝试对非等待审批任务执行批准。",
                "actions": [
                    {"action": "approve_task", "graph_id": gid, "task_key": "b"},
                    {"action": "bogus_action", "graph_id": gid},
                ],
            }
        )

    msg = bot.ask("乱来", graph_id=gid, runner=runner)
    assert msg["status"] == "pending_confirm"
    assert all(not a["valid"] for a in msg["proposed_actions"])
    assert "无需审批" in msg["proposed_actions"][0]["error"]
    assert "不支持的动作" in msg["proposed_actions"][1]["error"]
    # 取消后状态不变、不可再确认
    cancelled = bot.cancel(int(msg["id"]))
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ValueError):
        bot.confirm(int(msg["id"]))
    # 即使强行确认无效动作也只会返回失败结果，不破坏状态
    g = svc.orchestrator.get_graph(gid)
    assert {t["task_key"]: t["status"] for t in g["tasks"]}["b"] == "pending"


def test_control_bot_rule_fallback_zero_token(isolated_config):
    svc, _ = _mk_bot(isolated_config)
    bot = svc.control_bot
    gid = _make_approval_graph(svc)

    def down_runner(*args):
        raise RuntimeError("provider binary missing")

    # 1) 查询：规则直接回答，无动作
    q = bot.ask("查看当前状态", graph_id=gid, runner=down_runner)
    assert q["brain_source"] == "rules"
    assert q["status"] == "answered" and q["proposed_actions"] == []
    assert "bot-demo" in q["bot_reply"] and "awaiting_approval" in q["bot_reply"]
    assert "provider binary missing" in q["error_text"]

    # 2) 批准任务
    r = bot.ask(f"批准 a", graph_id=gid, runner=down_runner)
    assert r["brain_source"] == "rules"
    assert r["proposed_actions"][0]["action"] == "approve_task" and r["proposed_actions"][0]["valid"]
    assert {t["task_key"]: t["status"] for t in svc.orchestrator.get_graph(gid)["tasks"]}["a"] == "awaiting_approval"
    bot.confirm(int(r["id"]))
    assert {t["task_key"]: t["status"] for t in svc.orchestrator.get_graph(gid)["tasks"]}["a"] == "ready"

    # 3) 修改优先级
    p = bot.ask("把 b 的优先级设为 15", graph_id=gid, runner=down_runner)
    assert p["proposed_actions"][0]["action"] == "set_priority"
    assert p["proposed_actions"][0]["args"]["priority"] == 15
    bot.confirm(int(p["id"]))
    assert {t["task_key"]: t for t in svc.orchestrator.get_graph(gid)["tasks"]}["b"]["priority"] == 15

    # 4) 图暂停/恢复
    pz = bot.ask("暂停任务图", graph_id=gid, runner=down_runner)
    assert pz["proposed_actions"][0]["action"] == "pause_graph"
    bot.confirm(int(pz["id"]))
    assert svc.orchestrator.get_graph(gid)["status"] == "paused"
    rs = bot.ask("恢复调度", graph_id=gid, runner=down_runner)
    assert rs["proposed_actions"][0]["action"] == "resume_graph"
    bot.confirm(int(rs["id"]))
    assert svc.orchestrator.get_graph(gid)["status"] == "active"


def test_control_bot_web_api_and_history(isolated_config, monkeypatch):
    svc, _ = _mk_bot(isolated_config)
    gid = _make_approval_graph(svc)

    # Web 请求走规则降级（避免真实模型调用）
    monkeypatch.setattr(svc.orchestrator, "_run_planner_provider", lambda *a: (_ for _ in ()).throw(RuntimeError("offline")))
    app = create_app(isolated_config, service=svc)
    client = TestClient(app)

    r = client.post("/api/bot/messages", json={"text": "批准 a", "graph_id": gid, "provider": "claude"})
    assert r.status_code == 200
    msg = r.json()["message"]
    assert msg["status"] == "pending_confirm" and msg["proposed_actions"][0]["action"] == "approve_task"

    hist = client.get("/api/bot/messages").json()["messages"]
    assert len(hist) == 1 and hist[0]["id"] == msg["id"]

    r_conf = client.post(f"/api/bot/messages/{msg['id']}/confirm")
    assert r_conf.status_code == 200
    conf = r_conf.json()["message"]
    assert conf["status"] == "executed" and conf["results"][0]["ok"]
    assert {t["task_key"]: t["status"] for t in svc.orchestrator.get_graph(gid)["tasks"]}["a"] == "ready"

    # 取消流程
    r2 = client.post("/api/bot/messages", json={"text": "暂停任务图", "graph_id": gid}).json()["message"]
    assert r2["status"] == "pending_confirm"
    r_cancel = client.post(f"/api/bot/messages/{r2['id']}/cancel")
    assert r_cancel.status_code == 200 and r_cancel.json()["message"]["status"] == "cancelled"
    assert client.post(f"/api/bot/messages/{r2['id']}/confirm").status_code == 400
    assert client.post("/api/bot/messages/999999/confirm").status_code == 400
    assert client.post("/api/bot/messages", json={"text": "   "}).status_code == 400


def test_cli_bot_rule_ask_and_confirm(tmp_path, monkeypatch, capsys):
    from ccdash import cli
    import ccdash.core.orchestrator as orch_mod

    home = tmp_path / "home"
    data = tmp_path / "data"
    for d in (home / ".claude", home / ".codex", data):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CCDASH_USER_HOME", str(home))
    monkeypatch.setenv("CCDASH_DATA_DIR", str(data))
    monkeypatch.setenv("CCDASH_CLAUDE_DIR", str(home / ".claude"))
    monkeypatch.setenv("CCDASH_CODEX_DIR", str(home / ".codex"))
    monkeypatch.setenv("CCDASH_TMUX_SOCKET", f"ccdash-cli-bot-{os.getpid()}")
    # 强制规则降级，确保测试零 token
    monkeypatch.setattr(orch_mod.Orchestrator, "_run_planner_provider", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))

    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"name": "cli-bot-dag", "tasks": [{"key": "x", "prompt": "do x"}]}))
    assert cli.main(["orch", "create", str(spec_file), "--draft"]) == 0
    capsys.readouterr()
    assert cli.main(["orch", "list"]) == 0
    gid = capsys.readouterr().out.split()[0]

    # 激活后暂停（规则解析）
    assert cli.main(["orch", "activate", gid]) == 0
    capsys.readouterr()
    assert cli.main(["bot", "ask", "暂停", gid, "--json"]) == 0
    msg = json.loads(capsys.readouterr().out)
    assert msg["status"] == "pending_confirm" and msg["proposed_actions"][0]["action"] == "pause_graph"
    # 未确认前状态不变
    assert cli.main(["orch", "show", gid, "--json"]) == 0
    g = json.loads(capsys.readouterr().out)
    assert g["status"] == "active"

    assert cli.main(["bot", "confirm", str(msg["id"]), "--json"]) == 0
    conf = json.loads(capsys.readouterr().out)
    assert conf["status"] == "executed" and conf["results"][0]["ok"]
    assert cli.main(["orch", "show", gid, "--json"]) == 0
    g = json.loads(capsys.readouterr().out)
    assert g["status"] == "paused"

    assert cli.main(["bot", "history", "--json"]) == 0
    hist = json.loads(capsys.readouterr().out)
    assert len(hist) == 1 and hist[0]["user_text"] == f"暂停 {gid}"

    # 查询类
    assert cli.main(["bot", "ask", "查看状态", "--json"]) == 0
    q = json.loads(capsys.readouterr().out)
    assert q["status"] == "answered" and "cli-bot-dag" in q["bot_reply"]
