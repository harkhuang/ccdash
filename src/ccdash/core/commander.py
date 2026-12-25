"""对话式总控 Bot：自然语言查询/指挥 → 结构化动作预览 → 人工确认 → 规则执行器落地。

设计：
- LLM 大脑（复用 claude/codex headless）理解自然语言并产出严格 JSON；
- 规则执行器白名单校验动作、解析预览与风险，不直接信任模型输出；
- 所有变更型动作先落库为 `pending_confirm`，必须经 confirm 才由确定性执行器调用调度器；
- LLM 不可用或输出非法时降级为本地规则解析（零 token 基础指令）。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable, Optional

ALLOWED_ACTIONS = (
    "activate_graph",
    "pause_graph",
    "resume_graph",
    "cancel_graph",
    "approve_task",
    "reject_task",
    "retry_task",
    "complete_task",
    "fail_task",
    "set_priority",
    "update_prompt",
    "send_instruction",
)

GRAPH_ACTIONS = {"activate_graph", "pause_graph", "resume_graph", "cancel_graph"}
TASK_ACTIONS = {
    "approve_task",
    "reject_task",
    "retry_task",
    "complete_task",
    "fail_task",
    "set_priority",
    "update_prompt",
    "send_instruction",
}
HIGH_RISK_ACTIONS = {"cancel_graph", "reject_task", "complete_task", "fail_task", "update_prompt", "send_instruction"}


def _now_ms(now_ts: Optional[float] = None) -> int:
    return int((now_ts if now_ts is not None else time.time()) * 1000)


def build_bot_prompt(user_text: str, snapshot: dict[str, Any], history: list[dict[str, Any]]) -> str:
    return f"""你是 CCDash 的总控 Bot（指挥官）。你管理多个由 Claude/Codex agent 执行的任务 DAG，负责状态查询、调度指挥与风险提示。
你只能基于下方提供的当前任务图快照做判断；不要编造不存在的 graph_id/task_key。
你产出的任何变更动作都不会立即执行，而是先展示给用户确认，请勿在回复中声称“已执行/已完成”。

只输出一个 JSON 对象（不要 markdown 代码块、不要多余解释）：
{{
  "reply": "给用户的中文回复（简洁、说明判断依据；如果是查询就给出结论；如果动作需确认可提示等待确认）",
  "actions": [
    {{
      "action": "动作名，必须是允许列表之一",
      "graph_id": "任务图 id（必须来自快照）",
      "task_key": "任务 key（任务级动作必填）",
      "args": {{}}
    }}
  ]
}}

允许动作与 args：
- 图级：activate_graph / pause_graph / resume_graph / cancel_graph；args 为空
- 任务级：approve_task / reject_task / retry_task / complete_task / fail_task
  （reject_task/fail_task 可带 args.reason；complete_task 可带 args.result）
- set_priority：args.priority（整数）
- update_prompt：args.prompt（仅 pending/ready/awaiting_approval；任务是给 agent 的新完整提示词）
- send_instruction：args.message（向运行中任务的 agent 追加补充指令）

规则：
- 纯查询/总结/解释类请求：actions 必须为空数组 []，直接在 reply 回答。
- 用户意图不明确或存在多个候选：actions 为空，在 reply 里提出澄清问题。
- 危险动作（取消图、拒绝/完成/失败任务、改写提示词、给运行中 agent 发指令）可以提出，但要说明影响，等用户确认。
- 不要把 CCDASH_TASK_DONE / CCDASH_TASK_FAIL 标记写进 args.prompt 或 args.message。

最近对话历史（旧→新，允许为空）：
{json.dumps(history[-6:], ensure_ascii=False, indent=1)}

当前任务图快照：
{json.dumps(snapshot, ensure_ascii=False, indent=1)}

