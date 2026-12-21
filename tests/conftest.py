"""pytest 公共夹具：构造完全隔离的临时 CCDash 环境，绝不触碰真实用户目录或运行中的 AI。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from ccdash.config import CCDashConfig
from ccdash.core.proc_scan import ProcInfo


@pytest.fixture
def isolated_config(tmp_path: Path) -> CCDashConfig:
    home = tmp_path / "home"
    data = tmp_path / "data"
    claude = home / ".claude"
    codex = home / ".codex"
    for d in (home, data, data / "managed", claude / "sessions", claude / "projects", codex / "sessions", codex / "thread-writer-locks"):
        d.mkdir(parents=True, exist_ok=True)
    return CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=claude,
        codex_dir=codex,
        tmux_socket=f"ccdash-unit-{int(time.time() * 1000) % 100000}",
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=18999,
        refresh_interval_ms=500,
        message_poll_ms=200,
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


def make_codex_sqlite_fixtures(codex_dir: Path, threads: list[dict[str, Any]], items: list[dict[str, Any]] | None = None) -> None:
    state_db = codex_dir / "state_5.sqlite"
    con = sqlite3.connect(str(state_db))
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS threads (
            id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER,
            created_at_ms INTEGER, updated_at_ms INTEGER, cwd TEXT, title TEXT,
            preview TEXT, first_user_message TEXT, tokens_used INTEGER, git_branch TEXT,
            model TEXT, archived INTEGER DEFAULT 0
        )
        """
    )
    for t in threads:
        con.execute(
            "INSERT OR REPLACE INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                t["id"],
                t.get("rollout_path", ""),
                t.get("created_at", 0),
                t.get("updated_at", 0),
                t.get("created_at_ms", 0),
                t.get("updated_at_ms", 0),
                t.get("cwd", "/tmp/proj"),
                t.get("title", ""),
                t.get("preview", ""),
                t.get("first_user_message", ""),
                t.get("tokens_used"),
                t.get("git_branch"),
                t.get("model"),
                t.get("archived", 0),
            ),
        )
    con.commit()
    con.close()

    if items is not None:
        hist_db = codex_dir / "thread_history_1.sqlite"
        con2 = sqlite3.connect(str(hist_db))
        con2.execute(
            """
            CREATE TABLE IF NOT EXISTS thread_items (
                thread_id TEXT, turn_id TEXT, item_id TEXT, rollout_ordinal INTEGER,
                created_at_ms INTEGER, item_json TEXT, item_type TEXT
            )
            """
        )
        for it in items:
            con2.execute(
                "INSERT INTO thread_items VALUES (?,?,?,?,?,?,?)",
                (
                    it["thread_id"],
                    it.get("turn_id", "t1"),
                    it["item_id"],
                    it["ordinal"],
                    it["created_at_ms"],
                    json.dumps(it["item_json"], ensure_ascii=False),
                    it["item_type"],
                ),
            )
        con2.commit()
        con2.close()


class DummyTmux:
    """可编程的单元测试用假 tmux 控制器。"""

    def __init__(self, socket: str = "ccdash", panes=None, clients=None):
        self.socket = socket
        self.desk_session = "ccdash-desk"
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
