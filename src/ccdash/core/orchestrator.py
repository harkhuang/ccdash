"""CCDash 任务编排与总控调度核心。

能力：
- 声明式任务图（JSON / 可选 YAML）与自然语言目标规划（调用原生 provider headless 拆解 DAG，先存草稿待确认）。
- 依赖 DAG 自动推进、优先级与并发上限、失败重试、人工审批门。
- 任务通过 ccdash 托管 tmux 会话执行：启动原生 claude/codex，tmux 缓冲粘贴注入提示词，可随时 [进入] 接管。
- 完成/失败通过助手回复中的显式标记 `CCDASH_TASK_DONE` / `CCDASH_TASK_FAIL: <原因>` 判定，也可人工 complete/fail。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

try:
    import fcntl
except Exception:  # pragma: no cover
    fcntl = None  # type: ignore

from ..models import Provider

TASK_ACTIVE_STATUSES = ("pending", "ready", "awaiting_approval", "running")
TASK_TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")
TASK_STATUSES = TASK_ACTIVE_STATUSES + TASK_TERMINAL_STATUSES
GRAPH_STATUSES = ("draft", "active", "paused", "completed", "failed", "cancelled")

_MARKER_RE = re.compile(r"CCDASH_TASK_(DONE|FAIL)\b[ \t]*[:：]?[ \t]*([^\n]*)")
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

DEFAULT_MAX_CONCURRENCY = 2
DEFAULT_TIMEOUT_S = 1800
PROMPT_READY_DELAY_MS = 600


def _now_ms(now_ts: Optional[float] = None) -> int:
    return int((now_ts if now_ts is not None else time.time()) * 1000)


def load_spec_file(path: Path) -> dict[str, Any]:
    """读取声明式任务图文件（.json 原生支持；.yaml/.yml 在安装 PyYAML 后支持）。"""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"任务图文件不存在: {p}")
    text = p.read_text(encoding="utf-8")
    suffix = p.suffix.lower()
    if suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore

            data = yaml.safe_load(text)
        except ImportError as exc:
            raise ValueError("读取 YAML 任务图需要 PyYAML；请使用 JSON 或安装 pyyaml") from exc
        except Exception as exc:
            raise ValueError(f"YAML 解析失败: {exc}") from exc
    else:
        try:
            data = json.loads(text)
        except Exception as exc:
            raise ValueError(f"JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("任务图顶层必须是对象")
    return data


def extract_marker(text: str) -> Optional[tuple[str, str]]:
    """从助手回复中提取最后一个完成/失败标记。返回 ('done', '') 或 ('fail', reason)。"""
    last: Optional[tuple[str, str]] = None
    for m in _MARKER_RE.finditer(text or ""):
        kind = "done" if m.group(1) == "DONE" else "fail"
        last = (kind, (m.group(2) or "").strip())
    return last


def clean_result_summary(text: str, limit: int = 4000) -> str:
    cleaned = _MARKER_RE.sub("", text or "").strip()
    if len(cleaned) > limit:
        cleaned = cleaned[-limit:]
    return cleaned


def normalize_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """校验并规范化任务图声明。"""
    if not isinstance(spec, dict):
        raise ValueError("任务图声明必须是 JSON/YAML 对象")
    raw_tasks = spec.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError("任务图必须包含非空 tasks 列表")

    graph_provider = str(spec.get("provider") or Provider.CLAUDE.value).strip().lower()
    if graph_provider not in ("claude", "codex"):
        raise ValueError(f"不支持的 provider: {graph_provider}")
    graph_cwd = str(spec.get("cwd") or os.getcwd())

    try:
        max_concurrency = int(spec.get("max_concurrency", DEFAULT_MAX_CONCURRENCY))
    except (TypeError, ValueError) as exc:
        raise ValueError("max_concurrency 必须是正整数") from exc
    if max_concurrency < 1:
        raise ValueError("max_concurrency 必须 >= 1")
    try:
        default_timeout_s = int(spec.get("default_timeout_s", DEFAULT_TIMEOUT_S))
    except (TypeError, ValueError) as exc:
        raise ValueError("default_timeout_s 必须是非负整数") from exc
    if default_timeout_s < 0:
        raise ValueError("default_timeout_s 必须 >= 0")

    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, raw in enumerate(raw_tasks):
        if not isinstance(raw, dict):
            raise ValueError(f"tasks[{idx}] 必须是对象")
        key = str(raw.get("key") or raw.get("id") or "").strip()
        if not key or not _KEY_RE.match(key):
            raise ValueError(f"tasks[{idx}] 的 key 非法（需为 1-64 位字母数字/_.-）: {key!r}")
        if key in seen:
            raise ValueError(f"任务 key 重复: {key}")
        seen.add(key)

        title = str(raw.get("title") or key).strip()
        prompt = str(raw.get("prompt") or raw.get("instruction") or raw.get("description") or "").strip()
        if not prompt:
            prompt = title
        provider = str(raw.get("provider") or graph_provider).strip().lower()
        if provider not in ("claude", "codex"):
            raise ValueError(f"任务 {key} 的 provider 不支持: {provider}")

        dep_raw = raw.get("depends_on") or raw.get("deps") or []
        if isinstance(dep_raw, str):
            dep_raw = [dep_raw]
        if not isinstance(dep_raw, list):
            raise ValueError(f"任务 {key} 的 depends_on 必须是数组")
        depends_on = [str(d).strip() for d in dep_raw if str(d).strip()]

        try:
            priority = int(raw.get("priority", 0))
            max_retries = int(raw.get("max_retries", 1))
            timeout_s = int(raw.get("timeout_s", default_timeout_s))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"任务 {key} 的 priority/max_retries/timeout_s 必须是整数") from exc
        if max_retries < 0 or timeout_s < 0:
            raise ValueError(f"任务 {key} 的 max_retries/timeout_s 不能为负")

        approval_required = bool(raw.get("approval", raw.get("requires_approval", False)))
        cwd = str(raw.get("cwd") or graph_cwd)
        tasks.append(
            {
                "task_key": key,
                "title": title,
                "prompt": prompt,
                "provider": provider,
                "cwd": cwd,
                "depends_on": depends_on,
                "priority": priority,
                "max_retries": max_retries,
                "approval_required": approval_required,
                "timeout_s": timeout_s,
                "order_index": idx,
            }
        )

    keys = {t["task_key"] for t in tasks}
    for t in tasks:
        for dep in t["depends_on"]:
            if dep == t["task_key"]:
                raise ValueError(f"任务 {t['task_key']} 不能依赖自身")
            if dep not in keys:
                raise ValueError(f"任务 {t['task_key']} 依赖不存在的任务: {dep}")

    # 环检测（Kahn）
    indeg = {t["task_key"]: len(set(t["depends_on"])) for t in tasks}
    children: dict[str, list[str]] = {k: [] for k in keys}
    for t in tasks:
        for dep in set(t["depends_on"]):
            children[dep].append(t["task_key"])
    queue = [k for k, d in indeg.items() if d == 0]
    visited = 0
    while queue:
        cur = queue.pop()
        visited += 1
        for ch in children[cur]:
            indeg[ch] -= 1
            if indeg[ch] == 0:
                queue.append(ch)
    if visited != len(tasks):
        raise ValueError("任务依赖存在环（cycle）")

    return {
        "id": str(spec.get("id") or "").strip() or None,
        "name": str(spec.get("name") or "task-graph").strip() or "task-graph",
        "goal": str(spec.get("goal") or "").strip(),
        "cwd": graph_cwd,
        "provider": graph_provider,
        "max_concurrency": max_concurrency,
        "default_timeout_s": default_timeout_s,
        "tasks": tasks,
    }


def build_planning_prompt(goal: str, cwd: str, provider: str) -> str:
    return f"""你是 CCDash 的任务编排规划器（总控 bot 的规划阶段）。
