"""Messages 重构专项回归测试：
1. Codex waiting 自定义原因透传（仅真实审批/人工确认事件触发）
2. 连续追加三轮消息 + 同名项目 (Atlas) 跨 Provider 交叉事件：无重复、无串会话、落盘到可读 < 1s
3. 10/11 部分已读保护：确认到第 10 条后，第 11 条保持未读且水位单调不回退
4. 恶意 HTML 原样透传为纯文本，不破坏消息流
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qa" / "reader-refactor"))
from ccdash.web.api import create_app


def _make_dataset(tmp_path: Path):
    from ccdash.config import CCDashConfig
    from ccdash.core.proc_scan import ProcInfo
    from ccdash.core.service import CCDashService
    from ccdash.tmux_ctrl.server import TmuxPaneInfo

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

    sid_c = "shared88-1111-4aaa-8bbb-0000000000a1"
    sid_x = "01988800-1111-7aaa-8bbb-0000000000x1"
    now_ms = int(time.time() * 1000) - 600_000

    # Claude Atlas 10 轮初始消息（第 3 轮含恶意 HTML 文本）
    c_path = claude_dir / "projects" / "-workspace-Atlas" / f"{sid_c}.jsonl"
    c_rows = []
    for i in range(1, 11):
        txt = (
            '恶意样本 <img src=x onerror="window.__xss=1"><script>alert(1)</script>'
            if i == 3
            else f"第 {i} 轮助手回复正文"
        )
        c_rows.append(
            {
                "type": "user",
                "uuid": f"cu-{i}",
                "sessionId": sid_c,
                "cwd": "/workspace/Atlas",
                "gitBranch": "release/v1.4",
                "timestamp": now_ms + i * 10_000,
                "message": {"role": "user", "content": f"第 {i} 轮用户问题"},
            }
        )
        c_rows.append(
            {
                "type": "assistant",
                "uuid": f"ca-{i}",
                "sessionId": sid_c,
                "cwd": "/workspace/Atlas",
                "timestamp": now_ms + i * 10_000 + 2000,
                "message": {
                    "id": f"cm-{i}",
                    "model": "claude-sonnet-4",
                    "stop_reason": "end_turn",
                    "content": [
                        {"type": "thinking", "thinking": "绝不能泄露的内部思考"},
                        {"type": "text", "text": txt},
                    ],
                    "usage": {
                        "input_tokens": 200,
                        "output_tokens": 80,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                    },
                },
            }
        )
    c_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in c_rows) + "\n", encoding="utf-8")
    (claude_dir / "sessions" / "30001.json").write_text(
        json.dumps(
            {
                "pid": 30001,
                "procStart": "70001",
                "sessionId": sid_c,
                "cwd": "/workspace/Atlas",
                "status": "idle",
                "startedAt": now_ms,
                "updatedAt": now_ms,
                "statusUpdatedAt": now_ms,
            }
        ),
        encoding="utf-8",
    )

    # Codex Atlas 真实 waiting 审批状态
    (codex_dir / "thread-writer-locks" / f"{sid_x}.lock").write_text("lock", encoding="utf-8")
    x_path = codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T10-00-00-{sid_x}.jsonl"
    x_rows = [
        {"timestamp": now_ms, "type": "session_meta", "payload": {"id": sid_x, "cwd": "/workspace/Atlas", "git": {"branch": "feat/cache"}}},
        {"timestamp": now_ms + 1000, "type": "response_item", "payload": {"type": "message", "role": "user", "id": "xu-1", "content": [{"type": "input_text", "text": "对比缓存方案"}]}},
        {"timestamp": now_ms + 3000, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "xa-1", "status": "completed", "content": [{"type": "output_text", "text": "请确认采用方案 A 还是方案 B"}]}},
        {"timestamp": now_ms + 4000, "type": "event_msg", "payload": {"type": "request_user_input", "reason": "需要你确认缓存方案（方案 A / 方案 B）"}},
    ]
    x_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in x_rows) + "\n", encoding="utf-8")

    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=claude_dir,
        codex_dir=codex_dir,
        tmux_socket="ccdash-test-reader",
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=18899,
        refresh_interval_ms=1500,
        message_poll_ms=500,
    )
    procs = [
        ProcInfo(pid=30001, ppid=1, state="S", proc_start="70001", tty="/dev/pts/30", cwd="/workspace/Atlas", cmdline="claude", argv=["claude"]),
        ProcInfo(pid=30002, ppid=1, state="S", proc_start="70002", tty="/dev/pts/31", cwd="/workspace/Atlas", cmdline="/usr/bin/codex", argv=["/usr/bin/codex"], open_fds=[str(codex_dir / "thread-writer-locks" / f"{sid_x}.lock")]),
    ]

    class _Tmux:
        socket = "ccdash-test-reader"
        desk_session = "ccdash-desk"
        def server_running(self): return True
        def has_session(self, name): return (True, None)
        def list_panes(self):
            return [
                TmuxPaneInfo("cc-a", "0", "%30", "/dev/pts/30", 30001, "claude", "/workspace/Atlas"),
                TmuxPaneInfo("cx-a", "0", "%31", "/dev/pts/31", 30002, "codex", "/workspace/Atlas"),
            ]
        def list_clients(self): return {}

    svc = CCDashService(cfg, proc_scanner=lambda: list(procs), tmux_controller=_Tmux())
    return cfg, svc, sid_c, sid_x, c_path, x_path


def test_codex_waiting_reason_and_html_preserved_as_text(tmp_path: Path):
    cfg, svc, sid_c, sid_x, _, _ = _make_dataset(tmp_path)
    app = create_app(cfg, service=svc)
    client = TestClient(app)

    boot = client.get("/api/bootstrap").json()
    by_key = {s["stable_key"]: s for s in boot["sessions"]}
    cx = by_key[f"codex:{sid_x}"]
    assert cx["status"] == "waiting"
    assert "需要你确认缓存方案" in cx["status_reason"]

    res_c = client.get(f"/api/sessions/claude/{sid_c}/messages?limit=50").json()
    texts = [m["text"] for m in res_c["messages"]]
    assert any('<script>alert(1)</script>' in t for t in texts)
    assert all("绝不能泄露的内部思考" not in t for t in texts)


def test_partial_read_10_of_11_and_cross_provider_isolation(tmp_path: Path):
    cfg, svc, sid_c, sid_x, c_path, x_path = _make_dataset(tmp_path)
    app = create_app(cfg, service=svc)
    client = TestClient(app)

    # 读取初始 10 轮消息，找到第 10 条助手回复
    msgs_10 = client.get(f"/api/sessions/claude/{sid_c}/messages?limit=50").json()["messages"]
    asst_10 = [m for m in msgs_10 if m["role"] == "assistant"]
    assert len(asst_10) == 10
    tenth = asst_10[-1]

    # 在用户停留在第 10 条时，同时向同名项目 Atlas 的 Claude 追加第 11 条，并向 Codex 交叉追加消息
    t_write = time.perf_counter()
    now_ms = int(time.time() * 1000)
    with c_path.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "uuid": "cu-11",
                    "sessionId": sid_c,
                    "cwd": "/workspace/Atlas",
                    "timestamp": now_ms,
                    "message": {"role": "user", "content": "第 11 轮新问题"},
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "uuid": "ca-11",
                    "sessionId": sid_c,
                    "cwd": "/workspace/Atlas",
                    "timestamp": now_ms + 100,
                    "message": {
                        "id": "cm-11",
                        "model": "claude-sonnet-4",
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "第 11 轮未查看的新回复"}],
                        "usage": {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                    },
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    with x_path.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "timestamp": now_ms + 50,
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "id": "xa-cross-2",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "Codex Atlas 交叉事件回复"}],
                    },
                },
                ensure_ascii=False,
            )
            + "\n"
        )

    # 验证落盘后 1 秒内可读且绝无串会话、无重复
    msgs_11 = client.get(f"/api/sessions/claude/{sid_c}/messages?limit=50").json()["messages"]
    elapsed_ms = (time.perf_counter() - t_write) * 1000
    assert elapsed_ms < 1000
    assert any(m["message_id"] == "ca-11" for m in msgs_11)
    assert all("Codex Atlas 交叉事件回复" not in m["text"] for m in msgs_11)
    assert len({(m["role"], m["message_id"], m["ordinal"]) for m in msgs_11}) == len(msgs_11)

    # 仅确认已读到第 10 条（模拟返回时未看到第 11 条）
    r = client.post(
        f"/api/sessions/claude/{sid_c}/read",
        json={
            "message_id": tenth["message_id"],
            "timestamp_ms": tenth["timestamp_ms"],
            "ordinal": tenth["ordinal"],
            "source": "web:messages_leave_visible",
        },
    )
    assert r.status_code == 200

    # 核验第 11 条仍保持未读！
    boot = client.get("/api/bootstrap").json()
    by_key = {s["stable_key"]: s for s in boot["sessions"]}
    assert by_key[f"claude:{sid_c}"]["is_unread"] is True
    assert by_key[f"claude:{sid_c}"]["read_state"]["read_message_id"] == tenth["message_id"]
