"""测试 T09, T14：输入解析拆包/粘包/非法拒绝、CJK HitMap 按钮对齐、单双击仲裁、多端防合击、排序后跳转一致性。"""

from __future__ import annotations

import time

from ccdash.core.proc_scan import ProcInfo
from ccdash.core.service import CCDashService
from ccdash.tmux_ctrl.server import TmuxPaneInfo
from ccdash.tui.app import CCDashTUI
from ccdash.tui.input_parser import ClickArbitrator, InputEvent, StreamInputParser

from conftest import DummyTmux, make_claude_session_reg, write_jsonl


def test_input_parser_fragmentation_coalescing_and_invalid():
    p = StreamInputParser()
    # 拆包：一个 OSC-777 封包分成 3 片到达
    pkt = b"\x1b]777;ccdash;md;/dev/pts/1;12;5\x07"
    assert p.feed(pkt[:7]) == []
    assert p.feed(pkt[7:18]) == []
    evs = p.feed(pkt[18:])
    assert len(evs) == 1
    assert evs[0].kind == "mouse_down" and evs[0].source_client == "/dev/pts/1" and (evs[0].x, evs[0].y) == (12, 5)

    # 粘包：两个不同客户端事件紧挨在一起 + 中文 UTF-8
    batch = (
        b"\x1b]777;ccdash;k;/dev/pts/2;J\x07"
        b"\x1b]777;ccdash;mu;/dev/pts/1;12;5\x07"
        + "中文".encode("utf-8")
    )
    evs2 = p.feed(batch)
    assert [(e.kind, e.key, e.source_client) for e in evs2] == [
        ("key", "J", "/dev/pts/2"),
        ("mouse_up", "", "/dev/pts/1"),
        ("key", "中", ""),
        ("key", "文", ""),
    ]

    # 非法/未展开来源标记必须被明确拒绝为 invalid，绝不沿用上一个来源
    bad = p.feed(b"\x1b]777;ccdash;k;#{client_tty};J\x07")
    assert len(bad) == 1 and bad[0].kind == "invalid"


def test_click_arbitrator_never_merges_two_clients():
    arb = ClickArbitrator(double_click_window_s=0.30)
    # 客户端 A 点击第 1 次
    arb.record_down("/dev/pts/1", "home", "body", "claude:s1")
    assert arb.handle_up(source_client="/dev/pts/1", page="home", region_kind="body", target_key="claude:s1", now=1.00) is None
    # 50ms 后客户端 B 点击同一行，绝不能合成双击！
    arb.record_down("/dev/pts/2", "home", "body", "claude:s1")
    assert arb.handle_up(source_client="/dev/pts/2", page="home", region_kind="body", target_key="claude:s1", now=1.05) is None
    # 到期后各自独立触发 single_click
    due = arb.flush_due(now=1.40)
    assert len(due) == 2
    assert all(d.action_type == "single_click" for d in due)

    # 同一客户端快速双击 -> 只触发 1 次 double_click，挂起单击被销毁
    arb.record_down("/dev/pts/1", "home", "body", "claude:s1")
    assert arb.handle_up(source_client="/dev/pts/1", page="home", region_kind="body", target_key="claude:s1", now=2.00) is None
    arb.record_down("/dev/pts/1", "home", "body", "claude:s1")
    res = arb.handle_up(source_client="/dev/pts/1", page="home", region_kind="body", target_key="claude:s1", now=2.12)
    assert res is not None and res.action_type == "double_click"
    assert arb.flush_due(now=3.00) == []