请把用户的开发目标拆解为可并发/有依赖关系的任务 DAG，只输出一个 JSON 对象，不要输出 markdown 代码块或解释文字。

JSON 格式：
{{
  "name": "简短英文/中文任务图名",
  "goal": "原始目标",
  "cwd": "{cwd}",
  "provider": "{provider}",
  "max_concurrency": 2,
  "default_timeout_s": 1800,
  "tasks": [
    {{
      "key": "short-kebab-key",
      "title": "任务标题",
      "prompt": "给执行 agent 的完整、自包含指令（包含上下文、修改范围、验收标准）",
      "provider": "claude 或 codex",
      "depends_on": ["前置任务 key"],
      "priority": 0,
      "max_retries": 1,
      "approval": false,
      "timeout_s": 1800
    }}
  ]
}}

规则：
- key 唯一，仅含字母数字、_ . -；depends_on 只能引用已存在的 key，不能成环。
- 每个 task 的 prompt 必须自包含（执行 agent 看不到其他任务的对话）。
- 需要人工审批才能开始的危险步骤设置 "approval": true。
- 不要把 CCDASH_TASK_DONE / CCDASH_TASK_FAIL 标记写进 prompt（调度器会自动追加）。
- 任务粒度适中（通常 3~10 个任务），能并行的任务不要串行依赖。
- 当前工作目录：{cwd}

