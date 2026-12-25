"""在独立临时目录和端口 (默认 18891) 启动同组长对话隔离服务。

仅用于本次 Messages 改版前后同数据截图与实时追加/跨端竞态验收，绝不触碰生产数据。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import uvicorn
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
from long_dialog_dataset import build_long_dialog_dataset
from ccdash.web.api import create_app


class AppendMessageRequest(BaseModel):
    provider: str
    session_id: str
    user_text: str
    assistant_text: str
    msg_tag: str


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18891)
    ap.add_argument("--dir", type=str, default="/tmp/ccdash_reader_qa_srv")
    ns = ap.parse_args()

    os.environ.setdefault("CCDASH_SSH_TARGET", "dev@192.168.3.101")

    base = Path(ns.dir)
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True, exist_ok=True)

    cfg, svc, paths = build_long_dialog_dataset(base)
    app = create_app(cfg, service=svc)

    @app.post("/__test/append")
    def test_append(req: AppendMessageRequest) -> dict[str, Any]:
        key = f"{req.provider}:{req.session_id}"
        target = paths.get(key)
        if not target or not target.is_file():
            return {"ok": False, "error": f"unknown target {key}"}
        now_ms = int(time.time() * 1000)
        rows: list[dict[str, Any]] = []
        if req.provider == "claude":
            if req.user_text:
                rows.append(
                    {
                        "type": "user",
                        "uuid": f"{req.msg_tag}-u",
                        "sessionId": req.session_id,
                        "cwd": "/workspace/Atlas",
                        "gitBranch": "release/v1.4",
                        "timestamp": now_ms,
                        "message": {"role": "user", "content": req.user_text},
                    }
                )
            rows.append(
                {
                    "type": "assistant",
                    "uuid": f"{req.msg_tag}-a",
                    "sessionId": req.session_id,
                    "cwd": "/workspace/Atlas",
                    "timestamp": now_ms + 50,
                    "message": {
                        "id": f"{req.msg_tag}-m",
                        "model": "claude-sonnet-4",
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": req.assistant_text}],
                        "usage": {
                            "input_tokens": 500,
                            "output_tokens": 120,
                            "cache_read_input_tokens": 200,
                            "cache_creation_input_tokens": 0,
                        },
                    },
                }
            )
        else:
            if req.user_text:
                rows.append(
                    {
                        "timestamp": now_ms,
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "id": f"{req.msg_tag}-u",
                            "content": [{"type": "input_text", "text": req.user_text}],
                        },
                    }
                )
            rows.append(
                {
                    "timestamp": now_ms + 50,
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "id": f"{req.msg_tag}-a",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": req.assistant_text}],
                    },
                }
            )
            rows.append(
                {
                    "timestamp": now_ms + 60,
                    "type": "event_msg",
                    "payload": {"type": "task_complete", "turn_id": f"{req.msg_tag}-t", "last_agent_message": req.assistant_text[:80]},
                }
            )

        with target.open("a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        write_done_ms = int(time.time() * 1000)
        return {"ok": True, "written_at_ms": write_done_ms, "key": key, "msg_tag": req.msg_tag}

    uvicorn.run(app, host="127.0.0.1", port=ns.port, log_level="warning")


if __name__ == "__main__":
    main()
