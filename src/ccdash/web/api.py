"""FastAPI + SSE + WebSocket PTY 实时共享终端 Web Dashboard 后端接口。

安全与边界：
- 默认绑定 127.0.0.1；支持配置 `CCDASH_WEB_TOKEN` 开启局域网访问口令鉴权（HttpOnly Cookie）。
- 所有 Web 终端与本地/SSH 终端统一通过专用 `tmux -L ccdash` 对等共享，强制校验 WebSocket Origin。
- 与 TUI 共享同一 SQLite 已读水位；页面获焦不自动标已读，仅在显式阅读完成、进入终端或点击标记时推进。
"""

from __future__ import annotations

import asyncio
import getpass
import hmac
import json
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..config import CCDashConfig
from ..core.service import CCDashService
from ..core.takeover import takeover_external
from ..tmux_ctrl.launcher import start_managed_session
from ..tmux_ctrl.server import TmuxError
from .ws_terminal import (
    AUTH_COOKIE_NAME,
    TerminalBridgeManager,
    compute_auth_digest,
    is_request_authenticated,
    verify_websocket_origin,
)


class MarkReadRequest(BaseModel):
    message_id: Optional[str] = None
    timestamp_ms: int = 0
    ordinal: int = 0
    source: str = "web:view"


class TakeoverRequest(BaseModel):
    force: bool = False


class GraphCreateRequest(BaseModel):
    spec: dict[str, Any]
    activate: bool = True


class OrchestrationPlanRequest(BaseModel):
    goal: str
    provider: str = "claude"
    cwd: Optional[str] = None
    name: Optional[str] = None
    activate: bool = False


class TaskActionRequest(BaseModel):
    result: str = ""
    reason: str = ""


class BotAskRequest(BaseModel):
    text: str
    graph_id: Optional[str] = None
    provider: Optional[str] = None
    session_id: str = "default"


class AuthLoginRequest(BaseModel):
    token: str


class CreateTerminalRequest(BaseModel):
    provider: str = "shell"  # "claude" | "codex" | "shell"
    cwd: Optional[str] = None
    args: list[str] = Field(default_factory=list)
    name: Optional[str] = None


def _build_entry_command(sess_dict: dict[str, Any], ssh_target: str) -> dict[str, Any]:
    term = sess_dict.get("terminal") or {}
    if sess_dict.get("can_jump") and term.get("tmux_session") and term.get("tmux_socket"):
        sock = term["tmux_socket"]
        tsess = term["tmux_session"]
        pane = term.get("tmux_pane") or ""
        remote_cmd = f"ccdash attach {tsess}"
        raw_tmux_cmd = f"tmux -L {sock} attach-session -t ={tsess}"
        ps_cmd = f'ssh -t {ssh_target} "{raw_tmux_cmd}"'
        return {
            "can_jump": True,
            "can_takeover": False,
            "tmux_session": tsess,
            "powershell_command": ps_cmd,
            "remote_command": remote_cmd,
            "pane": pane,
            "note": "可直接在本网页内实时交互共享终端，也可在 SSH / PowerShell 运行命令同步进入（多端画面完全同步）",
        }
    prov = sess_dict.get("provider", "claude")
    can_takeover = bool(sess_dict.get("can_takeover"))
    note = sess_dict.get("jump_reason") or f"当前会话为只读；新会话请用 ccdash start {prov} 启动以支持直达"
    remote_cmd = f"ccdash start {prov}"
    if can_takeover:
        note = f"{note}；可在本页执行「接管」：终止原外部进程后在托管终端原生 resume"
        remote_cmd = f"ccdash takeover {prov} {sess_dict.get('session_id', '')}"
    return {
        "can_jump": False,
        "can_takeover": can_takeover,
        "powershell_command": f'ssh -t {ssh_target} "ccdash"',
        "remote_command": remote_cmd,
        "pane": None,
        "note": note,
    }


