"""SQLite 本地持久化存储（WAL 模式、事务安全、单调已读水位、增量索引状态）。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from .models import ReadState, TokenEvent


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS read_states (
    provider TEXT NOT NULL,
    session_id TEXT NOT NULL,
    read_message_id TEXT,
    read_timestamp_ms INTEGER NOT NULL DEFAULT 0,
    read_ordinal INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    updated_by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (provider, session_id)
);

CREATE TABLE IF NOT EXISTS file_index_state (
    source_path TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    session_id TEXT NOT NULL,
    inode INTEGER NOT NULL DEFAULT 0,
    file_size INTEGER NOT NULL DEFAULT 0,
    byte_offset INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    line_count INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS token_events (
    provider TEXT NOT NULL,
    session_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    model TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    context_tokens INTEGER,
    context_window INTEGER,
    project_key TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (provider, session_id, event_id)
);

CREATE INDEX IF NOT EXISTS idx_token_events_ts ON token_events(timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_token_events_project ON token_events(project_key, timestamp_ms);

CREATE TABLE IF NOT EXISTS session_cache (
    provider TEXT NOT NULL,
    session_id TEXT NOT NULL,
    project_key TEXT NOT NULL,
    cwd TEXT NOT NULL,
    source_path TEXT,
    git_branch TEXT,
    title TEXT NOT NULL DEFAULT '',
    latest_summary TEXT NOT NULL DEFAULT '',
    model TEXT,
    created_at_ms INTEGER NOT NULL DEFAULT 0,
    last_activity_ms INTEGER NOT NULL DEFAULT 0,
    latest_completed_msg_id TEXT,
    latest_completed_msg_ts_ms INTEGER NOT NULL DEFAULT 0,
    latest_completed_msg_ordinal INTEGER NOT NULL DEFAULT 0,
    latest_real_user_ts_ms INTEGER NOT NULL DEFAULT 0,
    message_count INTEGER NOT NULL DEFAULT 0,
    stats_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (provider, session_id)
);

CREATE TABLE IF NOT EXISTS message_dispatches (
    dispatch_id TEXT PRIMARY KEY,
    client_request_id TEXT NOT NULL UNIQUE,
    provider TEXT NOT NULL,
    session_id TEXT NOT NULL,
    text_preview TEXT NOT NULL DEFAULT '',
    text_hash TEXT NOT NULL DEFAULT '',
    normalized_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    status_detail TEXT NOT NULL DEFAULT '',
    target_socket TEXT,
    target_pane TEXT,
    target_pid INTEGER,
    target_proc_start TEXT,
    pre_user_ordinal INTEGER NOT NULL DEFAULT 0,
    pre_asst_ordinal INTEGER NOT NULL DEFAULT 0,
    confirmed_user_msg_id TEXT,
    confirmed_user_ordinal INTEGER NOT NULL DEFAULT 0,
    completed_asst_msg_id TEXT,
    created_at_ms INTEGER NOT NULL DEFAULT 0,
    delivered_at_ms INTEGER NOT NULL DEFAULT 0,
    confirmed_at_ms INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_dispatches_session ON message_dispatches(provider, session_id, created_at_ms DESC);

CREATE TABLE IF NOT EXISTS folders (
    folder_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    collapsed INTEGER NOT NULL DEFAULT 0,
    created_at_ms INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS session_preferences (
    provider TEXT NOT NULL,
    session_id TEXT NOT NULL,
    custom_title TEXT NOT NULL DEFAULT '',
    folder_id TEXT,
    trashed_at_ms INTEGER NOT NULL DEFAULT 0,
    updated_at_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, session_id)
);
"""


