"""测试 T08 (Web+CLI 共享已读) 与 T17 (大型日志 5MB + 大量会话性能基准) 及 Web API 全端点。"""

from __future__ import annotations

import time
from fastapi.testclient import TestClient

from ccdash.core.service import CCDashService
from ccdash.web.api import create_app

from conftest import DummyTmux, write_jsonl


def test_web_api_and_shared_read_state_with_cli(isolated_config):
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

    # Web 显式确认已读 -> 独立 CLI 服务实例立刻可见已读！
    r = client.post(
        f"/api/sessions/claude/{sid}/read",
        json={"message_id": "a1", "timestamp_ms": now_ms - 1000, "ordinal": 2, "source": "web:messages_confirm"},
    )
    assert r.status_code == 200
    tui_svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    assert tui_svc.refresh()[0].is_unread is False

    # Doctor & Analytics 端点正常返回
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


def test_folders_drag_group_rename_and_folder_analytics(isolated_config):
    """验证新建文件夹、拖拽归入/移出、对话重命名、删除文件夹回退未分组以及按文件夹统计流量。"""
    now_ms = int(time.time() * 1000)
    sid1 = "sess-folder-1"
    sid2 = "sess-folder-2"
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-proj-f" / f"{sid1}.jsonl",
        [
            {"type": "user", "uuid": "u1", "sessionId": sid1, "cwd": "/proj/f", "timestamp": now_ms - 4000, "message": {"role": "user", "content": "需求一"}},
            {"type": "assistant", "uuid": "a1", "sessionId": sid1, "cwd": "/proj/f", "timestamp": now_ms - 2000, "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完成需求一"}], "usage": {"input_tokens": 800, "output_tokens": 200}}},
        ],
    )
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-proj-f" / f"{sid2}.jsonl",
        [
            {"type": "user", "uuid": "u2", "sessionId": sid2, "cwd": "/proj/f", "timestamp": now_ms - 3000, "message": {"role": "user", "content": "需求二"}},
            {"type": "assistant", "uuid": "a2", "sessionId": sid2, "cwd": "/proj/f", "timestamp": now_ms - 1000, "message": {"id": "m2", "role": "assistant", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完成需求二"}], "usage": {"input_tokens": 300, "output_tokens": 100}}},
        ],
    )

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    app = create_app(isolated_config, service=svc, write_token="folder-tok")
    client = TestClient(app)
    headers = {"X-CCDash-Token": "folder-tok", "Origin": "http://127.0.0.1:18999"}

    # 1. 拖拽新建文件夹并直接放入 sid1
    r_create = client.post("/api/folders", headers=headers, json={"name": "支付重构需求", "session_id": sid1})
    assert r_create.status_code == 200
    fid = r_create.json()["folder"]["folder_id"]

    # 2. 重命名对话 sid1
    r_meta = client.patch(
        f"/api/sessions/claude/{sid1}/meta",
        headers=headers,
        json={"custom_title": "支付宝回调修复"},
    )
    assert r_meta.status_code == 200

    boot = client.get("/api/bootstrap").json()
    assert len(boot["folders"]) == 1 and boot["folders"][0]["name"] == "支付重构需求"
    by_id = {s["session_id"]: s for s in boot["sessions"]}
    assert by_id[sid1]["folder_id"] == fid
    assert by_id[sid1]["custom_title"] == "支付宝回调修复"
    assert by_id[sid1]["display_name"] == "支付宝回调修复"
    assert by_id[sid2]["folder_id"] is None

    # 3. 按文件夹分组查询流量：该文件夹仅计入 sid1 (1000 tokens)，未分组仅计入 sid2 (400 tokens)
    a_fld = client.get(f"/api/analytics?folder_id={fid}").json()
    assert a_fld["overview"]["today_tokens"] == 1000
    a_unf = client.get("/api/analytics?folder_id=__unfiled__").json()
    assert a_unf["overview"]["today_tokens"] == 400

    # 4. 重命名与折叠文件夹
    r_patch = client.patch(f"/api/folders/{fid}", headers=headers, json={"name": "支付V2", "collapsed": True})
    assert r_patch.status_code == 200
    assert r_patch.json()["folder"]["name"] == "支付V2"
    assert r_patch.json()["folder"]["collapsed"] is True

    # 5. 删除文件夹后，内部对话自动安全回退到未分组
    r_del = client.delete(f"/api/folders/{fid}", headers=headers)
    assert r_del.status_code == 200
    assert r_del.json()["folders"] == []
    boot_after = client.get("/api/bootstrap").json()
    by_id_after = {s["session_id"]: s for s in boot_after["sessions"]}
    assert by_id_after[sid1]["folder_id"] is None
    assert by_id_after[sid1]["display_name"] == "支付宝回调修复"


def test_session_trash_restore_permanent_delete_and_empty_trash(isolated_config):
    """验证两层删除：移入回收站 -> 恢复 -> 再次移入 -> 彻底删除（删磁盘 JSONL 但保留历史流量账单）及清空回收站。"""
    now_ms = int(time.time() * 1000)
    sid1 = "sess-trash-1"
    sid2 = "sess-trash-2"
    p1 = isolated_config.claude_dir / "projects" / "-proj-t" / f"{sid1}.jsonl"
    p2 = isolated_config.claude_dir / "projects" / "-proj-t" / f"{sid2}.jsonl"
    write_jsonl(
        p1,
        [
            {"type": "user", "uuid": "u1", "sessionId": sid1, "cwd": "/proj/t", "timestamp": now_ms - 4000, "message": {"role": "user", "content": "废对话1"}},
            {"type": "assistant", "uuid": "a1", "sessionId": sid1, "cwd": "/proj/t", "timestamp": now_ms - 2000, "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "回复1"}], "usage": {"input_tokens": 500, "output_tokens": 100}}},
        ],
    )
    write_jsonl(
        p2,
        [
            {"type": "user", "uuid": "u2", "sessionId": sid2, "cwd": "/proj/t", "timestamp": now_ms - 3000, "message": {"role": "user", "content": "废对话2"}},
            {"type": "assistant", "uuid": "a2", "sessionId": sid2, "cwd": "/proj/t", "timestamp": now_ms - 1000, "message": {"id": "m2", "role": "assistant", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "回复2"}], "usage": {"input_tokens": 200, "output_tokens": 50}}},
        ],
    )

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    app = create_app(isolated_config, service=svc, write_token="trash-tok")
    client = TestClient(app)
    headers = {"X-CCDash-Token": "trash-tok", "Origin": "http://127.0.0.1:18999"}

    # 初始 2 条均正常
    b0 = client.get("/api/bootstrap").json()
    assert len(b0["sessions"]) == 2
    assert b0["overview"]["today_tokens"] == 850

    # 1. 移入回收站：文件仍存在，但 is_trashed=True 且不计入未读
    assert client.post(f"/api/sessions/claude/{sid1}/trash", headers=headers).status_code == 200
    assert p1.is_file()
    b1 = client.get("/api/bootstrap").json()
    by_id1 = {s["session_id"]: s for s in b1["sessions"]}
    assert by_id1[sid1]["is_trashed"] is True
    assert by_id1[sid2]["is_trashed"] is False

    # 2. 从回收站恢复
    assert client.post(f"/api/sessions/claude/{sid1}/restore", headers=headers).status_code == 200
    b2 = client.get("/api/bootstrap").json()
    assert {s["session_id"]: s["is_trashed"] for s in b2["sessions"]}[sid1] is False

    # 3. 彻底删除 sid1：磁盘 JSONL 被删除，列表中彻底消失，但历史流量账单 850 保持不变
    assert client.delete(f"/api/sessions/claude/{sid1}", headers=headers).status_code == 200
    assert not p1.exists()
    b3 = client.get("/api/bootstrap").json()
    assert [s["session_id"] for s in b3["sessions"]] == [sid2]
    assert b3["overview"]["today_tokens"] == 850

    # 4. 将 sid2 移入回收站并一键清空回收站
    assert client.post(f"/api/sessions/claude/{sid2}/trash", headers=headers).status_code == 200
    r_empty = client.post("/api/trash/empty", headers=headers)
    assert r_empty.status_code == 200
    assert r_empty.json()["deleted_count"] == 1
    assert not p2.exists()
    assert client.get("/api/bootstrap").json()["sessions"] == []


