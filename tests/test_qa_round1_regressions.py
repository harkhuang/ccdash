"""回归测试：Claude 多块流式去重与未关联进程隔离。"""

from __future__ import annotations

import time

from ccdash.core.proc_scan import ProcInfo
from ccdash.core.service import CCDashService

from conftest import DummyTmux, write_jsonl


def test_t03_incremental_claude_multiblock_and_unlinked_proc(isolated_config):
    """Claude 同一逻辑消息 3 块输出只计 1 次 = 600；无 sid 的 Claude 进程列为待关联，绝不归并同目录会话。"""
    now_ms = int(time.time() * 1000)
    proj = "/workspace/IncTest"

    csid = "claude-multiblock-0001"
    write_jsonl(
        isolated_config.claude_dir / "projects" / "-workspace-IncTest" / f"{csid}.jsonl",
        [
            {"type": "assistant", "uuid": "a1", "sessionId": csid, "cwd": proj, "timestamp": now_ms + 10, "message": {"id": "m_same", "model": "claude-4", "stop_reason": None, "content": [{"type": "text", "text": "段1"}], "usage": {"input_tokens": 500, "output_tokens": 30}}},
            {"type": "assistant", "uuid": "a2", "sessionId": csid, "cwd": proj, "timestamp": now_ms + 20, "message": {"id": "m_same", "model": "claude-4", "stop_reason": None, "content": [{"type": "text", "text": "段2"}], "usage": {"input_tokens": 500, "output_tokens": 70}}},
            {"type": "assistant", "uuid": "a3", "sessionId": csid, "cwd": proj, "timestamp": now_ms + 30, "message": {"id": "m_same", "model": "claude-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "段3"}], "usage": {"input_tokens": 500, "output_tokens": 100}}},
        ],
    )

    procs = [
        ProcInfo(pid=7777, ppid=1, state="S", proc_start="77771", tty="/dev/pts/77", cwd=proj, cmdline="claude", argv=["claude"]),
    ]
    svc = CCDashService(isolated_config, proc_scanner=lambda: procs, tmux_controller=DummyTmux())
    sessions = svc.refresh(full_history=True)

    cc = svc.get_session("claude", csid)
    assert cc.usage.total_tokens == 600
    assert svc.get_analytics()["overview"]["today_tokens"] == 600
    unlinked = [s for s in sessions if s.is_unlinked]
    assert len(unlinked) == 1 and unlinked[0].runtime.pid == 7777
    assert cc.is_online is False