class CCDashDB:
    """线程安全、多进程并发安全的 SQLite 存储层。"""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        conn = self._get_conn()
        conn.executescript(SCHEMA_SQL)
        # 兼容已有旧表结构：幂等补齐 trashed_at_ms 列
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(session_preferences)").fetchall()}
        if "trashed_at_ms" not in cols:
            conn.execute("ALTER TABLE session_preferences ADD COLUMN trashed_at_ms INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._get_conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    # ── ReadState (单调递增，防止并发/旧写入覆盖新位置) ──────────────────────

    def get_read_state(self, provider: str, session_id: str) -> Optional[ReadState]:
        row = self._get_conn().execute(
            "SELECT * FROM read_states WHERE provider=? AND session_id=?",
            (provider, session_id),
        ).fetchone()
        if not row:
            return None
        return ReadState(
            provider=row["provider"],
            session_id=row["session_id"],
            read_message_id=row["read_message_id"],
            read_timestamp_ms=row["read_timestamp_ms"],
            read_ordinal=row["read_ordinal"],
            updated_at_ms=row["updated_at_ms"],
            updated_by=row["updated_by"],
        )

    def get_all_read_states(self) -> dict[tuple[str, str], ReadState]:
        rows = self._get_conn().execute("SELECT * FROM read_states").fetchall()
        out: dict[tuple[str, str], ReadState] = {}
        for row in rows:
            out[(row["provider"], row["session_id"])] = ReadState(
                provider=row["provider"],
                session_id=row["session_id"],
                read_message_id=row["read_message_id"],
                read_timestamp_ms=row["read_timestamp_ms"],
                read_ordinal=row["read_ordinal"],
                updated_at_ms=row["updated_at_ms"],
                updated_by=row["updated_by"],
            )
        return out

    def advance_read_state(
        self,
        provider: str,
        session_id: str,
        *,
        message_id: Optional[str],
        timestamp_ms: int,
        ordinal: int,
        updated_by: str,
    ) -> ReadState:
        """原子、单调推进已读水位；若新位置不高于已存位置则保持不变。"""
        now_ms = int(time.time() * 1000)
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM read_states WHERE provider=? AND session_id=?",
                (provider, session_id),
            ).fetchone()
            if row is not None:
                cur_ts = int(row["read_timestamp_ms"])
                cur_ord = int(row["read_ordinal"])
                # 严格单调比较：(timestamp_ms, ordinal) 仅前进不回退
                if (timestamp_ms, ordinal) <= (cur_ts, cur_ord):
                    return ReadState(
                        provider=row["provider"],
                        session_id=row["session_id"],
                        read_message_id=row["read_message_id"],
                        read_timestamp_ms=cur_ts,
                        read_ordinal=cur_ord,
                        updated_at_ms=int(row["updated_at_ms"]),
                        updated_by=row["updated_by"],
                    )
            conn.execute(
                """
                INSERT INTO read_states (
                    provider, session_id, read_message_id,
                    read_timestamp_ms, read_ordinal, updated_at_ms, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, session_id) DO UPDATE SET
                    read_message_id=excluded.read_message_id,
                    read_timestamp_ms=excluded.read_timestamp_ms,
                    read_ordinal=excluded.read_ordinal,
                    updated_at_ms=excluded.updated_at_ms,
                    updated_by=excluded.updated_by
                """,
                (provider, session_id, message_id, timestamp_ms, ordinal, now_ms, updated_by),
            )
        return ReadState(
            provider=provider,
            session_id=session_id,
            read_message_id=message_id,
            read_timestamp_ms=timestamp_ms,
            read_ordinal=ordinal,
            updated_at_ms=now_ms,
            updated_by=updated_by,
        )

    # ── File index state (增量偏移) ──────────────────────────────────────────

    def get_file_state(self, source_path: str) -> Optional[dict[str, Any]]:
        row = self._get_conn().execute(
            "SELECT * FROM file_index_state WHERE source_path=?",
            (source_path,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except Exception:
            d["meta"] = {}
        return d

    def get_all_file_states(self, provider: str) -> dict[str, dict[str, Any]]:
        """批量加载指定 Provider 的全部增量文件索引状态，消除 N+1 查询瓶颈。"""
        rows = self._get_conn().execute(
            "SELECT * FROM file_index_state WHERE provider=?",
            (provider,),
        ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            d = dict(row)
            try:
                d["meta"] = json.loads(d.pop("meta_json") or "{}")
            except Exception:
                d["meta"] = {}
            out[d["source_path"]] = d
        return out

    def upsert_file_state(
        self,
        *,
        source_path: str,
        provider: str,
        session_id: str,
        inode: int,
        file_size: int,
        byte_offset: int,
        mtime_ns: int,
        line_count: int,
        meta: dict[str, Any],
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO file_index_state (
                    source_path, provider, session_id, inode, file_size,
                    byte_offset, mtime_ns, line_count, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_path) DO UPDATE SET
                    provider=excluded.provider,
                    session_id=excluded.session_id,
                    inode=excluded.inode,
                    file_size=excluded.file_size,
                    byte_offset=excluded.byte_offset,
                    mtime_ns=excluded.mtime_ns,
                    line_count=excluded.line_count,
                    meta_json=excluded.meta_json
                """,
                (
                    source_path,
                    provider,
                    session_id,
                    inode,
                    file_size,
                    byte_offset,
                    mtime_ns,
                    line_count,
                    json.dumps(meta, ensure_ascii=False),
                ),
            )

    # ── Token events (幂等去重写入) ──────────────────────────────────────────

    def upsert_token_events(self, events: list[TokenEvent]) -> None:
        if not events:
            return
        with self.transaction() as conn:
            conn.executemany(
                """
                INSERT INTO token_events (
                    provider, session_id, event_id, timestamp_ms, model,
                    input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                    reasoning_tokens, total_tokens, context_tokens, context_window, project_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, session_id, event_id) DO UPDATE SET
                    timestamp_ms=excluded.timestamp_ms,
                    model=COALESCE(excluded.model, token_events.model),
                    input_tokens=MAX(token_events.input_tokens, excluded.input_tokens),
                    output_tokens=MAX(token_events.output_tokens, excluded.output_tokens),
                    cache_read_tokens=MAX(token_events.cache_read_tokens, excluded.cache_read_tokens),
                    cache_write_tokens=MAX(token_events.cache_write_tokens, excluded.cache_write_tokens),
                    reasoning_tokens=MAX(token_events.reasoning_tokens, excluded.reasoning_tokens),
                    total_tokens=MAX(token_events.total_tokens, excluded.total_tokens),
                    context_tokens=COALESCE(excluded.context_tokens, token_events.context_tokens),
                    context_window=COALESCE(excluded.context_window, token_events.context_window),
                    project_key=CASE WHEN excluded.project_key != '' THEN excluded.project_key ELSE token_events.project_key END
                """,
                [
                    (
                        e.provider,
                        e.session_id,
                        e.event_id,
                        e.timestamp_ms,
                        e.model,
                        e.input_tokens,
                        e.output_tokens,
                        e.cache_read_tokens,
                        e.cache_write_tokens,
                        e.reasoning_tokens,
                        e.total_tokens,
                        e.context_tokens,
                        e.context_window,
                        e.project_key,
                    )
                    for e in events
                ],
            )

    def delete_session_token_events(self, provider: str, session_id: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "DELETE FROM token_events WHERE provider=? AND session_id=?",
                (provider, session_id),
            )

    def token_events_signature(self, since_ms: int) -> tuple[int, int, int]:
        """O(log N) 索引统计签名 (count, max_ts, sum_total)，用于热路径跳过重复全量拉取 10K+ token_events。"""
        row = self._get_conn().execute(
            "SELECT COUNT(*), COALESCE(MAX(timestamp_ms), 0), COALESCE(SUM(total_tokens), 0) FROM token_events WHERE timestamp_ms >= ?",
            (since_ms,),
        ).fetchone()
        return (int(row[0]), int(row[1]), int(row[2])) if row else (0, 0, 0)

    def query_token_events(
        self,
        *,
        since_ms: Optional[int] = None,
        provider: Optional[str] = None,
        project_key: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM token_events WHERE 1=1"
        params: list[Any] = []
        if since_ms is not None:
            sql += " AND timestamp_ms >= ?"
            params.append(since_ms)
        if provider:
            sql += " AND provider = ?"
            params.append(provider)
        if project_key:
            sql += " AND project_key = ?"
            params.append(project_key)
        if session_id:
            sql += " AND session_id = ?"
            params.append(session_id)
        sql += " ORDER BY timestamp_ms ASC"
        return [dict(r) for r in self._get_conn().execute(sql, params).fetchall()]

    # ── Session cache ────────────────────────────────────────────────────────

    def upsert_session_cache(self, row: dict[str, Any]) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO session_cache (
                    provider, session_id, project_key, cwd, source_path, git_branch,
                    title, latest_summary, model, created_at_ms, last_activity_ms,
                    latest_completed_msg_id, latest_completed_msg_ts_ms,
                    latest_completed_msg_ordinal, latest_real_user_ts_ms,
                    message_count, stats_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, session_id) DO UPDATE SET
                    project_key=excluded.project_key,
                    cwd=excluded.cwd,
                    source_path=COALESCE(excluded.source_path, session_cache.source_path),
                    git_branch=COALESCE(excluded.git_branch, session_cache.git_branch),
                    title=CASE WHEN excluded.title != '' THEN excluded.title ELSE session_cache.title END,
                    latest_summary=CASE WHEN excluded.latest_summary != '' THEN excluded.latest_summary ELSE session_cache.latest_summary END,
                    model=COALESCE(excluded.model, session_cache.model),
                    created_at_ms=CASE WHEN session_cache.created_at_ms > 0 AND excluded.created_at_ms > 0 THEN MIN(session_cache.created_at_ms, excluded.created_at_ms) ELSE MAX(session_cache.created_at_ms, excluded.created_at_ms) END,
                    last_activity_ms=MAX(session_cache.last_activity_ms, excluded.last_activity_ms),
                    latest_completed_msg_id=COALESCE(excluded.latest_completed_msg_id, session_cache.latest_completed_msg_id),
                    latest_completed_msg_ts_ms=MAX(session_cache.latest_completed_msg_ts_ms, excluded.latest_completed_msg_ts_ms),
                    latest_completed_msg_ordinal=MAX(session_cache.latest_completed_msg_ordinal, excluded.latest_completed_msg_ordinal),
                    latest_real_user_ts_ms=MAX(session_cache.latest_real_user_ts_ms, excluded.latest_real_user_ts_ms),
                    message_count=MAX(session_cache.message_count, excluded.message_count),
                    stats_json=excluded.stats_json
                """,
                (
                    row["provider"],
                    row["session_id"],
                    row["project_key"],
                    row["cwd"],
                    row.get("source_path"),
                    row.get("git_branch"),
                    row.get("title", ""),
                    row.get("latest_summary", ""),
                    row.get("model"),
                    int(row.get("created_at_ms", 0)),
                    int(row.get("last_activity_ms", 0)),
                    row.get("latest_completed_msg_id"),
                    int(row.get("latest_completed_msg_ts_ms", 0)),
                    int(row.get("latest_completed_msg_ordinal", 0)),
                    int(row.get("latest_real_user_ts_ms", 0)),
                    int(row.get("message_count", 0)),
                    json.dumps(row.get("stats", {}), ensure_ascii=False),
                ),
            )

    def get_all_session_cache(self) -> list[dict[str, Any]]:
        rows = self._get_conn().execute("SELECT * FROM session_cache").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["stats"] = json.loads(d.pop("stats_json") or "{}")
            except Exception:
                d["stats"] = {}
            out.append(d)
        return out

    # ── Message Dispatches (Web 双向通信回执与幂等防重) ──────────────────────

    def get_dispatch_by_client_request_id(self, client_request_id: str) -> Optional[dict[str, Any]]:
        row = self._get_conn().execute(
            "SELECT * FROM message_dispatches WHERE client_request_id=?",
            (client_request_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_dispatch(self, dispatch_id: str) -> Optional[dict[str, Any]]:
        row = self._get_conn().execute(
            "SELECT * FROM message_dispatches WHERE dispatch_id=?",
            (dispatch_id,),
        ).fetchone()
        return dict(row) if row else None

    def list_session_dispatches(self, provider: str, session_id: str, limit: int = 12) -> list[dict[str, Any]]:
        rows = self._get_conn().execute(
            """
            SELECT * FROM message_dispatches
            WHERE provider=? AND session_id=?
            ORDER BY created_at_ms DESC
            LIMIT ?
            """,
            (provider, session_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def has_inflight_dispatch(self, provider: str, session_id: str) -> Optional[dict[str, Any]]:
        row = self._get_conn().execute(
            """
            SELECT * FROM message_dispatches
            WHERE provider=? AND session_id=? AND status IN ('submitting', 'delivered')
            ORDER BY created_at_ms DESC
            LIMIT 1
            """,
            (provider, session_id),
        ).fetchone()
        return dict(row) if row else None

    def insert_dispatch(self, rec: dict[str, Any]) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO message_dispatches (
                    dispatch_id, client_request_id, provider, session_id,
                    text_preview, text_hash, normalized_text,
                    status, status_detail,
                    target_socket, target_pane, target_pid, target_proc_start,
                    pre_user_ordinal, pre_asst_ordinal,
                    confirmed_user_msg_id, confirmed_user_ordinal, completed_asst_msg_id,
                    created_at_ms, delivered_at_ms, confirmed_at_ms, updated_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["dispatch_id"],
                    rec["client_request_id"],
                    rec["provider"],
                    rec["session_id"],
                    rec.get("text_preview", ""),
                    rec.get("text_hash", ""),
                    rec.get("normalized_text", ""),
                    rec["status"],
                    rec.get("status_detail", ""),
                    rec.get("target_socket"),
                    rec.get("target_pane"),
                    rec.get("target_pid"),
                    rec.get("target_proc_start"),
                    int(rec.get("pre_user_ordinal", 0)),
                    int(rec.get("pre_asst_ordinal", 0)),
                    rec.get("confirmed_user_msg_id"),
                    int(rec.get("confirmed_user_ordinal", 0)),
                    rec.get("completed_asst_msg_id"),
                    int(rec.get("created_at_ms", 0)),
                    int(rec.get("delivered_at_ms", 0)),
                    int(rec.get("confirmed_at_ms", 0)),
                    int(rec.get("updated_at_ms", 0)),
                ),
            )

    def update_dispatch(self, dispatch_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        if not fields:
            return self.get_dispatch(dispatch_id)
        allowed = {
            "status",
            "status_detail",
            "confirmed_user_msg_id",
            "confirmed_user_ordinal",
            "completed_asst_msg_id",
            "delivered_at_ms",
            "confirmed_at_ms",
            "updated_at_ms",
        }
        cols = [k for k in fields if k in allowed]
        if not cols:
            return self.get_dispatch(dispatch_id)
        sets = ", ".join(f"{c}=?" for c in cols)
        vals = [fields[c] for c in cols] + [dispatch_id]
        with self.transaction() as conn:
            conn.execute(f"UPDATE message_dispatches SET {sets} WHERE dispatch_id=?", vals)
        return self.get_dispatch(dispatch_id)

    # ── Folders & Session Preferences (文件夹分组与对话重命名) ────────────────

    def list_folders(self) -> list[dict[str, Any]]:
        rows = self._get_conn().execute(
            "SELECT * FROM folders ORDER BY sort_order ASC, created_at_ms ASC"
        ).fetchall()
        return [
            {
                "folder_id": r["folder_id"],
                "name": r["name"],
                "sort_order": int(r["sort_order"]),
                "collapsed": bool(r["collapsed"]),
                "created_at_ms": int(r["created_at_ms"]),
                "updated_at_ms": int(r["updated_at_ms"]),
            }
            for r in rows
        ]

    def get_folder(self, folder_id: str) -> Optional[dict[str, Any]]:
        row = self._get_conn().execute(
            "SELECT * FROM folders WHERE folder_id=?", (folder_id,)
        ).fetchone()
        if not row:
            return None
        return {
            "folder_id": row["folder_id"],
            "name": row["name"],
            "sort_order": int(row["sort_order"]),
            "collapsed": bool(row["collapsed"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def create_folder(self, name: str) -> dict[str, Any]:
        clean_name = (name or "").strip()[:64] or "新建文件夹"
        now_ms = int(time.time() * 1000)
        folder_id = f"fld-{uuid.uuid4().hex[:12]}"
        with self.transaction() as conn:
            max_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM folders").fetchone()
            next_order = (int(max_row[0]) if max_row else 0) + 10
            conn.execute(
                """
                INSERT INTO folders (folder_id, name, sort_order, collapsed, created_at_ms, updated_at_ms)
                VALUES (?, ?, ?, 0, ?, ?)
                """,
                (folder_id, clean_name, next_order, now_ms, now_ms),
            )
        return {
            "folder_id": folder_id,
            "name": clean_name,
            "sort_order": next_order,
            "collapsed": False,
            "created_at_ms": now_ms,
            "updated_at_ms": now_ms,
        }

    def update_folder(
        self,
        folder_id: str,
        *,
        name: Optional[str] = None,
        collapsed: Optional[bool] = None,
        sort_order: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        updates: list[str] = []
        vals: list[Any] = []
        if name is not None:
            clean = name.strip()[:64]
            if clean:
                updates.append("name=?")
                vals.append(clean)
        if collapsed is not None:
            updates.append("collapsed=?")
            vals.append(1 if collapsed else 0)
        if sort_order is not None:
            updates.append("sort_order=?")
            vals.append(int(sort_order))
        if not updates:
            return self.get_folder(folder_id)
        updates.append("updated_at_ms=?")
        vals.append(int(time.time() * 1000))
        vals.append(folder_id)
        with self.transaction() as conn:
            conn.execute(f"UPDATE folders SET {', '.join(updates)} WHERE folder_id=?", vals)
        return self.get_folder(folder_id)

    def delete_folder(self, folder_id: str) -> bool:
        now_ms = int(time.time() * 1000)
        with self.transaction() as conn:
            conn.execute(
                "UPDATE session_preferences SET folder_id=NULL, updated_at_ms=? WHERE folder_id=?",
                (now_ms, folder_id),
            )
            cur = conn.execute("DELETE FROM folders WHERE folder_id=?", (folder_id,))
            return cur.rowcount > 0

    def get_all_session_preferences(self) -> dict[tuple[str, str], dict[str, Any]]:
        rows = self._get_conn().execute("SELECT * FROM session_preferences").fetchall()
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            out[(r["provider"], r["session_id"])] = {
                "custom_title": r["custom_title"] or "",
                "folder_id": r["folder_id"] or None,
                "trashed_at_ms": int(r["trashed_at_ms"] or 0),
                "updated_at_ms": int(r["updated_at_ms"]),
            }
        return out

    def upsert_session_preference(
        self,
        provider: str,
        session_id: str,
        *,
        custom_title: Any = ...,
        folder_id: Any = ...,
        trashed_at_ms: Any = ...,
    ) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT custom_title, folder_id, trashed_at_ms FROM session_preferences WHERE provider=? AND session_id=?",
                (provider, session_id),
            ).fetchone()
            cur_title = (row["custom_title"] if row else "") or ""
            cur_folder = (row["folder_id"] if row else None) or None
            cur_trashed = int(row["trashed_at_ms"] or 0) if row else 0

            next_title = cur_title if custom_title is ... else (str(custom_title or "").strip()[:120])
            next_folder = cur_folder if folder_id is ... else ((str(folder_id).strip() or None) if folder_id else None)
            next_trashed = cur_trashed if trashed_at_ms is ... else max(0, int(trashed_at_ms or 0))

            conn.execute(
                """
                INSERT INTO session_preferences (provider, session_id, custom_title, folder_id, trashed_at_ms, updated_at_ms)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, session_id) DO UPDATE SET
                    custom_title=excluded.custom_title,
                    folder_id=excluded.folder_id,
                    trashed_at_ms=excluded.trashed_at_ms,
                    updated_at_ms=excluded.updated_at_ms
                """,
                (provider, session_id, next_title, next_folder, next_trashed, now_ms),
            )
        return {
            "provider": provider,
            "session_id": session_id,
            "custom_title": next_title,
            "folder_id": next_folder,
            "trashed_at_ms": next_trashed,
            "updated_at_ms": now_ms,
        }

    def purge_session_records(self, provider: str, session_id: str, source_path: Optional[str] = None) -> None:
        """彻底清理会话在 SQLite 中的状态记录（刻意保留 token_events 历史流量账单）。"""
        with self.transaction() as conn:
            conn.execute("DELETE FROM session_cache WHERE provider=? AND session_id=?", (provider, session_id))
            conn.execute("DELETE FROM read_states WHERE provider=? AND session_id=?", (provider, session_id))
            conn.execute("DELETE FROM message_dispatches WHERE provider=? AND session_id=?", (provider, session_id))
            conn.execute("DELETE FROM session_preferences WHERE provider=? AND session_id=?", (provider, session_id))
            if source_path:
                conn.execute("DELETE FROM file_index_state WHERE source_path=?", (source_path,))
            else:
                conn.execute("DELETE FROM file_index_state WHERE provider=? AND session_id=?", (provider, session_id))
