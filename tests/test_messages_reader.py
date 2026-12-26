"""Messages 阅读与部分已读回归测试（纯 Claude Code）。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from ccdash.web.api import create_app


def _make_dataset(tmp_path: Path):
    from ccdash.config import CCDashConfig
    from ccdash.core.proc_scan import ProcInfo
    from ccdash.core.service import CCDashService
    from ccdash.tmux_ctrl.server import TmuxPaneInfo

    home = tmp_path / "home"
    data = tmp_path / "data"
    claude_dir = home / ".claude"
    for d in (claude_dir / "sessions", claude_dir / "projects" / "-workspace-Atlas", data):
        d.mkdir(parents=True, exist_ok=True)

    sid_c = "shared88-1111-4aaa-8bbb-0000000000a1"
    sid_other = "shared88-2222-4aaa-8bbb-0000000000a2"
    now_ms = int(time.time() * 1000) - 600_000

    c_path = claude_dir / "projects" / "-workspace-Atlas" / f"{sid_c}.jsonl"
    other_path = claude_dir / "projects" / "-workspace-Atlas" / f"{sid_other}.jsonl"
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
    other_path.write_text("", encoding="utf-8")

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

    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        claude_dir=claude_dir,
        tmux_socket="ccdash-test-reader",
        web_host="127.0.0.1",
        web_port=18899,
    )
    procs = [
        ProcInfo(pid=30001, ppid=1, state="S", proc_start="70001", tty="/dev/pts/30", cwd="/workspace/Atlas", cmdline="claude", argv=["claude"]),
    ]

    class _Tmux:
        socket = "ccdash-test-reader"
        def server_running(self): return True
        def has_session(self, name): return (True, None)
        def configure_server(self): pass
        def list_panes(self):
            return [TmuxPaneInfo("cc-a", "0", "%30", "/dev/pts/30", 30001, "claude", "/workspace/Atlas")]
        def list_clients(self): return {}

    svc = CCDashService(cfg, proc_scanner=lambda: list(procs), tmux_controller=_Tmux())
    return cfg, svc, sid_c, sid_other, c_path, other_path


def test_thinking_filtered_and_html_preserved_as_text(tmp_path: Path):
    cfg, svc, sid_c, _, _, _ = _make_dataset(tmp_path)
    app = create_app(cfg, service=svc)
    client = TestClient(app)

    res_c = client.get(f"/api/sessions/claude/{sid_c}/messages?limit=50").json()
    texts = [m["text"] for m in res_c["messages"]]
    assert any("<script>alert(1)</script>" in t for t in texts)
    assert all("绝不能泄露的内部思考" not in t for t in texts)


def test_partial_read_10_of_11_and_same_project_session_isolation(tmp_path: Path):
    cfg, svc, sid_c, sid_other, c_path, other_path = _make_dataset(tmp_path)
    app = create_app(cfg, service=svc)
    client = TestClient(app)

    msgs_10 = client.get(f"/api/sessions/claude/{sid_c}/messages?limit=50").json()["messages"]
    asst_10 = [m for m in msgs_10 if m["role"] == "assistant"]
    assert len(asst_10) == 10
    tenth = asst_10[-1]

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
    with other_path.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "uuid": "other-a1",
                    "sessionId": sid_other,
                    "cwd": "/workspace/Atlas",
                    "timestamp": now_ms + 50,
                    "message": {
                        "id": "cm-other-1",
                        "model": "claude-sonnet-4",
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "同工程另一 Claude 会话交叉事件"}],
                    },
                },
                ensure_ascii=False,
            )
            + "\n"
        )

    msgs_11 = client.get(f"/api/sessions/claude/{sid_c}/messages?limit=50").json()["messages"]
    elapsed_ms = (time.perf_counter() - t_write) * 1000
    assert elapsed_ms < 1000
    assert any(m["message_id"] == "ca-11" for m in msgs_11)
    assert all("另一 Claude 会话交叉事件" not in m["text"] for m in msgs_11)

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

    boot = client.get("/api/bootstrap").json()
    by_key = {s["stable_key"]: s for s in boot["sessions"]}
    assert by_key[f"claude:{sid_c}"]["is_unread"] is True
    assert by_key[f"claude:{sid_c}"]["read_state"]["read_message_id"] == tenth["message_id"]
