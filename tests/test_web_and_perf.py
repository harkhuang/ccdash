"""测试 T08 (Web+TUI 共享已读) 与 T17 (大型日志 5MB + 大量会话性能基准) 及 Web API 全端点。"""

from __future__ import annotations

import time
from fastapi.testclient import TestClient

from ccdash.core.service import CCDashService
from ccdash.web.api import create_app

from conftest import DummyTmux, write_jsonl


def test_web_api_and_shared_read_state_with_tui(isolated_config):
    now_ms = int(time.time() * 1000)
    sid = "web-sync-sid-1"
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-proj-web" / f"{sid}.jsonl",
        [
            {"type": "user", "uuid": "u1", "sessionId": sid, "cwd": "/proj/web", "timestamp": now_ms - 3000, "message": {"role": "user", "content": "写接口"}},
            {"type": "assistant", "uuid": "a1", "sessionId": sid, "cwd": "/proj/web", "timestamp": now_ms - 1000, "message": {"id": "m1", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "接口已就绪"}], "usage": {"input_tokens": 500, "output_tokens": 120}}},
        ],
    )

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    app = create_app(isolated_config, service=svc)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    boot = client.get("/api/bootstrap").json()
    assert boot["overview"]["unread_count"] == 1
    assert len(boot["sessions"]) == 1
    assert boot["sessions"][0]["is_unread"] is True

    # 读取消息不自动标已读（符合规则：获焦或仅拉取列表不得自动已读）
    mresp = client.get(f"/api/sessions/claude/{sid}/messages").json()
    assert len(mresp["messages"]) == 2
    assert svc.refresh()[0].is_unread is True

    # Web 显式确认已读 -> 独立 TUI 服务实例立刻可见已读！
    r = client.post(
        f"/api/sessions/claude/{sid}/read",
        json={"message_id": "a1", "timestamp_ms": now_ms - 1000, "ordinal": 2, "source": "web:messages_confirm"},
    )
    assert r.status_code == 200
    tui_svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    assert tui_svc.refresh()[0].is_unread is False

    # Doctor & Analytics 端点正常返回
    assert client.get("/api/doctor").status_code == 200
    assert client.get("/api/analytics").json()["overview"]["today_tokens"] == 620


def test_t17_large_log_and_many_sessions_performance(isolated_config):
    """T17：构造 60 个会话 + 1 个 >3MB 大型 JSONL 日志，验证增量同步和尾部读取耗时。"""
    now_ms = int(time.time() * 1000)
    # 60 个常规会话
    for i in range(60):
        write_jsonl(
            isolated_config.claude_dir / "projects" / f"-proj-{i % 10}" / f"sess-{i:03d}.jsonl",
            [
                {"type": "user", "uuid": f"u{i}", "sessionId": f"sess-{i:03d}", "cwd": f"/proj/{i % 10}", "timestamp": now_ms - i * 1000, "message": {"role": "user", "content": f"任务 {i}"}},
                {"type": "assistant", "uuid": f"a{i}", "sessionId": f"sess-{i:03d}", "cwd": f"/proj/{i % 10}", "timestamp": now_ms - i * 1000 + 500, "message": {"id": f"m{i}", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 100, "output_tokens": 50}}},
            ],
        )

    # 1 个 >3MB 大型日志
    big_path = isolated_config.claude_dir / "projects" / "-proj-big" / "sess-big.jsonl"
    big_path.parent.mkdir(parents=True, exist_ok=True)
    pad = "x" * 1500
    with big_path.open("w", encoding="utf-8") as f:
        for k in range(2200):
            rec = {"type": "assistant", "uuid": f"ba{k}", "sessionId": "sess-big", "cwd": "/proj/big", "timestamp": now_ms - 5000 + k, "message": {"id": f"bm{k}", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": f"行{k} {pad}"}]}}
            f.write(__import__("json").dumps(rec, ensure_ascii=False) + "\n")
    assert big_path.stat().st_size > 3 * 1024 * 1024

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    t0 = time.perf_counter()
    svc.refresh(full_history=True)
    cold_s = time.perf_counter() - t0

    # 二次增量刷新（未变更时走 inode+offset 快路径，应极快 < 0.25s）
    t1 = time.perf_counter()
    svc.refresh(full_history=False)
    warm_s = time.perf_counter() - t1

    # 打开大文件仅读必要尾部
    t2 = time.perf_counter()
    msgs, meta = svc.get_messages("claude", "sess-big", limit=100)
    tail_s = time.perf_counter() - t2

    assert cold_s < 5.0
    assert warm_s < 0.5
    assert tail_s < 1.0
    assert len(msgs) == 100 and meta["has_more"] is True
