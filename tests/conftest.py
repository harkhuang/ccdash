"""pytest 公共夹具：构造完全隔离的临时 CCDash 环境，绝不触碰真实用户目录或运行中的 Claude。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from ccdash.config import CCDashConfig


@pytest.fixture
def isolated_config(tmp_path: Path) -> CCDashConfig:
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude = home / ".claude"
    for d in (home, data, claude / "sessions", claude / "projects"):
        d.mkdir(parents=True, exist_ok=True)
    return CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        claude_dir=claude,
        tmux_socket=f"ccdash-unit-{int(time.time() * 1000) % 100000}",
        web_host="127.0.0.1",
        web_port=18999,
    )


def write_jsonl(path: Path, records: list[dict[str, Any]], *, append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with path.open(mode, encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def make_claude_session_reg(
    claude_dir: Path,
    *,
    pid: int,
    proc_start: str,
    session_id: str,
    cwd: str,
    status: str = "idle",
    started_at_ms: int | None = None,
) -> Path:
    now_ms = started_at_ms or int(time.time() * 1000)
    p = claude_dir / "sessions" / f"{pid}.json"
    p.write_text(
        json.dumps(
            {
                "pid": pid,
                "procStart": proc_start,
                "sessionId": session_id,
                "cwd": cwd,
                "status": status,
                "startedAt": now_ms,
                "updatedAt": now_ms,
                "statusUpdatedAt": now_ms,
            }
        ),
        encoding="utf-8",
    )
    return p


class DummyTmux:
    """可编程的单元测试用假 tmux 控制器。"""

    def __init__(self, socket: str = "ccdash", panes=None, clients=None):
        self.socket = socket
        self._panes = panes or []
        self._clients = clients or {}

    def server_running(self) -> bool:
        return True

    def has_session(self, name: str):
        return (True, None)

    def list_panes(self):
        return list(self._panes)

    def list_clients(self):
        return dict(self._clients)

    def configure_server(self) -> None:
        pass