def create_app(
    config: Optional[CCDashConfig] = None,
    *,
    service: Optional[CCDashService] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    cfg = config or CCDashConfig.from_env()
    svc = service or CCDashService(cfg)
    bridge_mgr = TerminalBridgeManager(svc, config=cfg)
    ssh_target = os.environ.get("CCDASH_SSH_TARGET", f"{getpass.getuser()}@{socket.gethostname()}")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        orch = getattr(svc, "orchestrator", None)
        stop_event = threading.Event()
        worker: Optional[threading.Thread] = None
        if orch is not None:
            interval_s = max(0.2, getattr(cfg, "orchestration_interval_ms", 1000) / 1000.0)

            def _orch_loop() -> None:
                while not stop_event.wait(interval_s):
                    try:
                        orch.tick()
                    except Exception:
                        pass

            worker = threading.Thread(target=_orch_loop, name="ccdash-orchestrator", daemon=True)
            worker.start()
        try:
            yield
        finally:
            stop_event.set()
            if worker is not None:
                worker.join(timeout=2.0)

    app = FastAPI(title="CCDash API", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:18799", "http://localhost:18799", "http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def auth_gate_middleware(request: Request, call_next):
        path = request.url.path
        if cfg.web_token and path.startswith("/api/") and not path.startswith(("/api/health", "/api/auth/")):
            q_tok = request.query_params.get("token", "")
            if not is_request_authenticated(cfg, request.cookies, request.headers, query_token=q_tok):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "需要访问口令鉴权 (CCDASH_WEB_TOKEN)", "auth_required": True},
                )
        return await call_next(request)

    def _enrich_session(s_dict: dict[str, Any]) -> dict[str, Any]:
        s_dict["entry"] = _build_entry_command(s_dict, ssh_target)
        return s_dict

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "host": socket.gethostname(),
            "tmux_socket": cfg.tmux_socket,
            "auth_required": bool(cfg.web_token),
            "timestamp_ms": int(time.time() * 1000),
        }

    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        authed = is_request_authenticated(
            cfg,
            request.cookies,
            request.headers,
            query_token=request.query_params.get("token", ""),
        )
        return {
            "auth_required": bool(cfg.web_token),
            "authenticated": authed,
            "host": socket.gethostname(),
        }

    @app.post("/api/auth/login")
    def auth_login(req: AuthLoginRequest, response: Response) -> dict[str, Any]:
        expected = (cfg.web_token or "").strip()
        if not expected:
            return {"ok": True, "auth_required": False}
        submitted = (req.token or "").strip()
        if not submitted or not hmac.compare_digest(submitted, expected):
            raise HTTPException(status_code=401, detail="访问口令不正确")
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=compute_auth_digest(expected),
            httponly=True,
            samesite="lax",
            max_age=30 * 86400,
            path="/",
        )
        return {"ok": True, "auth_required": True}

    @app.post("/api/auth/logout")
    def auth_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
        return {"ok": True}

    def _build_terminals_list() -> list[dict[str, Any]]:
        sessions = svc.refresh(full_history=False)
        by_tmux_sess: dict[str, dict[str, Any]] = {}
        for s in sessions:
            tsess = s.terminal.tmux_session
            if s.is_online and s.can_jump and tsess:
                by_tmux_sess[tsess] = _enrich_session(s.to_dict())

        panes = svc.tmux.list_panes()
        clients_map = svc.tmux.list_clients()
        web_map = getattr(svc.tmux, "load_web_clients", lambda: {})()
        peers_by_sess: dict[str, list[dict[str, Any]]] = {}
        for c in clients_map.values():
            wmeta = web_map.get(c.client_tty)
            peers_by_sess.setdefault(c.client_session, []).append(
                {
                    "client_tty": c.client_tty,
                    "source": "web" if wmeta is not None else "cli",
                    "width": c.width,
                    "height": c.height,
                    "pid": c.pid,
                    "readonly": bool(wmeta.get("readonly", False)) if wmeta else False,
                }
            )

        seen_sessions: set[str] = set()
        out: list[dict[str, Any]] = []
        for p in panes:
            if p.session_name == cfg.desk_session_name or p.session_name in seen_sessions:
                continue
            seen_sessions.add(p.session_name)
            linked = by_tmux_sess.get(p.session_name)
            peers = peers_by_sess.get(p.session_name, [])
            web_cnt = sum(1 for x in peers if x["source"] == "web")
            prov = (
                linked["provider"]
                if linked
                else ("claude" if p.session_name.startswith("cc-") else ("codex" if p.session_name.startswith("cx-") else "shell"))
            )
            cwd = (linked.get("cwd") if linked else None) or p.pane_current_path or str(cfg.home_dir)
            out.append(
                {
                    "tmux_socket": cfg.tmux_socket,
                    "tmux_session": p.session_name,
                    "tmux_window": p.window_index,
                    "tmux_pane": p.pane_id,
                    "pane_tty": p.pane_tty,
                    "pane_pid": p.pane_pid,
                    "current_command": p.pane_current_command,
                    "cwd": cwd,
                    "provider": prov,
                    "session_id": linked["session_id"] if linked else p.session_name,
                    "stable_key": linked["stable_key"] if linked else f"{prov}:{p.session_name}",
                    "project_name": linked["project_name"] if linked else (os.path.basename(cwd.rstrip("/")) or "root"),
                    "title": linked["title"] if linked else p.session_name,
                    "status": linked["status"] if linked else "idle",
                    "status_reason": linked["status_reason"] if linked else "",
                    "attached_clients": len(peers),
                    "cli_clients": len(peers) - web_cnt,
                    "web_clients": web_cnt,
                    "peers": peers,
                    "local_attach_command": f"ccdash attach {p.session_name}",
                    "ssh_attach_command": f'ssh -t {ssh_target} "tmux -L {cfg.tmux_socket} attach-session -t ={p.session_name}"',
                }
            )
        return out

    @app.get("/api/terminals")
    def list_terminals() -> dict[str, Any]:
        items = _build_terminals_list()
        return {
            "count": len(items),
            "tmux_socket": cfg.tmux_socket,
            "default_cwd": str(Path.cwd()),
            "home_dir": str(cfg.home_dir),
            "terminals": items,
        }

    @app.post("/api/terminals")
    def create_terminal(req: CreateTerminalRequest) -> dict[str, Any]:
        prov = (req.provider or "shell").strip().lower()
        if prov not in ("claude", "codex", "shell"):
            raise HTTPException(status_code=400, detail="不支持的终端类型（仅支持 claude、codex 或 shell）")
        raw_cwd = (req.cwd or "").strip()
        target_cwd = os.path.abspath(os.path.expanduser(raw_cwd)) if raw_cwd else str(cfg.home_dir)
        if not os.path.isdir(target_cwd):
            raise HTTPException(status_code=400, detail=f"工作目录不存在: {target_cwd}")
        sess_override = None
        if req.name and req.name.strip():
            import re as _re
            cleaned = _re.sub(r"[^a-zA-Z0-9_-]+", "-", req.name.strip()).strip("-")[:28]
            if cleaned:
                prefix = {"claude": "cc", "codex": "cx", "shell": "sh"}[prov]
                sess_override = cleaned if cleaned.startswith(f"{prefix}-") else f"{prefix}-{cleaned}"
        try:
            tmux_sess, tmux_pane = start_managed_session(
                cfg,
                prov,
                list(req.args or []),
                cwd=target_cwd,
                detach=True,
                session_name_override=sess_override,
            )
        except (TmuxError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        items = _build_terminals_list()
        created = next((t for t in items if t["tmux_session"] == tmux_sess), None)
        return {
            "ok": True,
            "tmux_socket": cfg.tmux_socket,
            "tmux_session": tmux_sess,
            "tmux_pane": tmux_pane,
            "provider": prov,
            "cwd": target_cwd,
            "local_attach_command": f"ccdash attach {tmux_sess}",
            "ssh_attach_command": f'ssh -t {ssh_target} "tmux -L {cfg.tmux_socket} attach-session -t ={tmux_sess}"',
            "terminal": created,
        }

    @app.delete("/api/terminals/{tmux_session}")
    def close_terminal(tmux_session: str) -> dict[str, Any]:
        if not hasattr(svc.tmux, "kill_managed_session"):
            raise HTTPException(status_code=501, detail="当前 tmux 控制器不支持关闭会话")
        ok, msg = svc.tmux.kill_managed_session(tmux_session)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"ok": True, "tmux_session": tmux_session, "message": msg}

    @app.websocket("/api/terminals/{tmux_session}/ws")
    async def terminal_websocket(
        websocket: WebSocket,
        tmux_session: str,
        cols: int = Query(default=120),
        rows: int = Query(default=36),
        readonly: bool = Query(default=False),
        spectator_size: bool = Query(default=False),
        mark_read: bool = Query(default=False),
        token: str = Query(default=""),
    ) -> None:
        if not verify_websocket_origin(websocket):
            await websocket.close(code=1008)
            return
        if not is_request_authenticated(cfg, websocket.cookies, websocket.headers, query_token=token):
            await websocket.close(code=4401)
            return
        if mark_read and not readonly:
            try:
                sessions = await asyncio.to_thread(svc.refresh, full_history=False)
                hit = next((s for s in sessions if s.terminal.tmux_session == tmux_session), None)
                if hit and hit.latest_completed_msg_id and hit.latest_completed_msg_ts_ms > 0:
                    await asyncio.to_thread(
                        svc.read_state_mgr.mark_read_up_to,
                        hit.provider,
                        hit.session_id,
                        message_id=hit.latest_completed_msg_id,
                        timestamp_ms=hit.latest_completed_msg_ts_ms,
                        ordinal=hit.latest_completed_msg_ordinal,
                        source="web:terminal_enter",
                    )
            except Exception:
                pass
        await bridge_mgr.handle_websocket(
            websocket,
            tmux_session,
            cols=cols,
            rows=rows,
            readonly=readonly,
            spectator_size=spectator_size,
        )

    @app.get("/api/bootstrap")
    def bootstrap(full_history: bool = True) -> dict[str, Any]:
        sessions = svc.refresh(full_history=full_history)
        primary, folded = svc.partition_home_sessions(sessions, include_folded=False)
        analytics = svc.get_analytics()
        return {
            "version": __version__,
            "host": socket.gethostname(),
            "overview": analytics["overview"],
            "hourly": analytics["hourly"],
            "daily_7d": analytics["daily_7d"],
            "by_model": analytics["by_model"],
            "accounting_notes": analytics["accounting_notes"],
            "projects": [p.to_dict() for p in svc._last_projects],
            "sessions": [_enrich_session(s.to_dict()) for s in sessions],
            "home_session_keys": [s.stable_key for s in primary],
            "folded_online_keys": [s.stable_key for s in folded],
            "refreshed_at_ms": svc._last_refresh_ms,
        }

    @app.get("/api/sessions")
    def list_sessions(
        provider: Optional[str] = Query(default=None),
        project_key: Optional[str] = Query(default=None),
        online_only: bool = False,
        unread_only: bool = False,
        q: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        sessions = svc.refresh(full_history=True)
        out = []
        ql = (q or "").strip().lower()
        for s in sessions:
            if provider and s.provider != provider:
                continue
            if project_key and s.project_key != project_key:
                continue
            if online_only and not s.is_online:
                continue
            if unread_only and not s.is_unread:
                continue
            if ql:
                hay = f"{s.project_name} {s.cwd} {s.session_id} {s.title} {s.latest_summary} {s.git_branch or ''}".lower()
                if ql not in hay:
                    continue
            out.append(_enrich_session(s.to_dict()))
        return {"count": len(out), "sessions": out}

    @app.get("/api/sessions/{provider}/{session_id}")
    def get_session_detail(provider: str, session_id: str) -> dict[str, Any]:
        svc.refresh(full_history=True)
        s = svc.get_session(provider, session_id)
        if not s:
            raise HTTPException(status_code=404, detail="未找到目标会话")
        return _enrich_session(s.to_dict())

    @app.get("/api/sessions/{provider}/{session_id}/messages")
    def get_session_messages(
        provider: str,
        session_id: str,
        limit: int = Query(default=200, ge=1, le=1000),
        before_ordinal: Optional[int] = Query(default=None),
    ) -> dict[str, Any]:
        if not svc._last_sessions:
            svc.refresh(full_history=True)
        s = svc.get_session(provider, session_id)
        if not s:
            svc.refresh(full_history=True)
            s = svc.get_session(provider, session_id)
        msgs, meta = svc.get_messages(provider, session_id, limit=limit, before_ordinal=before_ordinal)
        return {
            "provider": provider,
            "session_id": session_id,
            "session": _enrich_session(s.to_dict()) if s else None,
            "messages": [m.to_dict() for m in msgs],
            "meta": meta,
        }

    @app.post("/api/sessions/{provider}/{session_id}/read")
    def mark_session_read(provider: str, session_id: str, req: MarkReadRequest) -> dict[str, Any]:
        msg_id = req.message_id
        ts_ms = req.timestamp_ms
        ordinal = req.ordinal
        # 若前端未指定具体水位（例如手动点击“标为已读”），取当前会话最新已完成回复水位
        if not msg_id and ts_ms <= 0:
            svc.refresh(full_history=False)
            s = svc.get_session(provider, session_id)
            if not s:
                raise HTTPException(status_code=404, detail="未找到目标会话")
            msg_id = s.latest_completed_msg_id
            ts_ms = s.latest_completed_msg_ts_ms
            ordinal = s.latest_completed_msg_ordinal
        rs = svc.read_state_mgr.mark_read_up_to(
            provider,
            session_id,
            message_id=msg_id,
            timestamp_ms=ts_ms,
            ordinal=ordinal,
            source=req.source or "web:manual",
        )
        return {"ok": True, "read_state": rs.to_dict() if rs else None}

    @app.post("/api/sessions/{provider}/{session_id}/takeover")
    def takeover_session(provider: str, session_id: str, req: TakeoverRequest) -> dict[str, Any]:
        res = takeover_external(svc, provider, session_id, force=req.force)
        return res.to_dict()

    def _orch():
        orch = getattr(svc, "orchestrator", None)
        if orch is None:
            raise HTTPException(status_code=503, detail="当前服务未启用任务编排器")
        return orch

    @app.get("/api/orchestration/graphs")
    def orchestration_list_graphs() -> dict[str, Any]:
        return {"graphs": _orch().list_graphs()}

    @app.post("/api/orchestration/graphs")
    def orchestration_create_graph(req: GraphCreateRequest) -> dict[str, Any]:
        try:
            graph = _orch().create_graph(req.spec, activate=req.activate)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "graph": graph}

    @app.post("/api/orchestration/plan")
    def orchestration_plan_goal(req: OrchestrationPlanRequest) -> dict[str, Any]:
        try:
            graph = _orch().plan_goal(
                req.goal,
                provider=req.provider,
                cwd=req.cwd,
                name=req.name,
                activate=req.activate,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        return {"ok": True, "graph": graph}

    @app.get("/api/orchestration/graphs/{graph_id}")
    def orchestration_get_graph(graph_id: str) -> dict[str, Any]:
        g = _orch().get_graph(graph_id)
        if g is None:
            raise HTTPException(status_code=404, detail="未找到任务图")
        return g

    def _graph_action(graph_id: str, action: str) -> dict[str, Any]:
        orch = _orch()
        try:
            if action == "activate":
                g = orch.activate_graph(graph_id)
            elif action == "pause":
                g = orch.pause_graph(graph_id)
            elif action == "resume":
                g = orch.resume_graph(graph_id)
            elif action == "cancel":
                g = orch.cancel_graph(graph_id)
            else:
                raise ValueError(f"未知动作: {action}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "graph": g}

    @app.post("/api/orchestration/graphs/{graph_id}/activate")
    def orchestration_activate(graph_id: str) -> dict[str, Any]:
        return _graph_action(graph_id, "activate")

    @app.post("/api/orchestration/graphs/{graph_id}/pause")
    def orchestration_pause(graph_id: str) -> dict[str, Any]:
        return _graph_action(graph_id, "pause")

    @app.post("/api/orchestration/graphs/{graph_id}/resume")
    def orchestration_resume(graph_id: str) -> dict[str, Any]:
        return _graph_action(graph_id, "resume")

    @app.post("/api/orchestration/graphs/{graph_id}/cancel")
    def orchestration_cancel(graph_id: str) -> dict[str, Any]:
        return _graph_action(graph_id, "cancel")

    @app.post("/api/orchestration/graphs/{graph_id}/tasks/{task_key}/approve")
    def orchestration_task_approve(graph_id: str, task_key: str) -> dict[str, Any]:
        try:
            task = _orch().approve_task(graph_id, task_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "task": task}

    @app.post("/api/orchestration/graphs/{graph_id}/tasks/{task_key}/reject")
    def orchestration_task_reject(graph_id: str, task_key: str, req: Optional[TaskActionRequest] = None) -> dict[str, Any]:
        try:
            task = _orch().reject_task(graph_id, task_key, reason=(req.reason if req else ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "task": task}

    @app.post("/api/orchestration/graphs/{graph_id}/tasks/{task_key}/retry")
    def orchestration_task_retry(graph_id: str, task_key: str) -> dict[str, Any]:
        try:
            task = _orch().retry_task(graph_id, task_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "task": task}

    @app.post("/api/orchestration/graphs/{graph_id}/tasks/{task_key}/complete")
    def orchestration_task_complete(graph_id: str, task_key: str, req: Optional[TaskActionRequest] = None) -> dict[str, Any]:
        try:
            task = _orch().complete_task(graph_id, task_key, result=(req.result if req else ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "task": task}

    @app.post("/api/orchestration/graphs/{graph_id}/tasks/{task_key}/fail")
    def orchestration_task_fail(graph_id: str, task_key: str, req: Optional[TaskActionRequest] = None) -> dict[str, Any]:
        try:
            task = _orch().fail_task(graph_id, task_key, reason=(req.reason if req else ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "task": task}

    @app.post("/api/orchestration/tick")
    def orchestration_tick() -> dict[str, Any]:
        return {"ok": True, "summary": _orch().tick()}

    def _bot():
        bot = getattr(svc, "control_bot", None)
        if bot is None:
            raise HTTPException(status_code=503, detail="当前服务未启用总控 Bot")
        return bot

    @app.get("/api/bot/messages")
    def bot_messages(limit: int = Query(default=50, ge=1, le=200), session_id: str = "default") -> dict[str, Any]:
        return {"messages": _bot().history(limit=limit, session_id=session_id)}

    @app.post("/api/bot/messages")
    def bot_ask(req: BotAskRequest) -> dict[str, Any]:
        try:
            msg = _bot().ask(
                req.text,
                graph_id=req.graph_id,
                provider=req.provider,
                session_id=req.session_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        return {"ok": True, "message": msg}

    @app.post("/api/bot/messages/{message_id}/confirm")
    def bot_confirm(message_id: int) -> dict[str, Any]:
        try:
            msg = _bot().confirm(message_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "message": msg}

    @app.post("/api/bot/messages/{message_id}/cancel")
    def bot_cancel(message_id: int) -> dict[str, Any]:
        try:
            msg = _bot().cancel(message_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "message": msg}

    @app.get("/api/analytics")
    def get_analytics(
        project_key: Optional[str] = Query(default=None),
        provider: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        if not svc._last_sessions:
            svc.refresh(full_history=True)
        return svc.get_analytics(project_key=project_key, provider=provider)

    @app.get("/api/doctor")
    def get_doctor() -> dict[str, Any]:
        return svc.doctor()

    @app.get("/api/stream")
    async def sse_stream(
        provider: Optional[str] = Query(default=None),
        session_id: Optional[str] = Query(default=None),
    ) -> StreamingResponse:
        """500ms 级增量 SSE 流：可订阅全局看板更新，也可订阅指定会话实时消息。"""

        async def event_gen():
            last_msg_sig = ""
            tick = 0
            while True:
                try:
                    if provider and session_id:
                        msgs, meta = await asyncio.to_thread(
                            svc.get_messages, provider, session_id, limit=200
                        )
                        sig = f"{len(msgs)}:{msgs[-1].message_id if msgs else ''}:{meta.get('status')}:{meta.get('read_state')}"
                        if sig != last_msg_sig or tick % 10 == 0:
                            last_msg_sig = sig
                            payload = {
                                "type": "messages",
                                "provider": provider,
                                "session_id": session_id,
                                "messages": [m.to_dict() for m in msgs],
                                "meta": meta,
                                "ts": int(time.time() * 1000),
                            }
                            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    else:
                        if tick % 3 == 0:
                            sessions = await asyncio.to_thread(svc.refresh, full_history=True)
                            analytics = await asyncio.to_thread(svc.get_analytics)
                            primary, folded = svc.partition_home_sessions(sessions, include_folded=False)
                            payload = {
                                "type": "snapshot",
                                "overview": analytics["overview"],
                                "projects": [p.to_dict() for p in svc._last_projects],
                                "sessions": [_enrich_session(s.to_dict()) for s in sessions],
                                "home_session_keys": [s.stable_key for s in primary],
                                "folded_online_keys": [s.stable_key for s in folded],
                                "ts": int(time.time() * 1000),
                            }
                            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    tick += 1
                    await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    yield f"data: {json.dumps({'type': 'error', 'message': str(exc)}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(1.0)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # 挂载构建好的前端静态资源（若存在）
    dist_dir = static_dir
    if dist_dir is None:
        # 自动定位仓库内的 web/dist
        candidate = Path(__file__).resolve().parents[3] / "web" / "dist"
        if candidate.is_dir():
            dist_dir = candidate

    if dist_dir and dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        index_html = dist_dir / "index.html"

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            target = dist_dir / full_path
            if full_path and target.is_file():
                return FileResponse(str(target))
            return FileResponse(str(index_html))

    return app