def test_t09_t14_cjk_hitmap_button_alignment_and_sort_stability(isolated_config):
    """验证中文项目名与窄屏下 [进入]/[只读] 按钮列严格纵向对齐，且排序后选中目标按 stable_key 保持不漂移。"""
    now_ms = int(time.time() * 1000)
    projects = [
        ("/work/中文工程一", "sid-cn-1", 5000, True, "/dev/pts/21", "%21", 4001),
        ("/work/project_alpha", "sid-pa-2", 100, False, "/dev/pts/91", None, 4002),
        ("/work/project_beta", "sid-pb-3", 99000, True, "/dev/pts/23", "%23", 4003),
    ]
    procs = []
    panes = []
    for cwd, sid, tok, jumpable, tty, pane_id, pid in projects:
        make_claude_session_reg(isolated_config.claude_dir, pid=pid, proc_start=str(pid), session_id=sid, cwd=cwd, status="idle", started_at_ms=now_ms)
        write_jsonl(
            isolated_config.claude_dir / "projects" / cwd.replace("/", "-") / f"{sid}.jsonl",
            [
                {"type": "user", "uuid": f"u-{sid}", "sessionId": sid, "cwd": cwd, "timestamp": now_ms - 1000, "message": {"role": "user", "content": f"任务 {cwd}"}},
                {"type": "assistant", "uuid": f"a-{sid}", "sessionId": sid, "cwd": cwd, "timestamp": now_ms, "message": {"id": f"m-{sid}", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完成"}], "usage": {"input_tokens": tok, "output_tokens": 10}}},
            ],
        )
        procs.append(ProcInfo(pid=pid, ppid=1, state="S", proc_start=str(pid), tty=tty, cwd=cwd, cmdline="claude", argv=["claude"]))
        if jumpable and pane_id:
            panes.append(TmuxPaneInfo(f"cc-{sid}", "0", pane_id, tty, pid, "claude", cwd))

    svc = CCDashService(isolated_config, proc_scanner=lambda: procs, tmux_controller=DummyTmux(panes=panes))
    tui = CCDashTUI(svc)
    tui.refresh_data()

    # 宽屏与窄屏分别渲染，检查所有会话行的按钮列 x1/x2 完全一致（纵向严格对齐！）
    for width in (120, 80):
        tui.render_once(width=width, height=34)
        btns = [r for r in tui.hitmap.regions if r.kind in ("enter_btn", "readonly_btn")]
        assert len(btns) == 3
        assert len({(b.x1, b.x2) for b in btns}) == 1, f"width={width} 按钮列未对齐: {btns}"

    # 选中 project_alpha（只读），切换排序为按 tokens 降序 -> 选中项必须仍是 claude:sid-pa-2，绝不飘到 project_beta！
    tui.state.selected_session_key = "claude:sid-pa-2"
    tui.handle_event(InputEvent(kind="key", key="s"))
    assert tui.state.sort_mode == "tokens"
    assert tui.state.selected_session_key == "claude:sid-pa-2"

    # 单击状态标签打开会话详情诊断，绝不标已读！
    tui.render_once(width=120, height=34)
    st_btn = next(r for r in tui.hitmap.regions if r.kind == "status_badge" and r.session_id == "sid-pa-2")
    tui.handle_event(InputEvent(kind="mouse_down", x=st_btn.x1, y=st_btn.y, source_client="/dev/pts/1"))
    assert tui.state.page == "session_detail"
    assert tui.state.active_session_key == "claude:sid-pa-2"
    assert svc.get_session("claude", "sid-pa-2").is_unread is True

    # 在阅读页打开 sid-cn-1 时，即便后台修改首页 selected_session_key 为 sid-pb-3，消息页渲染的按钮仍严格绑定 sid-cn-1！
    tui._open_messages("claude", "sid-cn-1")
    tui.state.selected_session_key = "claude:sid-pb-3"
    tui.render_once(width=120, height=34)
    msg_enter = next(r for r in tui.hitmap.regions if r.page == "messages" and r.kind == "enter_btn")
    assert msg_enter.session_id == "sid-cn-1"

    # 多会话项目即使搜索过滤后只剩 1 条，双击项目也不能代选直达！
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-work-project-alpha" / "sid-pa-extra.jsonl",
        [{"type": "user", "uuid": "u-ex", "sessionId": "sid-pa-extra", "cwd": "/work/project_alpha", "timestamp": now_ms - 5000, "message": {"role": "user", "content": "第二条"}}],
    )
    tui.refresh_data()
    tui.state.page = "home"
    tui._trigger_jump_project("/work/project_alpha", "/dev/pts/1", action="dblclick_project")
    assert tui.state.page == "project_detail"
    assert tui.state.active_project_key == "/work/project_alpha"