用户目标：
{goal}
"""


class Orchestrator:
    """任务图持久化、调度 tick、人工控制与自然语言规划。"""

    def __init__(
        self,
        service: Any,
        *,
        launcher: Optional[Callable[[dict[str, Any], dict[str, Any]], tuple[str, str]]] = None,
        prompt_sender: Optional[Callable[[dict[str, Any], str], None]] = None,
        prompt_ready_delay_ms: int = PROMPT_READY_DELAY_MS,
    ):
        self.service = service
        self.db = service.db
        self.launcher = launcher
        self.prompt_sender = prompt_sender
        self.prompt_ready_delay_ms = prompt_ready_delay_ms
        self._tick_lock = threading.Lock()

    # ── 基础读写 ─────────────────────────────────────────────────────────────

    def _conn(self):
        return self.db._get_conn()

    def _event(self, graph_id: str, task_key: str, now_ms: int, kind: str, message: str = "", data: Optional[dict] = None) -> None:
        try:
            self._conn().execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, kind, message, json.dumps(data or {}, ensure_ascii=False)),
            )
        except Exception:
            pass

    def _task_from_row(self, row) -> dict[str, Any]:
        d = dict(row)
        d["depends_on"] = json.loads(d.pop("depends_on_json", "[]") or "[]")
        d["approval_required"] = bool(d.get("approval_required"))
        d["approved"] = bool(d.get("approved"))
        d["prompt_injected"] = bool(d.get("prompt_injected"))
        return d

    def _graph_from_row(self, row) -> dict[str, Any]:
        d = dict(row)
        cfg = json.loads(d.pop("config_json", "{}") or "{}")
        d.update(
            {
                "provider": cfg.get("provider", "claude"),
                "max_concurrency": int(cfg.get("max_concurrency", DEFAULT_MAX_CONCURRENCY)),
                "default_timeout_s": int(cfg.get("default_timeout_s", DEFAULT_TIMEOUT_S)),
                "config": cfg,
            }
        )
        return d

    def _load_tasks(self, graph_id: str) -> list[dict[str, Any]]:
        rows = self._conn().execute(
            "SELECT * FROM orch_tasks WHERE graph_id=? ORDER BY order_index ASC, task_key ASC",
            (graph_id,),
        ).fetchall()
        return [self._task_from_row(r) for r in rows]

    def _load_task(self, graph_id: str, task_key: str) -> Optional[dict[str, Any]]:
        row = self._conn().execute(
            "SELECT * FROM orch_tasks WHERE graph_id=? AND task_key=?",
            (graph_id, task_key),
        ).fetchone()
        return self._task_from_row(row) if row else None

    def _load_graph_row(self, graph_id: str):
        return self._conn().execute("SELECT * FROM orch_graphs WHERE id=?", (graph_id,)).fetchone()

    def _require_graph(self, graph_id: str) -> dict[str, Any]:
        row = self._load_graph_row(graph_id)
        if not row:
            raise ValueError(f"任务图不存在: {graph_id}")
        return self._graph_from_row(row)

    def _require_task(self, graph_id: str, task_key: str) -> dict[str, Any]:
        t = self._load_task(graph_id, task_key)
        if not t:
            raise ValueError(f"任务不存在: {graph_id}/{task_key}")
        return t

    # ── 图/任务创建与查询 ─────────────────────────────────────────────────────

    def create_graph(
        self,
        spec: dict[str, Any],
        *,
        activate: bool = False,
        graph_id: Optional[str] = None,
        now_ts: Optional[float] = None,
    ) -> dict[str, Any]:
        norm = normalize_spec(spec)
        now_ms = _now_ms(now_ts)
        gid = graph_id or norm.get("id") or f"g-{uuid.uuid4().hex[:10]}"
        if self._load_graph_row(gid) is not None:
            raise ValueError(f"任务图 ID 已存在: {gid}")
        status = "active" if activate else "draft"
        config = {
            "provider": norm["provider"],
            "max_concurrency": norm["max_concurrency"],
            "default_timeout_s": norm["default_timeout_s"],
        }
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO orch_graphs(id, name, goal, status, cwd, config_json, created_at_ms, updated_at_ms) VALUES (?,?,?,?,?,?,?,?)",
                (gid, norm["name"], norm["goal"], status, norm["cwd"], json.dumps(config, ensure_ascii=False), now_ms, now_ms),
            )
            for t in norm["tasks"]:
                conn.execute(
                    """INSERT INTO orch_tasks(
                        graph_id, task_key, title, prompt, provider, cwd, depends_on_json,
                        status, priority, max_retries, retry_count, approval_required, approved,
                        timeout_s, order_index, created_at_ms
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        gid, t["task_key"], t["title"], t["prompt"], t["provider"], t["cwd"],
                        json.dumps(t["depends_on"], ensure_ascii=False), "pending",
                        t["priority"], t["max_retries"], 0, int(t["approval_required"]), 0,
                        t["timeout_s"], t["order_index"], now_ms,
                    ),
                )
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (gid, "", now_ms, "graph_created", f"创建任务图（{len(norm['tasks'])} 个任务，状态 {status}）", "{}"),
            )
        return self.get_graph(gid)  # type: ignore[return-value]

    def get_graph(self, graph_id: str, *, events_limit: int = 200) -> Optional[dict[str, Any]]:
        row = self._load_graph_row(graph_id)
        if not row:
            return None
        g = self._graph_from_row(row)
        tasks = self._load_tasks(graph_id)
        ev_rows = self._conn().execute(
            "SELECT * FROM orch_events WHERE graph_id=? ORDER BY id DESC LIMIT ?",
            (graph_id, events_limit),
        ).fetchall()
        events = []
        for er in reversed(ev_rows):
            ev = dict(er)
            try:
                ev["data"] = json.loads(ev.pop("data_json", "{}") or "{}")
            except Exception:
                ev["data"] = {}
            events.append(ev)
        counts: dict[str, int] = {s: 0 for s in TASK_STATUSES}
        for t in tasks:
            counts[t["status"]] = counts.get(t["status"], 0) + 1
        g["tasks"] = tasks
        g["events"] = events
        g["counts"] = counts
        return g

    def list_graphs(self) -> list[dict[str, Any]]:
        rows = self._conn().execute("SELECT * FROM orch_graphs ORDER BY updated_at_ms DESC").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            g = self._graph_from_row(r)
            tasks = self._load_tasks(g["id"])
            counts: dict[str, int] = {s: 0 for s in TASK_STATUSES}
            for t in tasks:
                counts[t["status"]] = counts.get(t["status"], 0) + 1
            g["counts"] = counts
            g["task_total"] = len(tasks)
            out.append(g)
        return out

    # ── 人工控制操作 ─────────────────────────────────────────────────────────

    def _set_graph_status(self, graph_id: str, new_status: str, *, kind: str, message: str, now_ms: int) -> dict[str, Any]:
        self._require_graph(graph_id)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_graphs SET status=?, updated_at_ms=? WHERE id=?",
                (new_status, now_ms, graph_id),
            )
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, "", now_ms, kind, message, "{}"),
            )
        return self.get_graph(graph_id)  # type: ignore[return-value]

    def activate_graph(self, graph_id: str, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        g = self._require_graph(graph_id)
        if g["status"] not in ("draft", "paused"):
            raise ValueError(f"当前状态 {g['status']} 不能激活")
        return self._set_graph_status(graph_id, "active", kind="graph_activated", message="任务图已激活，开始调度", now_ms=_now_ms(now_ts))

    def pause_graph(self, graph_id: str, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        g = self._require_graph(graph_id)
        if g["status"] != "active":
            raise ValueError(f"当前状态 {g['status']} 不能暂停")
        return self._set_graph_status(graph_id, "paused", kind="graph_paused", message="任务图已暂停（不再派发新任务）", now_ms=_now_ms(now_ts))

    def resume_graph(self, graph_id: str, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        g = self._require_graph(graph_id)
        if g["status"] != "paused":
            raise ValueError(f"当前状态 {g['status']} 不能恢复")
        return self._set_graph_status(graph_id, "active", kind="graph_resumed", message="任务图已恢复调度", now_ms=_now_ms(now_ts))

    def _kill_tmux_session(self, tmux_session: Optional[str]) -> None:
        if not tmux_session:
            return
        tmux = getattr(self.service, "tmux", None)
        if tmux is not None and hasattr(tmux, "run"):
            try:
                tmux.run(["kill-session", "-t", f"={tmux_session}"])
            except Exception:
                pass

    def cancel_graph(self, graph_id: str, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        g = self._require_graph(graph_id)
        if g["status"] in ("completed", "failed", "cancelled"):
            raise ValueError(f"当前状态 {g['status']} 不能取消")
        now_ms = _now_ms(now_ts)
        tasks = self._load_tasks(graph_id)
        with self.db.transaction() as conn:
            for t in tasks:
                if t["status"] not in TASK_TERMINAL_STATUSES:
                    conn.execute(
                        "UPDATE orch_tasks SET status='cancelled', completed_at_ms=?, last_error='任务图被人工取消' WHERE graph_id=? AND task_key=?",
                        (now_ms, graph_id, t["task_key"]),
                    )
                    conn.execute(
                        "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                        (graph_id, t["task_key"], now_ms, "task_cancelled", "任务图取消", "{}"),
                    )
            conn.execute(
                "UPDATE orch_graphs SET status='cancelled', updated_at_ms=? WHERE id=?",
                (now_ms, graph_id),
            )
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, "", now_ms, "graph_cancelled", "任务图被人工取消", "{}"),
            )
        for t in tasks:
            if t["status"] == "running":
                self._kill_tmux_session(t.get("tmux_session"))
        return self.get_graph(graph_id)  # type: ignore[return-value]

    def approve_task(self, graph_id: str, task_key: str, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        t = self._require_task(graph_id, task_key)
        if t["status"] != "awaiting_approval":
            raise ValueError(f"任务 {task_key} 当前状态 {t['status']} 无需审批")
        now_ms = _now_ms(now_ts)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_tasks SET approved=1, status='ready' WHERE graph_id=? AND task_key=?",
                (graph_id, task_key),
            )
            conn.execute(
                "UPDATE orch_graphs SET updated_at_ms=? WHERE id=?",
                (now_ms, graph_id),
            )
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "task_approved", "人工审批通过，进入就绪队列", "{}"),
            )
        return self._require_task(graph_id, task_key)

    def reject_task(self, graph_id: str, task_key: str, *, reason: str = "", now_ts: Optional[float] = None) -> dict[str, Any]:
        t = self._require_task(graph_id, task_key)
        if t["status"] not in ("awaiting_approval", "pending", "ready"):
            raise ValueError(f"任务 {task_key} 当前状态 {t['status']} 不能拒绝")
        now_ms = _now_ms(now_ts)
        msg = reason or "人工审批拒绝"
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_tasks SET status='cancelled', completed_at_ms=?, last_error=? WHERE graph_id=? AND task_key=?",
                (now_ms, msg, graph_id, task_key),
            )
            conn.execute("UPDATE orch_graphs SET updated_at_ms=? WHERE id=?", (now_ms, graph_id))
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "task_rejected", msg, "{}"),
            )
        return self._require_task(graph_id, task_key)

    def retry_task(self, graph_id: str, task_key: str, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        t = self._require_task(graph_id, task_key)
        if t["status"] not in ("failed", "cancelled"):
            raise ValueError(f"任务 {task_key} 当前状态 {t['status']} 不能重试")
        now_ms = _now_ms(now_ts)
        if t.get("tmux_session"):
            self._kill_tmux_session(t.get("tmux_session"))
        with self.db.transaction() as conn:
            conn.execute(
                """UPDATE orch_tasks SET status='ready', retry_count=0, last_error='', result_summary='',
                   tmux_session=NULL, tmux_pane=NULL, tmux_socket=NULL, assigned_session_id=NULL,
                   assigned_provider=NULL, dispatch_started_at_ms=NULL, prompt_injected=0,
                   started_at_ms=NULL, completed_at_ms=NULL
                   WHERE graph_id=? AND task_key=?""",
                (graph_id, task_key),
            )
            conn.execute(
                "UPDATE orch_graphs SET status=CASE WHEN status='failed' THEN 'active' ELSE status END, updated_at_ms=? WHERE id=?",
                (now_ms, graph_id),
            )
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "task_manual_retry", "人工重试任务", "{}"),
            )
        return self._require_task(graph_id, task_key)

    def complete_task(self, graph_id: str, task_key: str, *, result: str = "", now_ts: Optional[float] = None) -> dict[str, Any]:
        t = self._require_task(graph_id, task_key)
        if t["status"] in ("succeeded", "cancelled"):
            raise ValueError(f"任务 {task_key} 当前状态 {t['status']} 不能标记完成")
        now_ms = _now_ms(now_ts)
        if t["status"] == "running":
            self._kill_tmux_session(t.get("tmux_session"))
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_tasks SET status='succeeded', result_summary=?, last_error='', completed_at_ms=? WHERE graph_id=? AND task_key=?",
                (result, now_ms, graph_id, task_key),
            )
            conn.execute("UPDATE orch_graphs SET updated_at_ms=? WHERE id=?", (now_ms, graph_id))
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "task_manual_complete", "人工标记任务完成", "{}"),
            )
        return self._require_task(graph_id, task_key)

    def fail_task(self, graph_id: str, task_key: str, *, reason: str = "", now_ts: Optional[float] = None) -> dict[str, Any]:
        t = self._require_task(graph_id, task_key)
        if t["status"] in ("succeeded", "failed", "cancelled"):
            raise ValueError(f"任务 {task_key} 当前状态 {t['status']} 不能标记失败")
        now_ms = _now_ms(now_ts)
        msg = reason or "人工标记失败"
        if t["status"] == "running":
            self._kill_tmux_session(t.get("tmux_session"))
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_tasks SET status='failed', last_error=?, completed_at_ms=? WHERE graph_id=? AND task_key=?",
                (msg, now_ms, graph_id, task_key),
            )
            conn.execute("UPDATE orch_graphs SET updated_at_ms=? WHERE id=?", (now_ms, graph_id))
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "task_manual_fail", msg, "{}"),
            )
        return self._require_task(graph_id, task_key)

    # ── 调度 tick ────────────────────────────────────────────────────────────

    def set_task_priority(self, graph_id: str, task_key: str, priority: int, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        t = self._require_task(graph_id, task_key)
        if t["status"] in TASK_TERMINAL_STATUSES:
            raise ValueError(f"任务 {task_key} 已终态，不能调整优先级")
        now_ms = _now_ms(now_ts)
        prio = int(priority)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_tasks SET priority=? WHERE graph_id=? AND task_key=?",
                (prio, graph_id, task_key),
            )
            conn.execute("UPDATE orch_graphs SET updated_at_ms=? WHERE id=?", (now_ms, graph_id))
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "task_priority_changed", f"优先级调整为 {prio}", json.dumps({"priority": prio})),
            )
        return self._require_task(graph_id, task_key)

    def update_task_prompt(self, graph_id: str, task_key: str, prompt: str, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        t = self._require_task(graph_id, task_key)
        if t["status"] not in ("pending", "ready", "awaiting_approval"):
            raise ValueError(f"任务 {task_key} 当前状态 {t['status']} 不能修改提示词（运行中请用补充指令）")
        new_prompt = (prompt or "").strip()
        if not new_prompt:
            raise ValueError("提示词不能为空")
        now_ms = _now_ms(now_ts)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_tasks SET prompt=? WHERE graph_id=? AND task_key=?",
                (new_prompt, graph_id, task_key),
            )
            conn.execute("UPDATE orch_graphs SET updated_at_ms=? WHERE id=?", (now_ms, graph_id))
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "task_prompt_updated", "任务提示词已更新", "{}"),
            )
        return self._require_task(graph_id, task_key)

    def send_task_instruction(
        self,
        graph_id: str,
        task_key: str,
        message: str,
        *,
        now_ts: Optional[float] = None,
    ) -> dict[str, Any]:
        """向运行中的任务托管会话追加一条总控指令（tmux 粘贴注入）。"""
        t = self._require_task(graph_id, task_key)
        text = (message or "").strip()
        if not text:
            raise ValueError("指令内容不能为空")
        if t["status"] != "running":
            raise ValueError(f"任务 {task_key} 当前状态 {t['status']}，只有运行中任务可追加指令")
        if not t.get("tmux_pane"):
            raise ValueError("任务尚未绑定 tmux pane，无法追加指令")
        payload = f"\n[总控补充指令]\n{text}\n"
        tmux = getattr(self.service, "tmux", None)
        if tmux is None or not hasattr(tmux, "inject_text"):
            raise RuntimeError("当前 tmux 控制器不支持指令注入")
        buf = f"ccdash-bot-{graph_id[:8]}-{task_key}"[:60]
        tmux.inject_text(t["tmux_pane"], payload, buffer_name=buf)
        now_ms = _now_ms(now_ts)
        with self.db.transaction() as conn:
            conn.execute("UPDATE orch_graphs SET updated_at_ms=? WHERE id=?", (now_ms, graph_id))
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, task_key, now_ms, "instruction_sent", f"总控追加指令：{text[:120]}", "{}"),
            )
        return self._require_task(graph_id, task_key)

    def _collect_ancestors(self, graph_id: str, task_key: str) -> list[dict[str, Any]]:
        """按依赖顺序收集所有祖先任务（直接依赖优先）。"""
        by_key = {t["task_key"]: t for t in self._load_tasks(graph_id)}
        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()

        def visit(key: str) -> None:
            t = by_key.get(key)
            if not t:
                return
            for dep in t.get("depends_on") or []:
                if dep in seen:
                    continue
                seen.add(dep)
                visit(dep)
                if dep in by_key:
                    ordered.append(by_key[dep])

        # 先直接依赖，再递归祖先（visit 保证依赖先于依赖者，但这里我们要上游在前）
        target = by_key.get(task_key)
        if target:
            for dep in target.get("depends_on") or []:
                if dep in seen:
                    continue
                seen.add(dep)
                visit(dep)
                if dep in by_key:
                    ordered.append(by_key[dep])
        return ordered

    def build_task_prompt(self, task: dict[str, Any], graph_id: Optional[str] = None) -> str:
        """构造注入提示词：附带所有上游依赖任务的结果摘要，实现任务间上下文关联。"""
        gid = graph_id or task.get("graph_id")
        base = (task.get("prompt") or task["title"]).rstrip()
        upstream_blocks: list[str] = []
        if gid:
            budget = 12000
            for up in self._collect_ancestors(gid, task["task_key"]):
                summary = (up.get("result_summary") or "").strip()
                if not summary:
                    continue
                snippet = summary if len(summary) <= 3000 else summary[-3000:]
                block = f"### 上游任务 {up['task_key']}（{up.get('title') or up['task_key']}）\n{snippet}"
                if sum(len(b) for b in upstream_blocks) + len(block) > budget:
                    break
                upstream_blocks.append(block)
        contextual = ""
        if upstream_blocks:
            contextual = (
                "\n\n---\n"
                "[上游依赖任务结果]\n"
                "以下是你所依赖的上游任务已完成产出摘要，请基于这些结果继续工作，避免重复劳动或冲突：\n"
                + "\n\n".join(upstream_blocks)
            )
        return (
            base
            + contextual
            + "\n\n---\n"
            + f"[CCDash 任务编排指令] 任务键: {task['task_key']}\n"
            + "完成后，请在最后一条回复的最后单独一行输出：CCDASH_TASK_DONE\n"
            + "若无法完成，请在最后一条回复的最后单独一行输出：CCDASH_TASK_FAIL: <原因>\n"
        )

    def _default_launcher(self, graph: dict[str, Any], task: dict[str, Any]) -> tuple[str, str]:
        from ..tmux_ctrl.launcher import start_task_session

        safe = re.sub(r"[^a-zA-Z0-9_-]+", "-", task["task_key"]).strip("-")[:16] or "task"
        sess_name = f"orch-{safe}-{time.time_ns() % 1000000:06d}"
        return start_task_session(
            self.service.config,
            task["provider"],
            cwd=task.get("cwd") or graph.get("cwd") or None,
            session_name_override=sess_name,
        )

    def _default_prompt_sender(self, task: dict[str, Any], prompt: str) -> None:
        tmux = getattr(self.service, "tmux", None)
        if tmux is None or not hasattr(tmux, "inject_text"):
            raise RuntimeError("当前 tmux 控制器不支持提示词注入")
        buf = f"ccdash-{task['graph_id'][:8]}-{task['task_key']}"[:60]
        tmux.inject_text(task["tmux_pane"], prompt, buffer_name=buf)

    def _update_task(self, graph_id: str, task_key: str, now_ms: int, **fields: Any) -> None:
        if not fields:
            return
        cols = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k == "depends_on":
                continue
            cols.append(f"{k}=?")
            vals.append(v)
        vals.extend([graph_id, task_key])
        with self.db.transaction() as conn:
            conn.execute(
                f"UPDATE orch_tasks SET {', '.join(cols)} WHERE graph_id=? AND task_key=?",
                vals,
            )
            conn.execute("UPDATE orch_graphs SET updated_at_ms=? WHERE id=?", (now_ms, graph_id))

    def _handle_task_failure(
        self,
        graph_id: str,
        task: dict[str, Any],
        reason: str,
        now_ms: int,
        summary: dict[str, Any],
        *,
        kill_old_on_retry: bool = True,
    ) -> None:
        retries = int(task.get("retry_count") or 0)
        max_retries = int(task.get("max_retries") or 0)
        if retries < max_retries:
            if kill_old_on_retry:
                self._kill_tmux_session(task.get("tmux_session"))
            self._update_task(
                graph_id,
                task["task_key"],
                now_ms,
                status="ready",
                retry_count=retries + 1,
                last_error=reason,
                result_summary="",
                tmux_session=None,
                tmux_pane=None,
                tmux_socket=None,
                assigned_session_id=None,
                assigned_provider=None,
                dispatch_started_at_ms=None,
                prompt_injected=0,
                started_at_ms=None,
                completed_at_ms=None,
            )
            self._event(
                graph_id,
                task["task_key"],
                now_ms,
                "task_retry",
                f"第 {retries + 1}/{max_retries} 次重试：{reason}",
            )
            summary["retried"] = int(summary.get("retried", 0)) + 1
        else:
            self._update_task(
                graph_id,
                task["task_key"],
                now_ms,
                status="failed",
                last_error=reason,
                completed_at_ms=now_ms,
            )
            self._event(graph_id, task["task_key"], now_ms, "task_failed", reason)
            summary["failed"] = int(summary.get("failed", 0)) + 1

    def _scan_messages_for_marker(
        self,
        provider: str,
        session_id: str,
        since_ms: int,
    ) -> Optional[tuple[str, str]]:
        try:
            msgs, _meta = self.service.get_messages(provider, session_id, limit=120)
        except Exception:
            return None
        found: Optional[tuple[int, int, str, str]] = None
        for m in msgs:
            if m.role != "assistant" or not m.is_complete:
                continue
            if m.timestamp_ms and m.timestamp_ms < since_ms - 3000:
                continue
            marker = extract_marker(m.text or "")
            if marker:
                key = (m.timestamp_ms, m.ordinal)
                if found is None or key >= (found[0], found[1]):
                    found = (m.timestamp_ms, m.ordinal, marker[0], m.text or "")
        if found is None:
            return None
        kind, raw_text = found[2], found[3]
        if kind == "done":
            return ("done", clean_result_summary(raw_text))
        reason = extract_marker(raw_text)
        return ("fail", (reason[1] if reason else "") or "任务回复标记 CCDASH_TASK_FAIL")

    def _pane_ready(self, task: dict[str, Any]) -> Optional[bool]:
        """判断托管 pane 内的原生 AI 进程是否已就绪（无法判断时返回 None 走时间兜底）。"""
        tmux = getattr(self.service, "tmux", None)
        if tmux is None or not hasattr(tmux, "list_panes"):
            return None
        try:
            pane = next((p for p in tmux.list_panes() if p.pane_id == task.get("tmux_pane")), None)
            if pane is None:
                return None
            scanner = getattr(self.service, "_proc_scanner", None)
            if not callable(scanner):
                return None
            provider = str(task.get("provider") or "").lower()
            for pr in scanner():
                if pr.tty != pane.pane_tty:
                    continue
                cmd = (pr.cmdline or "").lower()
                argv0 = os.path.basename((pr.argv or [""])[0]).lower()
                if provider and (provider in cmd or provider in argv0):
                    return True
            return False
        except Exception:
            return None

    def _tick_graph(self, graph_id: str, now_ms: int, summary: dict[str, Any]) -> None:
        graph = self._require_graph(graph_id)
        tasks = self._load_tasks(graph_id)
        need_sessions = any(t["status"] == "running" for t in tasks)
        sessions: list[Any] = []
        if need_sessions:
            try:
                sessions = self.service.refresh(full_history=False)
            except Exception:
                sessions = []
        sessions_by_key = {(s.provider, s.session_id): s for s in sessions}

        # 1) 监控 running 任务：绑定会话 → 标记完成/失败 → 超时 → 注入提示词
        for task in self._load_tasks(graph_id):
            if task["status"] != "running":
                continue
            tkey = task["task_key"]
            assigned_sid = task.get("assigned_session_id")

            if not assigned_sid:
                for s in sessions:
                    if (
                        getattr(getattr(s, "terminal", None), "tmux_session", None) == task.get("tmux_session")
                        and s.is_online
                        and not s.is_unlinked
                    ):
                        assigned_sid = s.session_id
                        self._update_task(
                            graph_id,
                            tkey,
                            now_ms,
                            assigned_session_id=s.session_id,
                            assigned_provider=s.provider,
                        )
                        task["assigned_session_id"] = s.session_id
                        task["assigned_provider"] = s.provider
                        self._event(graph_id, tkey, now_ms, "session_bound", f"绑定会话 {s.provider}:{s.session_id[:12]}")
                        break

            if assigned_sid:
                prov = task.get("assigned_provider") or task.get("provider") or "claude"
                since = int(task.get("started_at_ms") or task.get("dispatch_started_at_ms") or now_ms)
                marker = self._scan_messages_for_marker(prov, assigned_sid, since)
                if marker is not None:
                    kind, payload = marker
                    if kind == "done":
                        self._update_task(
                            graph_id,
                            tkey,
                            now_ms,
                            status="succeeded",
                            result_summary=payload,
                            last_error="",
                            completed_at_ms=now_ms,
                        )
                        self._event(graph_id, tkey, now_ms, "task_succeeded", "检测到 CCDASH_TASK_DONE，任务完成")
                        summary["succeeded"] = int(summary.get("succeeded", 0)) + 1
                    else:
                        self._handle_task_failure(graph_id, task, f"agent 报告失败：{payload}", now_ms, summary)
                    continue

                sess = sessions_by_key.get((prov, assigned_sid))
                if sess is not None and not sess.is_online:
                    self._handle_task_failure(
                        graph_id,
                        task,
                        "agent 会话已退出且未输出 CCDASH_TASK_DONE / CCDASH_TASK_FAIL 标记",
                        now_ms,
                        summary,
                    )
                    continue

            timeout_s = int(task.get("timeout_s") or 0)
            started = task.get("dispatch_started_at_ms")
            if timeout_s > 0 and started and now_ms - int(started) >= timeout_s * 1000:
                self._handle_task_failure(graph_id, task, f"任务执行超时（{timeout_s}s）", now_ms, summary)
                continue

            if not task.get("prompt_injected") and task.get("tmux_pane"):
                elapsed = now_ms - int(started or now_ms)
                ready = self._pane_ready(task)
                if ready is True:
                    may_inject = True
                elif ready is None:
                    may_inject = elapsed >= self.prompt_ready_delay_ms
                else:
                    # 进程识别失败时兜底等待最多 10 秒，避免因 CLI 包装器命名差异永久不注入
                    may_inject = elapsed >= max(self.prompt_ready_delay_ms * 10, 10000)
                if may_inject:
                    try:
                        sender = self.prompt_sender or self._default_prompt_sender
                        sender(task, self.build_task_prompt(task))
                        self._update_task(graph_id, tkey, now_ms, prompt_injected=1, last_error="")
                        self._event(graph_id, tkey, now_ms, "prompt_injected", "任务提示词已注入托管会话")
                        summary["injected"] = int(summary.get("injected", 0)) + 1
                    except Exception as exc:
                        self._update_task(graph_id, tkey, now_ms, last_error=f"提示词注入失败: {exc}")

        # 2) 依赖推进：上游失败/取消 -> 下游阻断取消；依赖全部完成 -> ready / awaiting_approval
        tasks = self._load_tasks(graph_id)
        status_by_key = {t["task_key"]: t["status"] for t in tasks}
        for task in tasks:
            if task["status"] != "pending":
                continue
            deps = task["depends_on"]
            bad = [d for d in deps if status_by_key.get(d) in ("failed", "cancelled")]
            if bad:
                self._update_task(
                    graph_id,
                    task["task_key"],
                    now_ms,
                    status="cancelled",
                    last_error=f"上游任务未成功: {', '.join(bad)}",
                    completed_at_ms=now_ms,
                )
                self._event(graph_id, task["task_key"], now_ms, "task_blocked", f"上游任务未成功: {', '.join(bad)}")
                continue
            if all(status_by_key.get(d) == "succeeded" for d in deps):
                if task["approval_required"] and not task["approved"]:
                    self._update_task(graph_id, task["task_key"], now_ms, status="awaiting_approval")
                    self._event(graph_id, task["task_key"], now_ms, "task_awaiting_approval", "等待人工审批")
                else:
                    self._update_task(graph_id, task["task_key"], now_ms, status="ready")
                    self._event(graph_id, task["task_key"], now_ms, "task_ready", "依赖已满足，进入就绪队列")

        # 3) 派发 ready 任务（优先级 + 并发上限）
        tasks = self._load_tasks(graph_id)
        running_count = sum(1 for t in tasks if t["status"] == "running")
        cap = int(graph.get("max_concurrency") or DEFAULT_MAX_CONCURRENCY)
        ready_tasks = sorted(
            [t for t in tasks if t["status"] == "ready"],
            key=lambda t: (-int(t.get("priority") or 0), int(t.get("order_index") or 0), t["task_key"]),
        )
        launch = self.launcher or self._default_launcher
        for task in ready_tasks:
            if running_count >= cap:
                break
            try:
                tmux_session, tmux_pane = launch(graph, task)
            except Exception as exc:
                self._handle_task_failure(graph_id, task, f"启动托管会话失败: {exc}", now_ms, summary, kill_old_on_retry=False)
                self._event(graph_id, task["task_key"], now_ms, "dispatch_failed", f"启动托管会话失败: {exc}")
                continue
            self._update_task(
                graph_id,
                task["task_key"],
                now_ms,
                status="running",
                tmux_session=tmux_session,
                tmux_pane=tmux_pane,
                tmux_socket=getattr(self.service.tmux, "socket", None) or self.service.config.tmux_socket,
                dispatch_started_at_ms=now_ms,
                started_at_ms=now_ms,
                completed_at_ms=None,
                prompt_injected=0,
                assigned_session_id=None,
                assigned_provider=None,
                result_summary="",
                last_error="",
            )
            self._event(
                graph_id,
                task["task_key"],
                now_ms,
                "task_dispatched",
                f"派发到托管会话 {tmux_session}/{tmux_pane} ({task['provider']})",
            )
            running_count += 1
            summary["dispatched"] = int(summary.get("dispatched", 0)) + 1

        # 4) 图级终态收敛
        tasks = self._load_tasks(graph_id)
        statuses = [t["status"] for t in tasks]
        if tasks and all(s == "succeeded" for s in statuses):
            self._update_graph_terminal(graph_id, "completed", "graph_completed", "所有任务已完成", now_ms)
        elif tasks and not any(s in TASK_ACTIVE_STATUSES for s in statuses):
            self._update_graph_terminal(graph_id, "failed", "graph_failed", "任务图结束但存在失败/取消任务", now_ms)

    def _update_graph_terminal(self, graph_id: str, status: str, kind: str, message: str, now_ms: int) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE orch_graphs SET status=?, updated_at_ms=? WHERE id=?", (status, now_ms, graph_id))
            conn.execute(
                "INSERT INTO orch_events(graph_id, task_key, timestamp_ms, kind, message, data_json) VALUES (?,?,?,?,?,?)",
                (graph_id, "", now_ms, kind, message, "{}"),
            )

    def tick(self, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        now_ms = _now_ms(now_ts)
        with self._tick_lock:
            lock_handle = None
            try:
                db_path = Path(getattr(self.db, "db_path", ""))
                if fcntl is not None and str(db_path) and db_path.parent.is_dir():
                    lock_handle = open(db_path.parent / "orchestrator.lock", "w")
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            except Exception:
                lock_handle = None
            try:
                rows = self._conn().execute("SELECT id FROM orch_graphs WHERE status='active' ORDER BY created_at_ms ASC").fetchall()
                summary: dict[str, Any] = {
                    "ticked_at_ms": now_ms,
                    "graphs": len(rows),
                    "dispatched": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "retried": 0,
                    "injected": 0,
                }
                for r in rows:
                    try:
                        self._tick_graph(r["id"], now_ms, summary)
                    except Exception as exc:
                        self._event(r["id"], "", now_ms, "tick_error", f"调度 tick 异常: {exc}")
                return summary
            finally:
                if lock_handle is not None:
                    try:
                        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                    except Exception:
                        pass
                    lock_handle.close()

    # ── 自然语言规划（总控 bot 规划阶段） ────────────────────────────────────

    def _run_planner_provider(self, provider: str, prompt: str, cwd: str, timeout_s: int) -> str:
        binary = shutil.which(provider)
        if not binary:
            raise RuntimeError(f"未在 PATH 中找到 `{provider}` 命令，无法调用规划器")
        if provider == "claude":
            cmd = [binary, "-p", prompt]
        else:
            cmd = [binary, "exec", "--color", "never", prompt]
        env = dict(os.environ)
        env.pop("TMUX", None)
        env.pop("TMUX_PANE", None)
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd if os.path.isdir(cwd) else None,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"规划器调用超时（{timeout_s}s）") from exc
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[-600:]
            raise RuntimeError(f"规划器退出码 {proc.returncode}: {err}")
        return proc.stdout or ""

    @staticmethod
    def parse_planner_json(raw: str) -> dict[str, Any]:
        text = (raw or "").strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```\s*$", "", text)
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError(f"规划器输出中未找到 JSON 对象: {text[:200]}")
        try:
            data = json.loads(text[start : end + 1])
        except Exception as exc:
            raise ValueError(f"规划器输出不是合法 JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("规划器输出 JSON 顶层必须是对象")
        return data

    def plan_goal(
        self,
        goal: str,
        *,
        provider: str = "claude",
        cwd: Optional[str] = None,
        name: Optional[str] = None,
        activate: bool = False,
        runner: Optional[Callable[[str, str, str, int], str]] = None,
        timeout_s: int = 180,
        now_ts: Optional[float] = None,
    ) -> dict[str, Any]:
        if not goal or not goal.strip():
            raise ValueError("目标不能为空")
        provider = provider.strip().lower()
        if provider not in ("claude", "codex"):
            raise ValueError(f"不支持的 provider: {provider}")
        use_cwd = os.path.abspath(cwd or os.getcwd())
        prompt = build_planning_prompt(goal.strip(), use_cwd, provider)
        run = runner or self._run_planner_provider
        raw = run(provider, prompt, use_cwd, timeout_s)
        spec = self.parse_planner_json(raw)
        spec.setdefault("goal", goal.strip())
        spec["goal"] = goal.strip()
        if name:
            spec["name"] = name
        elif not spec.get("name"):
            spec["name"] = goal.strip()[:40]
        spec.setdefault("cwd", use_cwd)
        spec.setdefault("provider", provider)
        graph = self.create_graph(spec, activate=activate, now_ts=now_ts)
        self._event(graph["id"], "", _now_ms(now_ts), "graph_planned", f"由总控规划器生成草稿：{goal.strip()[:120]}")
        return self.get_graph(graph["id"])  # type: ignore[return-value]
