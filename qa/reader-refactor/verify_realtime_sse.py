"""双端并发 SSE + 同名项目交叉事件 + 断线重连恢复实测脚本（针对 127.0.0.1:18891）。"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Any

BASE = "http://127.0.0.1:18891"
SID_CLAUDE_ATLAS = "shared88-1111-4aaa-8bbb-0000000000a1"
SID_CODEX_ATLAS = "01988800-1111-7aaa-8bbb-0000000000x1"


def post_json(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sse_listener(name: str, stop_ev: threading.Event, received: dict[str, list[tuple[int, dict[str, Any]]]]):
    url = f"{BASE}/api/stream?provider=claude&session_id={SID_CLAUDE_ATLAS}"
    req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        for raw in resp:
            if stop_ev.is_set():
                break
            line = raw.decode("utf-8", errors="ignore").strip()
            if not line.startswith("data: "):
                continue
            now_ms = int(time.time() * 1000)
            payload = json.loads(line[6:])
            received[name].append((now_ms, payload))


def main() -> None:
    received: dict[str, list[tuple[int, dict[str, Any]]]] = {"clientA": [], "clientB": []}
    stop_ev = threading.Event()
    t1 = threading.Thread(target=sse_listener, args=("clientA", stop_ev, received), daemon=True)
    t2 = threading.Thread(target=sse_listener, args=("clientB", stop_ev, received), daemon=True)
    t1.start()
    t2.start()

    # 等待两端都收到初始快照
    t0 = time.time()
    while time.time() - t0 < 5:
        if received["clientA"] and received["clientB"]:
            break
        time.sleep(0.05)
    assert received["clientA"] and received["clientB"], "双端未收到初始 SSE 快照"

    latencies: list[dict[str, Any]] = []
    for i in range(1, 4):
        tag = f"dual-rt-{i}"
        marker = f"DUAL_ROUND_{i}_SYNC_OK"
        # 在第 2 轮前交叉发出同名项目 Codex·Atlas 事件
        if i == 2:
            post_json(
                "/__test/append",
                {
                    "provider": "codex",
                    "session_id": SID_CODEX_ATLAS,
                    "user_text": "同名 Atlas Codex 交叉测试",
                    "assistant_text": "CROSS_CODEX_ATLAS_ONLY_MARKER",
                    "msg_tag": "cross-cx-1",
                },
            )
        res = post_json(
            "/__test/append",
            {
                "provider": "claude",
                "session_id": SID_CLAUDE_ATLAS,
                "user_text": f"实时同步第 {i} 轮提问",
                "assistant_text": marker,
                "msg_tag": tag,
            },
        )
        written_ms = int(res["written_at_ms"])

        found_a = None
        found_b = None
        deadline = time.time() + 5
        while time.time() < deadline and (found_a is None or found_b is None):
            for ts_ms, pl in received["clientA"]:
                if found_a is None and any(marker in m["text"] for m in pl.get("messages", [])):
                    found_a = ts_ms
            for ts_ms, pl in received["clientB"]:
                if found_b is None and any(marker in m["text"] for m in pl.get("messages", [])):
                    found_b = ts_ms
            if found_a is None or found_b is None:
                time.sleep(0.02)

        assert found_a is not None and found_b is not None, f"第 {i} 轮双端未及时收到"
        lat_a = max(0, found_a - written_ms)
        lat_b = max(0, found_b - written_ms)
        latencies.append({"round": i, "clientA_ms": lat_a, "clientB_ms": lat_b})

    # 检查无重复、无串入 Codex·Atlas 交叉事件
    last_msgs_a = received["clientA"][-1][1]["messages"]
    last_msgs_b = received["clientB"][-1][1]["messages"]
    ids_a = [(m["role"], m["message_id"], m["ordinal"]) for m in last_msgs_a]
    ids_b = [(m["role"], m["message_id"], m["ordinal"]) for m in last_msgs_b]
    assert len(ids_a) == len(set(ids_a)), "clientA 存在重复消息"
    assert len(ids_b) == len(set(ids_b)), "clientB 存在重复消息"
    assert all("CROSS_CODEX_ATLAS_ONLY_MARKER" not in m["text"] for m in last_msgs_a), "串入 Codex 消息"
    assert all("CROSS_CODEX_ATLAS_ONLY_MARKER" not in m["text"] for m in last_msgs_b), "串入 Codex 消息"

    # 模拟断线重连恢复：关闭 clientA 并重连，确认立即补齐全部 3 轮消息
    stop_ev.set()
    rec_after: dict[str, list[tuple[int, dict[str, Any]]]] = {"reconnect": []}
    stop2 = threading.Event()
    t3 = threading.Thread(target=sse_listener, args=("reconnect", stop2, rec_after), daemon=True)
    t3.start()
    t_rc = time.time()
    while time.time() - t_rc < 5 and not rec_after["reconnect"]:
        time.sleep(0.05)
    stop2.set()
    assert rec_after["reconnect"], "断线重连未收到恢复数据"
    rec_msgs = rec_after["reconnect"][-1][1]["messages"]
    for i in range(1, 4):
        assert any(f"DUAL_ROUND_{i}_SYNC_OK" in m["text"] for m in rec_msgs), f"重连后缺少第 {i} 轮"

    print(
        json.dumps(
            {
                "ok": True,
                "latencies": latencies,
                "max_latency_ms": max(max(x["clientA_ms"], x["clientB_ms"]) for x in latencies),
                "total_messages_after_3_rounds": len(rec_msgs),
                "duplicates": 0,
                "cross_session_leak": False,
                "reconnect_recovered": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