用户输入：
{user_text}
"""


class ControlBot:
    def __init__(self, orchestrator: Any):
        self.orch = orchestrator
        self.service = orchestrator.service
        self.db = orchestrator.db

    # ── 持久化 ───────────────────────────────────────────────────────────────

    def _conn(self):
        return self.db._get_conn()

    def _row_to_dict(self, row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["proposed_actions"] = json.loads(d.pop("proposed_actions_json", "[]") or "[]")
        except Exception:
            d["proposed_actions"] = []
        try:
            d["results"] = json.loads(d.pop("results_json", "[]") or "[]")
        except Exception:
            d["results"] = []
        return d

    def history(self, *, limit: int = 50, session_id: str = "default") -> list[dict[str, Any]]:
        rows = self._conn().execute(
            "SELECT * FROM orch_bot_messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, max(1, int(limit))),
        ).fetchall()
        return [self._row_to_dict(r) for r in reversed(rows)]

    def get_message(self, message_id: int) -> Optional[dict[str, Any]]:
        row = self._conn().execute("SELECT * FROM orch_bot_messages WHERE id=?", (message_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    # ── 上下文快照 ───────────────────────────────────────────────────────────

    def build_snapshot(self, graph_id: Optional[str] = None) -> tuple[dict[str, Any], Optional[str]]:
        graphs = self.orch.list_graphs()
        default_gid = graph_id
        if default_gid is None and len(graphs) == 1:
            default_gid = graphs[0]["id"]
        focus_detail = self.orch.get_graph(default_gid, events_limit=40) if default_gid else None

        def _compact_task(t: dict[str, Any]) -> dict[str, Any]:
            d = {
                "task_key": t["task_key"],
                "title": t["title"],
                "status": t["status"],
                "provider": t["provider"],
                "depends_on": t.get("depends_on") or [],
                "priority": t.get("priority", 0),
                "retry_count": t.get("retry_count", 0),
                "max_retries": t.get("max_retries", 0),
                "approval_required": bool(t.get("approval_required")),
                "approved": bool(t.get("approved")),
                "prompt_injected": bool(t.get("prompt_injected")),
                "last_error": (t.get("last_error") or "")[:500],
                "result_summary": (t.get("result_summary") or "")[:1500],
                "prompt_preview": (t.get("prompt") or "")[:400],
                "tmux_session": t.get("tmux_session"),
                "tmux_pane": t.get("tmux_pane"),
            }
            return d

        snapshot: dict[str, Any] = {
            "graphs": [
                {
                    "id": g["id"],
                    "name": g["name"],
                    "status": g["status"],
                    "goal": (g.get("goal") or "")[:300],
                    "cwd": g.get("cwd"),
                    "max_concurrency": g.get("max_concurrency"),
                    "counts": {k: v for k, v in (g.get("counts") or {}).items() if v},
                    "task_total": g.get("task_total", 0),
                }
                for g in graphs[:30]
            ]
        }
        if focus_detail:
            snapshot["focus_graph"] = {
                "id": focus_detail["id"],
                "name": focus_detail["name"],
                "status": focus_detail["status"],
                "goal": focus_detail.get("goal", ""),
                "cwd": focus_detail.get("cwd"),
                "tasks": [_compact_task(t) for t in focus_detail.get("tasks", [])],
                "recent_events": [
                    {
                        "ts_ms": e.get("timestamp_ms"),
                        "kind": e.get("kind"),
                        "task_key": e.get("task_key"),
                        "message": (e.get("message") or "")[:300],
                    }
                    for e in (focus_detail.get("events") or [])[-25:]
                ],
            }
        return snapshot, default_gid

    # ── 动作解析/预览/执行 ───────────────────────────────────────────────────

    def _normalize_raw_actions(self, raw_actions: Any, default_gid: Optional[str]) -> list[dict[str, Any]]:
        if not isinstance(raw_actions, list):
            return []
        out: list[dict[str, Any]] = []
        for item in raw_actions:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action") or "").strip()
            if not action:
                continue
            args = dict(item.get("args") or {}) if isinstance(item.get("args"), dict) else {}
            for key in ("priority", "prompt", "message", "instruction", "reason", "result"):
                if key in item and key not in args:
                    args[key] = item[key]
            gid = str(item.get("graph_id") or default_gid or "").strip()
            tkey = str(item.get("task_key") or item.get("key") or "").strip()
            out.append({"action": action, "graph_id": gid, "task_key": tkey, "args": args})
        return out

    def _preview_action(self, act: dict[str, Any], graph_cache: dict[str, Optional[dict[str, Any]]], default_gid: Optional[str]) -> dict[str, Any]:
        action = act.get("action", "")
        gid = (act.get("graph_id") or default_gid or "").strip()
        tkey = (act.get("task_key") or "").strip()
        args = dict(act.get("args") or {})
        preview: dict[str, Any] = {
            "action": action,
            "graph_id": gid,
            "task_key": tkey,
            "args": args,
            "summary": "",
            "risk": "high" if action in HIGH_RISK_ACTIONS else "normal",
            "valid": True,
            "error": "",
        }
        if action not in ALLOWED_ACTIONS:
            preview["valid"] = False
            preview["error"] = f"不支持的动作: {action}"
            preview["summary"] = f"未知动作 {action}"
            return preview
        if not gid:
            preview["valid"] = False
            preview["error"] = "缺少 graph_id"
            preview["summary"] = f"{action}: 缺少 graph_id"
            return preview
        if gid not in graph_cache:
            graph_cache[gid] = self.orch.get_graph(gid)
        g = graph_cache[gid]
        if g is None:
            preview["valid"] = False
            preview["error"] = f"任务图不存在: {gid}"
            preview["summary"] = f"{action}: 任务图不存在 {gid}"
            return preview
        gname = g["name"]

        def _task() -> Optional[dict[str, Any]]:
            return next((t for t in g.get("tasks", []) if t["task_key"] == tkey), None)

        if action in GRAPH_ACTIONS:
            labels = {
                "activate_graph": "激活任务图",
                "pause_graph": "暂停任务图",
                "resume_graph": "恢复任务图调度",
                "cancel_graph": "取消任务图并终止所有运行中任务会话",
            }
            preview["summary"] = f"{labels[action]}：{gname} ({gid}) [当前 {g['status']}]"
            allowed_from = {
                "activate_graph": ("draft", "paused"),
                "pause_graph": ("active",),
                "resume_graph": ("paused",),
                "cancel_graph": ("draft", "active", "paused"),
            }[action]
            if g["status"] not in allowed_from:
                preview["valid"] = False
                preview["error"] = f"任务图当前状态 {g['status']} 不能执行 {action}"
            return preview

        # task-level
        if not tkey:
            preview["valid"] = False
            preview["error"] = "缺少 task_key"
            preview["summary"] = f"{action}: 缺少 task_key"
            return preview
        t = _task()
        if t is None:
            preview["valid"] = False
            preview["error"] = f"任务不存在: {tkey}"
            preview["summary"] = f"{action}: 任务 {tkey} 不存在于 {gname}"
            return preview
        label_map = {
            "approve_task": "批准审批任务",
            "reject_task": "拒绝并取消任务",
            "retry_task": "重试任务",
            "complete_task": "人工标记任务完成",
            "fail_task": "人工标记任务失败",
            "set_priority": "调整任务优先级",
            "update_prompt": "更新任务提示词",
            "send_instruction": "向运行中的 agent 追加总控指令",
        }
        extra = ""
        if action == "set_priority":
            try:
                prio = int(args.get("priority"))
                extra = f" -> {prio}"
                args["priority"] = prio
            except (TypeError, ValueError):
                preview["valid"] = False
                preview["error"] = "priority 必须是整数"
        elif action in ("update_prompt",) and not str(args.get("prompt") or "").strip():
            preview["valid"] = False
            preview["error"] = "prompt 不能为空"
        elif action == "send_instruction" and not str(args.get("message") or args.get("instruction") or "").strip():
            preview["valid"] = False
            preview["error"] = "message 不能为空"
        if action == "approve_task" and t["status"] != "awaiting_approval":
            preview["valid"] = False
            preview["error"] = f"任务当前状态 {t['status']} 无需审批"
        if action in ("retry_task",) and t["status"] not in ("failed", "cancelled"):
            preview["valid"] = False
            preview["error"] = f"任务当前状态 {t['status']} 不能重试"
        if action == "send_instruction" and t["status"] != "running":
            preview["valid"] = False
            preview["error"] = f"任务当前状态 {t['status']}，只有运行中任务可追加指令"
        if action == "update_prompt" and t["status"] not in ("pending", "ready", "awaiting_approval"):
            preview["valid"] = False
            preview["error"] = f"任务当前状态 {t['status']} 不能修改提示词"
        if action in ("complete_task", "fail_task", "reject_task") and t["status"] in ("succeeded", "failed", "cancelled"):
            preview["valid"] = False
            preview["error"] = f"任务已终态 {t['status']}"
        preview["summary"] = f"{label_map[action]}：{gname} / {tkey}「{t['title']}」{extra} [当前 {t['status']}]"
        return preview

    def _preview_actions(self, raw_actions: list[dict[str, Any]], default_gid: Optional[str]) -> list[dict[str, Any]]:
        cache: dict[str, Optional[dict[str, Any]]] = {}
        return [self._preview_action(a, cache, default_gid) for a in raw_actions]

    def _execute_action(self, act: dict[str, Any], *, now_ts: Optional[float] = None) -> dict[str, Any]:
        action = act.get("action", "")
        gid = act.get("graph_id", "")
        tkey = act.get("task_key", "")
        args = act.get("args") or {}
        try:
            if action == "activate_graph":
                g = self.orch.activate_graph(gid)
                result: Any = {"graph_status": g["status"]}
            elif action == "pause_graph":
                g = self.orch.pause_graph(gid)
                result = {"graph_status": g["status"]}
            elif action == "resume_graph":
                g = self.orch.resume_graph(gid)
                result = {"graph_status": g["status"]}
            elif action == "cancel_graph":
                g = self.orch.cancel_graph(gid)
                result = {"graph_status": g["status"]}
            elif action == "approve_task":
                t = self.orch.approve_task(gid, tkey)
                result = {"task_status": t["status"]}
            elif action == "reject_task":
                t = self.orch.reject_task(gid, tkey, reason=str(args.get("reason") or ""))
                result = {"task_status": t["status"]}
            elif action == "retry_task":
                t = self.orch.retry_task(gid, tkey)
                result = {"task_status": t["status"]}
            elif action == "complete_task":
                t = self.orch.complete_task(gid, tkey, result=str(args.get("result") or ""))
                result = {"task_status": t["status"]}
            elif action == "fail_task":
                t = self.orch.fail_task(gid, tkey, reason=str(args.get("reason") or ""))
                result = {"task_status": t["status"]}
            elif action == "set_priority":
                t = self.orch.set_task_priority(gid, tkey, int(args.get("priority")))
                result = {"priority": t.get("priority")}
            elif action == "update_prompt":
                t = self.orch.update_task_prompt(gid, tkey, str(args.get("prompt") or ""))
                result = {"task_status": t["status"]}
            elif action == "send_instruction":
                msg = str(args.get("message") or args.get("instruction") or "")
                t = self.orch.send_task_instruction(gid, tkey, msg)
                result = {"task_status": t["status"]}
            else:
                return {"ok": False, "action": action, "summary": f"未知动作 {action}", "error": f"不支持的 action: {action}"}
            return {"ok": True, "action": action, "summary": self._action_label(act), "result": result}
        except Exception as exc:
            return {"ok": False, "action": action, "summary": self._action_label(act), "error": str(exc)}

    @staticmethod
    def _action_label(act: dict[str, Any]) -> str:
        a = act.get("action", "")
        gid = act.get("graph_id", "")
        tkey = act.get("task_key", "")
        return f"{a} {gid}" + (f"/{tkey}" if tkey else "")

    # ── 规则降级大脑 ─────────────────────────────────────────────────────────

    @staticmethod
    def _match_graph(text: str, snapshot: dict[str, Any], default_gid: Optional[str]) -> Optional[str]:
        graphs = snapshot.get("graphs") or []
        for g in graphs:
            if g["id"] and g["id"] in text:
                return g["id"]
        for g in graphs:
            if g.get("name") and g["name"] in text:
                return g["id"]
        return default_gid

    @staticmethod
    def _match_task(text: str, graph: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
        if not graph:
            return None
        candidates: list[tuple[int, dict[str, Any]]] = []
        for t in graph.get("tasks") or []:
            key = t["task_key"]
            if key and key in text:
                candidates.append((text.find(key), t))
            title = t.get("title") or ""
            if title and len(title) >= 2 and title in text:
                candidates.append((text.find(title), t))
        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0])
        return candidates[0][1]

    @staticmethod
    def _summary_reply(snapshot: dict[str, Any]) -> str:
        lines: list[str] = []
        graphs = snapshot.get("graphs") or []
        if not graphs:
            return "当前还没有任务图。可以先用自然语言规划目标生成 DAG 草稿，或从 JSON 创建。"
        lines.append(f"当前共有 {len(graphs)} 个任务图：")
        for g in graphs:
            counts = ", ".join(f"{k}={v}" for k, v in (g.get("counts") or {}).items()) or "无任务状态"
            lines.append(f"- {g['name']} ({g['id']}) [{g['status']}] {counts}")
        focus = snapshot.get("focus_graph")
        if focus:
            lines.append(f"\n焦点任务图 {focus['name']} 任务明细：")
            for t in focus.get("tasks") or []:
                extra = f" deps={','.join(t['depends_on'])}" if t.get("depends_on") else ""
                if t.get("result_summary"):
                    extra += f" 结果摘要={t['result_summary'].splitlines()[0][:60]}"
                if t.get("last_error"):
                    extra += f" 错误={t['last_error'][:80]}"
                lines.append(f"- [{t['status']}] {t['task_key']}「{t['title']}」{extra}")
        return "\n".join(lines)

    def _rule_brain(self, text: str, snapshot: dict[str, Any], default_gid: Optional[str]) -> Optional[dict[str, Any]]:
        raw = (text or "").strip()
        if not raw:
            return None
        gid = self._match_graph(raw, snapshot, default_gid)
        focus = snapshot.get("focus_graph")
        if gid and gid != default_gid:
            focus = self.orch.get_graph(gid, events_limit=10)
        elif gid and not focus:
            focus = self.orch.get_graph(gid, events_limit=10)
        task = self._match_task(raw, focus)

        def _act(action: str, args: Optional[dict[str, Any]] = None) -> dict[str, Any]:
            if not gid:
                return {"reply": "存在多个任务图，请指明要操作的任务图（提供 graph_id 或任务图名称）。", "actions": []}
            a = {"action": action, "graph_id": gid, "task_key": (task or {}).get("task_key", ""), "args": args or {}}
            return {"reply": "已生成指挥动作预览，请确认后执行。", "actions": [a]}

        # 优先级
        if re.search(r"优先级|priority", raw, re.I) and task:
            m = re.search(r"(-?\d+)", raw)
            if m:
                return _act("set_priority", {"priority": int(m.group(1))})
        # 追加指令
        if task and re.search(r"补充指令|追加指令|补充说明|总控指令|告诉它|告诉|指挥它|send instruction", raw, re.I):
            msg = raw
            for sep in ("：", ":"):
                if sep in raw:
                    msg = raw.split(sep, 1)[1].strip()
                    break
            return _act("send_instruction", {"message": msg})
        # 更新提示词
        if re.search(r"提示词", raw) and task:
            m = re.search(r"(?:改为|改成|设为|替换为|:)\s*(.+)$", raw, re.S)
            if m:
                return _act("update_prompt", {"prompt": m.group(1).strip()})
        # 任务控制
        if task:
            if re.search(r"批准|审批通过|同意|approve", raw, re.I):
                return _act("approve_task")
            if re.search(r"拒绝|驳回|reject", raw, re.I):
                reason = ""
                if ":" in raw:
                    reason = raw.split(":", 1)[1].strip()
                elif "：" in raw:
                    reason = raw.split("：", 1)[1].strip()
                return _act("reject_task", {"reason": reason})
            if re.search(r"重试|retry", raw, re.I):
                return _act("retry_task")
            if re.search(r"强制完成|手动完成|标记.*完成|complete", raw, re.I):
                result = ""
                for sep in ("：", ":"):
                    if sep in raw:
                        result = raw.split(sep, 1)[1].strip()
                        break
                return _act("complete_task", {"result": result})
            if re.search(r"标记.*失败|手动失败|fail", raw, re.I):
                reason = ""
                for sep in ("：", ":"):
                    if sep in raw:
                        reason = raw.split(sep, 1)[1].strip()
                        break
                return _act("fail_task", {"reason": reason})
        # 图控制
        if re.search(r"取消(任务图|整个图|整个任务图|图)", raw):
            return _act("cancel_graph")
        if re.search(r"暂停", raw):
            return _act("pause_graph")
        if re.search(r"恢复|继续调度", raw):
            return _act("resume_graph")
        if re.search(r"激活", raw):
            return _act("activate_graph")
        # 查询
        if re.search(r"状态|进度|列表|有哪些|汇总|看板|情况|多少|status|list|show", raw, re.I):
            return {"reply": self._summary_reply(snapshot), "actions": []}
        return None

    # ── 对外接口 ─────────────────────────────────────────────────────────────

    def ask(
        self,
        text: str,
        *,
        graph_id: Optional[str] = None,
        provider: Optional[str] = None,
        session_id: str = "default",
        runner: Optional[Callable[[str, str, str, int], str]] = None,
        timeout_s: int = 120,
        now_ts: Optional[float] = None,
    ) -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise ValueError("消息不能为空")
        provider = (provider or os.environ.get("CCDASH_BOT_PROVIDER", "claude")).strip().lower()
        if provider not in ("claude", "codex"):
            raise ValueError(f"不支持的 provider: {provider}")
        snapshot, default_gid = self.build_snapshot(graph_id)
        history = self.history(limit=6, session_id=session_id)
        prompt = build_bot_prompt(text, snapshot, history)
        cwd = (snapshot.get("focus_graph") or {}).get("cwd") or os.getcwd()

        reply = ""
        raw_actions: list[Any] = []
        brain_source = "llm"
        llm_error = ""
        run = runner or self.orch._run_planner_provider
        try:
            raw = run(provider, prompt, cwd, timeout_s)
            parsed = self.orch.parse_planner_json(raw)
            reply = str(parsed.get("reply") or "").strip()
            raw_actions = parsed.get("actions") if isinstance(parsed.get("actions"), list) else []
        except Exception as exc:
            llm_error = str(exc)
            brain_source = "rules"
            rule = self._rule_brain(text, snapshot, default_gid)
            if rule is not None:
                reply = str(rule.get("reply") or "").strip()
                raw_actions = list(rule.get("actions") or [])
            else:
                reply = (
                    "总控 Bot 暂时无法理解为该指令生成动作"
                    + (f"（LLM 不可用：{llm_error[:160]}）" if llm_error else "")
                    + "。可以尝试：查看状态 / 暂停 <任务图> / 恢复 <任务图> / 批准 <任务> / 重试 <任务> / "
                    "把 <任务> 优先级设为 N / 给 <任务> 补充指令：...。"
                )
                raw_actions = []

        norm_actions = self._normalize_raw_actions(raw_actions, default_gid)
        previews = self._preview_actions(norm_actions, default_gid)
        status = "pending_confirm" if previews else "answered"
        if not reply:
            reply = "已生成指挥动作，请确认后执行。" if previews else "已完成。"
        now_ms = _now_ms(now_ts)
        with self.db.transaction() as conn:
            cur = conn.execute(
                """INSERT INTO orch_bot_messages(
                    session_id, user_text, bot_reply, proposed_actions_json, status, graph_id, provider, created_at_ms, error_text
                ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    session_id,
                    text,
                    reply,
                    json.dumps(previews, ensure_ascii=False),
                    status,
                    default_gid or graph_id,
                    provider,
                    now_ms,
                    llm_error if brain_source == "rules" else "",
                ),
            )
            mid = int(cur.lastrowid)
        msg = self.get_message(mid) or {}
        msg["brain_source"] = brain_source
        return msg

    def confirm(self, message_id: int, *, session_id: Optional[str] = None, now_ts: Optional[float] = None) -> dict[str, Any]:
        row = self._conn().execute("SELECT * FROM orch_bot_messages WHERE id=?", (message_id,)).fetchone()
        if not row:
            raise ValueError(f"消息不存在: {message_id}")
        msg = self._row_to_dict(row)
        if session_id is not None and msg["session_id"] != session_id:
            raise ValueError("消息不属于当前会话")
        if msg["status"] != "pending_confirm":
            raise ValueError(f"消息当前状态 {msg['status']}，无需确认执行")
        actions = msg["proposed_actions"] or []
        results = [self._execute_action(a, now_ts=now_ts) for a in actions]
        now_ms = _now_ms(now_ts)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_bot_messages SET status='executed', decided_at_ms=?, results_json=? WHERE id=?",
                (now_ms, json.dumps(results, ensure_ascii=False), message_id),
            )
        updated = self.get_message(message_id) or msg
        updated["results"] = results
        return updated

    def cancel(self, message_id: int, *, now_ts: Optional[float] = None) -> dict[str, Any]:
        row = self._conn().execute("SELECT * FROM orch_bot_messages WHERE id=?", (message_id,)).fetchone()
        if not row:
            raise ValueError(f"消息不存在: {message_id}")
        msg = self._row_to_dict(row)
        if msg["status"] != "pending_confirm":
            raise ValueError(f"消息当前状态 {msg['status']}，不能取消")
        now_ms = _now_ms(now_ts)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE orch_bot_messages SET status='cancelled', decided_at_ms=? WHERE id=?",
                (now_ms, message_id),
            )
        return self.get_message(message_id) or msg
