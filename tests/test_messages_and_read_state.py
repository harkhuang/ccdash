"""测试 T07, T08：实时消息三轮增量同步、半行/重复文本/思考过滤、10/11 已读竞态、单调持久化与跨端同步。"""

from __future__ import annotations

import json
import time

from ccdash.core.service import CCDashService
from ccdash.tui.app import CCDashTUI
from ccdash.tui.input_parser import InputEvent

from conftest import DummyTmux, write_jsonl


def test_t07_live_three_rounds_incremental_and_noise_filtering(isolated_config):
    """连续三轮追加、穿插 thinking/tool_use/重复文本“你好”/半行，验证均在 < 1s 内同步且不丢不重。"""
    sid = "live-sync-sid-001"
    jpath = isolated_config.claude_dir / "projects" / "-p1" / f"{sid}.jsonl"
    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    base_ts = int(time.time() * 1000)

    latencies_ms = []
    for r in range(1, 4):
        t0 = time.perf_counter()
        # 故意两次发送完全相同的“你好”，验证不按文本去重！
        user_text = "你好" if r in (1, 2) else "第三轮测试"
        records = [
            {"type": "user", "uuid": f"u{r}", "sessionId": sid, "cwd": "/p1", "timestamp": base_ts + r * 1000, "message": {"role": "user", "content": user_text}},
            # 穿插自动续接摘要与 tool_result，必须被过滤
            {"type": "user", "uuid": f"meta{r}", "sessionId": sid, "cwd": "/p1", "isMeta": True, "timestamp": base_ts + r * 1000 + 10, "message": {"role": "user", "content": "This session is being continued from a previous conversation"}},
            {"type": "user", "uuid": f"tr{r}", "sessionId": sid, "cwd": "/p1", "timestamp": base_ts + r * 1000 + 20, "message": {"role": "user", "content": [{"type": "tool_result", "content": "raw stdout noise"}]}},
            {"type": "assistant", "uuid": f"a{r}", "sessionId": sid, "cwd": "/p1", "timestamp": base_ts + r * 1000 + 100, "message": {"id": f"m{r}", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": "内部思考不可展示"}, {"type": "tool_use", "name": "Read", "input": {"file_path": "/p1/main.py"}}, {"type": "text", "text": f"第{r}轮可见回答"}]}},
        ]
        write_jsonl(jpath, records, append=(r > 1))
        # 追加一个不完整半行，验证不崩溃且等待补全
        if r == 2:
            with jpath.open("a", encoding="utf-8") as f:
                f.write('{"type":"user","uuid":"half"')
        svc.refresh(full_history=False)
        msgs, _ = svc.get_messages("claude", sid)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(dt_ms)
        assert dt_ms < 1000.0
        assert len(msgs) == r * 2
        assert all("内部思考" not in m.text for m in msgs)
        assert all("raw stdout noise" not in m.text for m in msgs)
        if r == 2:
            # 清理半行以便第 3 轮追加有效 JSON
            raw = jpath.read_text(encoding="utf-8")
            jpath.write_text(raw[: raw.rfind('{"type":"user","uuid":"half"')], encoding="utf-8")

    # 两次“你好”均完整保留
    msgs_final, _ = svc.get_messages("claude", sid)
    user_texts = [m.text for m in msgs_final if m.role == "user"]
    assert user_texts == ["你好", "你好", "第三轮测试"]


def test_t08_read_state_10_vs_11_race_monotonic_and_real_user_input(isolated_config):
    """验证 10/11 条竞态、旧写入不覆盖新位置、真实用户输入确认上一轮、跨天重启不丢已读。"""
    sid = "read-race-sid"
    jpath = isolated_config.claude_dir / "projects" / "-p1" / f"{sid}.jsonl"
    base_ts = int(time.time() * 1000) - 86400_000  # 跨天前一天

    # 写入 10 轮对话
    recs = []
    for i in range(1, 11):
        recs.append({"type": "user", "uuid": f"u{i}", "sessionId": sid, "cwd": "/p1", "timestamp": base_ts + i * 2000, "message": {"role": "user", "content": f"问题 {i}"}})
        recs.append({"type": "assistant", "uuid": f"a{i}", "sessionId": sid, "cwd": "/p1", "timestamp": base_ts + i * 2000 + 500, "message": {"id": f"m{i}", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": f"回复 {i}"}]}})
    write_jsonl(jpath, recs)

    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    sessions = svc.refresh()
    assert sessions[0].is_unread is True

    # 模拟用户看完第 10 条（此时第 11 条刚到达尚未看到）
    a10_ts = base_ts + 10 * 2000 + 500
    write_jsonl(
        jpath,
        [{"type": "assistant", "uuid": "a11", "sessionId": sid, "cwd": "/p1", "timestamp": a10_ts + 1000, "message": {"id": "m11", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "回复 11"}]}}],
        append=True,
    )
    # 仅确认到第 10 条
    svc.read_state_mgr.mark_read_up_to("claude", sid, message_id="a10", timestamp_ms=a10_ts, ordinal=20, source="tui:view")
    s_after = svc.refresh()[0]
    assert s_after.is_unread is True  # 第 11 条必须仍保持未读！

    # 确认到第 11 条后，再尝试用更旧的第 5 条覆盖，必须保持第 11 条不回退！
    svc.read_state_mgr.mark_read_up_to("claude", sid, message_id="a11", timestamp_ms=a10_ts + 1000, ordinal=21, source="web:view")
    rs_after_old = svc.read_state_mgr.mark_read_up_to("claude", sid, message_id="a5", timestamp_ms=base_ts + 5 * 2000 + 500, ordinal=10, source="stale_writer")
    assert rs_after_old.read_message_id == "a11"
    assert svc.refresh()[0].is_unread is False

    # 新一轮到达（a12）变未读；随后用户发送真实新输入（u13），自动确认上一轮 a12！
    write_jsonl(
        jpath,
        [{"type": "assistant", "uuid": "a12", "sessionId": sid, "cwd": "/p1", "timestamp": a10_ts + 5000, "message": {"id": "m12", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "回复 12"}]}}],
        append=True,
    )
    assert svc.refresh()[0].is_unread is True

    write_jsonl(
        jpath,
        [{"type": "user", "uuid": "u13", "sessionId": sid, "cwd": "/p1", "timestamp": a10_ts + 8000, "message": {"role": "user", "content": "好的继续下一步"}}],
        append=True,
    )
    assert svc.refresh()[0].is_unread is False

    # 重启服务实例后（模拟服务/看板重启），已读位置仍从 SQLite 精确恢复
    svc_restarted = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    assert svc_restarted.read_state_mgr.get("claude", sid).read_message_id == "a11"