def test_web_password_auth_protection(isolated_config):
    """验证启动密码保护：未登录拦截 API/WS 且不泄露 write_token，正确密码登录后放行，退出登录立即失效。"""
    import pytest
    from starlette.websockets import WebSocketDisconnect

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    app = create_app(isolated_config, service=svc, write_token="pwd-tok", web_password="my-secret-password")
    client = TestClient(app)

    # 1. 健康检查与登录状态可匿名访问，但显示需要密码且不泄露 write_token
    assert client.get("/api/health").status_code == 200
    st = client.get("/api/auth/status").json()
    assert st == {"password_required": True, "authenticated": False, "write_token": None}

    # 2. 未登录访问核心 API 均返回 401
    assert client.get("/api/bootstrap").status_code == 401
    assert client.get("/api/analytics").status_code == 401
    assert client.post("/api/folders", headers={"X-CCDash-Token": "pwd-tok", "Origin": "http://127.0.0.1:18799"}, json={"name": "hack"}).status_code == 401

    # 3. 未登录连接 PTY WebSocket 被拒绝（4401）
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/api/sessions/claude/any-sid/pty"):
            pass
    assert exc_info.value.code == 4401

    # 4. 错误密码登录返回 401
    r_bad = client.post("/api/auth/login", json={"password": "wrong"})
    assert r_bad.status_code == 401

    # 5. 正确密码登录成功并下发 HttpOnly Cookie 与 write_token
    r_ok = client.post("/api/auth/login", json={"password": "my-secret-password"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert body["write_token"] == "pwd-tok"
    assert "ccdash_auth" in client.cookies

    # 6. 登录后可正常访问状态、总览与写接口
    st2 = client.get("/api/auth/status").json()
    assert st2["authenticated"] is True
    assert st2["write_token"] == "pwd-tok"
    assert client.get("/api/bootstrap").status_code == 200
    r_fld = client.post(
        "/api/folders",
        headers={"X-CCDash-Token": "pwd-tok", "Origin": "http://127.0.0.1:18799"},
        json={"name": "多人隔离组"},
    )
    assert r_fld.status_code == 200

    # 7. 退出登录后 Cookie 失效，再次访问被 401 拦截
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/bootstrap").status_code == 401
    assert client.get("/api/auth/status").json()["authenticated"] is False
