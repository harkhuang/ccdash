"""FastAPI + SSE Web Dashboard 后端接口。

安全与边界：
- 默认仅绑定 127.0.0.1，通过 Windows SSH 端口转发私有访问。
- 写接口（向原托管会话发送指令）强制执行：高熵写令牌认证 (X-CCDash-Token) + 同源/回环来源校验 + 防重复提交。
- 不提供不受限制的 Web Shell；禁止 resume、禁止创建副本、禁止启动第二个 Agent。
- 与 TUI 共享同一 SQLite 已读水位；页面获焦不自动标已读，仅在显式阅读完成或点击标记时推进。
"""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import hmac
import html
import json
import os
import secrets
import signal
import socket
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__
from ..config import CCDashConfig
from ..core.service import CCDashService
from ..models import Provider, Session
from ..tmux_ctrl.launcher import find_running_tmux_session_for_sid, start_background_claude_session
from .pty_bridge import bridge_tmux_pty


class MarkReadRequest(BaseModel):
    message_id: Optional[str] = None
    timestamp_ms: int = 0
    ordinal: int = 0
    source: str = "web:view"


class SendMessageRequest(BaseModel):
    text: str
    client_request_id: str


class CreateFolderRequest(BaseModel):
    name: str
    session_id: Optional[str] = None


class UpdateFolderRequest(BaseModel):
    name: Optional[str] = None
    collapsed: Optional[bool] = None
    sort_order: Optional[int] = None


class UpdateSessionMetaRequest(BaseModel):
    custom_title: Optional[str] = None
    folder_id: Optional[str] = None


class LoginRequest(BaseModel):
    password: str


AUTH_COOKIE_NAME = "ccdash_auth"


def _is_trusted_origin(url_value: str, request_host: str = "") -> bool:
    try:
        parsed = urlparse(url_value)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https", "ws", "wss"):
        return False
    host = (parsed.hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    req_host = (request_host or "").strip().lower()
    if req_host and parsed.netloc.lower() == req_host:
        return True
    return False


def _verify_write_security(request: Request, expected_token: str, *, require_token: bool = True) -> None:
    """校验来源与写令牌，阻断跨站请求伪造 (CSRF) 与非授权写入。"""
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        raise HTTPException(status_code=403, detail="拒绝跨站写请求 (Sec-Fetch-Site: cross-site)")

    req_host = request.headers.get("host") or ""
    origin = (request.headers.get("origin") or "").strip()
    if origin and not _is_trusted_origin(origin, req_host):
        raise HTTPException(status_code=403, detail=f"非法请求来源 Origin: {origin}")

    referer = (request.headers.get("referer") or "").strip()
    if referer and not _is_trusted_origin(referer, req_host):
        raise HTTPException(status_code=403, detail=f"非法请求来源 Referer: {referer}")

    if require_token:
        provided = (request.headers.get("x-ccdash-token") or "").strip()
        if not provided or not hmac.compare_digest(provided, expected_token):
            raise HTTPException(status_code=401, detail="写接口身份认证失败：缺少或无效的 X-CCDash-Token")


def _build_entry_command(sess_dict: dict[str, Any], ssh_target: str) -> dict[str, Any]:
    term = sess_dict.get("terminal") or {}
    if sess_dict.get("can_jump") and term.get("tmux_session") and term.get("tmux_socket"):
        sock = term["tmux_socket"]
        tsess = term["tmux_session"]
        pane = term.get("tmux_pane") or ""
        remote_cmd = f"ccdash attach {tsess}"
        ps_cmd = f'ssh -t {ssh_target} "{remote_cmd}"'
        return {
            "can_jump": True,
            "powershell_command": ps_cmd,
            "remote_command": remote_cmd,
            "pane": pane,
            "note": "在任意终端运行该命令即可加入同一个会话（Ctrl-b d 脱离，不会结束会话）",
        }
    prov = sess_dict.get("provider", "claude")
    return {
        "can_jump": False,
        "powershell_command": "",
        "remote_command": prov,
        "pane": None,
        "note": sess_dict.get("jump_reason") or f"该会话未经 ccdash 共享；新开终端直接运行 {prov} 即可共享",
    }


def _load_or_create_write_token(cfg: CCDashConfig) -> str:
    cfg.ensure_dirs()
    tok_file = cfg.data_dir / ".web_write_token"
    try:
        if tok_file.is_file():
            val = tok_file.read_text(encoding="utf-8").strip()
            if len(val) >= 24:
                return val
    except OSError:
        pass
    val = secrets.token_urlsafe(32)
    try:
        tok_file.write_text(val, encoding="utf-8")
        os.chmod(tok_file, 0o600)
    except OSError:
        pass
    return val


def create_app(
    config: Optional[CCDashConfig] = None,
    *,
    service: Optional[CCDashService] = None,
    static_dir: Optional[Path] = None,
    write_token: Optional[str] = None,
    web_password: Optional[str] = None,
) -> FastAPI:
    cfg = config or CCDashConfig.from_env()
    svc = service or CCDashService(cfg)
    ssh_target = os.environ.get("CCDASH_SSH_TARGET", f"{getpass.getuser()}@{socket.gethostname()}")
    api_write_token = write_token or os.environ.get("CCDASH_WEB_WRITE_TOKEN") or _load_or_create_write_token(cfg)
    effective_password = (cfg.web_password if web_password is None else web_password).strip()
    auth_cookie_sig = (
        hmac.new(
            api_write_token.encode("utf-8"),
            f"ccdash-auth:{effective_password}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if effective_password
        else ""
    )

    def _is_authenticated_cookies(cookies: dict[str, str]) -> bool:
        if not effective_password:
            return True
        provided = (cookies.get(AUTH_COOKIE_NAME) or "").strip()
        return bool(provided) and hmac.compare_digest(provided, auth_cookie_sig)

    app = FastAPI(title="CCDash API", version=__version__)
    app.state.write_token = api_write_token
    app.state.password_required = bool(effective_password)
    resume_lock = threading.Lock()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:18799",
            "http://localhost:18799",
            "http://127.0.0.1:18891",
            "http://localhost:18891",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CCDash-Token"],
    )

    _PUBLIC_API_PATHS = {"/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout"}

    @app.middleware("http")
    async def password_auth_middleware(request: Request, call_next):
        if effective_password and request.url.path.startswith("/api/"):
            if request.url.path not in _PUBLIC_API_PATHS and request.method != "OPTIONS":
                if not _is_authenticated_cookies(request.cookies):
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "需要输入访问密码登录", "code": "auth_required"},
                    )
        return await call_next(request)

    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        authed = _is_authenticated_cookies(request.cookies)
        return {
            "password_required": bool(effective_password),
            "authenticated": authed,
            "write_token": api_write_token if authed else None,
        }

    @app.post("/api/auth/login")
    def auth_login(req: LoginRequest) -> JSONResponse:
        if not effective_password:
            return JSONResponse({"ok": True, "password_required": False, "write_token": api_write_token})
        if not hmac.compare_digest((req.password or "").strip(), effective_password):
            return JSONResponse(status_code=401, content={"ok": False, "detail": "访问密码错误"})
        resp = JSONResponse({"ok": True, "password_required": True, "write_token": api_write_token})
        resp.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=auth_cookie_sig,
            httponly=True,
            samesite="lax",
            max_age=30 * 24 * 3600,
            path="/",
        )
        return resp

    @app.post("/api/auth/logout")
    def auth_logout() -> JSONResponse:
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
        return resp

    def _enrich_session(sess_obj: Optional[Session], s_dict: dict[str, Any], *, live_verify: bool = False) -> dict[str, Any]:
        s_dict["entry"] = _build_entry_command(s_dict, ssh_target)
        if sess_obj is not None:
            s_dict["send_capability"] = svc.sender.inspect_send_capability(
                sess_obj, live_verify=live_verify
            ).to_dict()
        return s_dict

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "host": socket.gethostname(),
            "tmux_socket": cfg.tmux_socket,
            "timestamp_ms": int(time.time() * 1000),
        }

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
            "folders": svc.db.list_folders(),
            "projects": [p.to_dict() for p in svc._last_projects],
            "sessions": [_enrich_session(s, s.to_dict(), live_verify=False) for s in sessions],
            "home_session_keys": [s.stable_key for s in primary],
            "folded_online_keys": [s.stable_key for s in folded],
            "refreshed_at_ms": svc._last_refresh_ms,
        }

    @app.get("/api/folders")
    def get_folders() -> dict[str, Any]:
        return {"folders": svc.db.list_folders()}

    @app.post("/api/folders")
    def create_folder(req: CreateFolderRequest, request: Request) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        folder = svc.db.create_folder(req.name)
        if req.session_id:
            svc.db.upsert_session_preference(
                Provider.CLAUDE.value,
                req.session_id,
                folder_id=folder["folder_id"],
            )
        return {"ok": True, "folder": folder, "folders": svc.db.list_folders()}

    @app.patch("/api/folders/{folder_id}")
    def patch_folder(folder_id: str, req: UpdateFolderRequest, request: Request) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        updated = svc.db.update_folder(
            folder_id,
            name=req.name,
            collapsed=req.collapsed,
            sort_order=req.sort_order,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="未找到目标文件夹")
        return {"ok": True, "folder": updated, "folders": svc.db.list_folders()}

    @app.delete("/api/folders/{folder_id}")
    def remove_folder(folder_id: str, request: Request) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        svc.db.delete_folder(folder_id)
        return {"ok": True, "folders": svc.db.list_folders()}

    @app.patch("/api/sessions/{provider}/{session_id}/meta")
    def patch_session_meta(
        provider: str,
        session_id: str,
        req: UpdateSessionMetaRequest,
        request: Request,
    ) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        fields_set = getattr(req, "model_fields_set", set())
        kw: dict[str, Any] = {}
        if "custom_title" in fields_set:
            kw["custom_title"] = req.custom_title or ""
        if "folder_id" in fields_set:
            kw["folder_id"] = req.folder_id
        pref = svc.db.upsert_session_preference(provider, session_id, **kw)
        return {"ok": True, "preference": pref}

    @app.post("/api/sessions/{provider}/{session_id}/trash")
    def trash_session_api(provider: str, session_id: str, request: Request) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        pref = svc.trash_session(provider, session_id)
        return {"ok": True, "preference": pref}

    @app.post("/api/sessions/{provider}/{session_id}/restore")
    def restore_session_api(provider: str, session_id: str, request: Request) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        pref = svc.restore_session(provider, session_id)
        return {"ok": True, "preference": pref}

    @app.delete("/api/sessions/{provider}/{session_id}")
    def delete_session_api(provider: str, session_id: str, request: Request) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        return svc.delete_session_permanently(provider, session_id)

    @app.post("/api/trash/empty")
    def empty_trash_api(request: Request) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=True)
        return svc.empty_trash()

    @app.post("/api/sessions/{provider}/{session_id}/takeover")
    def takeover_session_api(provider: str, session_id: str, request: Request) -> dict[str, Any]:
        """将安装前在旧独立终端中启动的 Claude 会话无缝接管到 CCDash 共享 tmux（保留全部历史上下文）。"""
        _verify_write_security(request, api_write_token, require_token=True)
        if provider != Provider.CLAUDE.value:
            raise HTTPException(status_code=400, detail="仅支持 Claude 会话")

        with resume_lock:
            existing = find_running_tmux_session_for_sid(cfg, session_id)
            if existing:
                exists, _ = svc.tmux.has_session(existing)
                if exists:
                    return {"ok": True, "tmux_session": existing, "already_shared": True}

            svc.refresh(full_history=False)
            s = svc.get_session(provider, session_id)
            if s is None:
                svc.refresh(full_history=True)
                s = svc.get_session(provider, session_id)
            if s is None:
                raise HTTPException(status_code=404, detail="未找到目标会话")

            if s.is_online and s.runtime is not None and not s.can_jump:
                live_proc = svc.verify_live_process(s.runtime.pid, s.runtime.proc_start)
                if live_proc is not None:
                    try:
                        os.kill(live_proc.pid, signal.SIGTERM)
                    except OSError:
                        pass
                    for _ in range(20):
                        if svc.verify_live_process(live_proc.pid, live_proc.proc_start) is None:
                            break
                        time.sleep(0.1)
                    if svc.verify_live_process(live_proc.pid, live_proc.proc_start) is not None:
                        try:
                            os.kill(live_proc.pid, signal.SIGKILL)
                        except OSError:
                            pass
                        time.sleep(0.1)

            spawned = start_background_claude_session(
                cfg,
                ["--resume", session_id],
                cwd=s.cwd,
            )
            if not spawned:
                raise HTTPException(status_code=500, detail="接管启动共享终端失败，请确认本机 claude 与 tmux 可执行")
            svc.refresh(full_history=False)
            return {"ok": True, "tmux_session": spawned}

    @app.get("/api/sessions")
    def list_sessions(
        provider: Optional[str] = Query(default=None),
        project_key: Optional[str] = Query(default=None),
        online_only: bool = False,
        unread_only: bool = False,
        replyable_only: bool = False,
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
            enriched = _enrich_session(s, s.to_dict(), live_verify=False)
            if replyable_only and not (enriched.get("send_capability") or {}).get("can_send"):
                continue
            out.append(enriched)
        return {"count": len(out), "sessions": out}

    @app.get("/api/sessions/{provider}/{session_id}")
    def get_session_detail(provider: str, session_id: str) -> dict[str, Any]:
        svc.refresh(full_history=True)
        s = svc.get_session(provider, session_id)
        if not s:
            raise HTTPException(status_code=404, detail="未找到目标会话")
        return _enrich_session(s, s.to_dict(), live_verify=True)

    @app.get("/api/sessions/{provider}/{session_id}/send-check")
    def check_session_send(provider: str, session_id: str) -> dict[str, Any]:
        svc.refresh(full_history=False)
        s = svc.get_session(provider, session_id)
        if not s:
            svc.refresh(full_history=True)
            s = svc.get_session(provider, session_id)
        cap = svc.sender.inspect_send_capability(s, live_verify=True)
        return {
            "provider": provider,
            "session_id": session_id,
            "send_capability": cap.to_dict(),
        }

    @app.get("/api/sessions/{provider}/{session_id}/dispatches")
    def get_session_dispatches(provider: str, session_id: str) -> dict[str, Any]:
        msgs, meta = svc.get_messages(provider, session_id, limit=200)
        dispatches = svc.sender.reconcile_dispatches(
            provider, session_id, msgs, str(meta.get("status") or "")
        )
        return {"provider": provider, "session_id": session_id, "dispatches": dispatches}

    @app.post("/api/sessions/{provider}/{session_id}/send")
    def send_session_message(
        provider: str,
        session_id: str,
        req: SendMessageRequest,
        request: Request,
    ):
        """经身份认证、来源校验、防重复提交和五重安全检查后，向原始托管会话投递指令。"""
        _verify_write_security(request, api_write_token, require_token=True)
        body, status_code = svc.sender.send_message(
            provider=provider,
            session_id=session_id,
            text=req.text,
            client_request_id=req.client_request_id,
        )
        return JSONResponse(content=body, status_code=status_code)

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
        dispatches = svc.sender.reconcile_dispatches(
            provider, session_id, msgs, str(meta.get("status") or "")
        )
        send_cap = svc.sender.inspect_send_capability(s, live_verify=True).to_dict() if s else None
        return {
            "provider": provider,
            "session_id": session_id,
            "session": _enrich_session(s, s.to_dict(), live_verify=False) if s else None,
            "messages": [m.to_dict() for m in msgs],
            "meta": meta,
            "dispatches": dispatches,
            "send_capability": send_cap,
        }

    @app.post("/api/sessions/{provider}/{session_id}/read")
    def mark_session_read(
        provider: str,
        session_id: str,
        req: MarkReadRequest,
        request: Request,
    ) -> dict[str, Any]:
        _verify_write_security(request, api_write_token, require_token=False)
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

    @app.websocket("/api/sessions/{provider}/{session_id}/pty")
    async def session_pty_ws(
        websocket: WebSocket,
        provider: str,
        session_id: str,
        cols: int = Query(default=120),
        rows: int = Query(default=36),
        token: str = Query(default=""),
    ) -> None:
        """原生 Claude 终端双向同步 WebSocket：直接 attach 到同一共享 tmux 会话。"""
        req_host = websocket.headers.get("host") or ""
        origin = (websocket.headers.get("origin") or "").strip()
        if origin and not _is_trusted_origin(origin, req_host):
            await websocket.close(code=4403)
            return

        if not _is_authenticated_cookies(websocket.cookies):
            await websocket.close(code=4401)
            return

        provided_tok = (token or websocket.headers.get("x-ccdash-token") or "").strip()
        if not provided_tok or not hmac.compare_digest(provided_tok, api_write_token):
            await websocket.close(code=4401)
            return

        if provider != Provider.CLAUDE.value:
            await websocket.close(code=4400)
            return

        def _locate_or_resume_tmux_session() -> tuple[Optional[str], str]:
            with resume_lock:
                # 1. 优先检查是否已在共享 tmux 中运行
                direct = find_running_tmux_session_for_sid(cfg, session_id)
                if direct:
                    exists, _ = svc.tmux.has_session(direct)
                    if exists:
                        return direct, ""

                svc.refresh(full_history=False)
                s = svc.get_session(provider, session_id)
                if s is None:
                    svc.refresh(full_history=True)
                    s = svc.get_session(provider, session_id)
                if s is None:
                    return None, "未找到该会话"

                if s.latest_completed_msg_id or s.latest_completed_msg_ts_ms > 0:
                    svc.read_state_mgr.mark_read_up_to(
                        provider,
                        session_id,
                        message_id=s.latest_completed_msg_id,
                        timestamp_ms=s.latest_completed_msg_ts_ms,
                        ordinal=s.latest_completed_msg_ordinal,
                        source="web:pty",
                    )

                # 2. 已在线且在共享 tmux 中 -> 直接接入同一终端
                if s.is_online and s.runtime is not None:
                    live_proc = svc.verify_live_process(s.runtime.pid, s.runtime.proc_start)
                    if live_proc is not None:
                        if s.can_jump and s.terminal.tmux_session:
                            exists, _ = svc.tmux.has_session(s.terminal.tmux_session)
                            if exists:
                                return s.terminal.tmux_session, ""
                        return None, "该会话正在其他独立终端窗口运行中"

                # 3. 历史已关闭会话 -> 自动在原工程目录无感恢复原生 `claude --resume <sid>`，打开即是原生对话框
                if not s.is_unlinked and s.can_read:
                    spawned = start_background_claude_session(
                        cfg,
                        ["--resume", session_id],
                        cwd=s.cwd,
                        cols=cols,
                        rows=rows,
                    )
                    if spawned:
                        return spawned, ""

                return None, "当前无法打开该会话终端"

        tmux_sess, err_reason = await asyncio.to_thread(_locate_or_resume_tmux_session)
        await websocket.accept()
        if not tmux_sess:
            await websocket.send_text(
                json.dumps({"type": "error", "message": err_reason}, ensure_ascii=False)
            )
            await websocket.close(code=4404)
            return

        await bridge_tmux_pty(
            websocket,
            svc.tmux,
            tmux_sess,
            initial_cols=cols,
            initial_rows=rows,
        )

    @app.get("/api/analytics")
    def get_analytics(
        project_key: Optional[str] = Query(default=None),
        provider: Optional[str] = Query(default=None),
        folder_id: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        if not svc._last_sessions:
            svc.refresh(full_history=True)
        return svc.get_analytics(project_key=project_key, provider=provider, folder_id=folder_id)

    @app.get("/api/stream")
    async def sse_stream(
        provider: Optional[str] = Query(default=None),
        session_id: Optional[str] = Query(default=None),
    ) -> StreamingResponse:
        """500ms 级增量 SSE 流：可订阅全局看板更新，也可订阅指定会话实时消息与发送回执。"""

        async def event_gen():
            last_msg_sig = ""
            last_snap_sig = ""
            tick = 0
            while True:
                try:
                    if provider and session_id:
                        def _poll_session():
                            msgs, meta = svc.get_messages(provider, session_id, limit=200)
                            dispatches = svc.sender.reconcile_dispatches(
                                provider, session_id, msgs, str(meta.get("status") or "")
                            )
                            s_obj = svc.get_session(provider, session_id)
                            cap_dict = (
                                svc.sender.inspect_send_capability(s_obj, live_verify=(tick % 2 == 0)).to_dict()
                                if s_obj is not None
                                else None
                            )
                            return msgs, meta, dispatches, cap_dict

                        msgs, meta, dispatches, cap_dict = await asyncio.to_thread(_poll_session)
                        last_m = msgs[-1] if msgs else None
                        dsp_sig = ",".join(
                            f"{d['dispatch_id']}:{d['status']}:{d['updated_at_ms']}" for d in dispatches[:4]
                        )
                        cap_sig = f"{cap_dict.get('can_send')}:{cap_dict.get('code')}" if cap_dict else "none"
                        sig = (
                            f"{len(msgs)}:{last_m.message_id if last_m else ''}:"
                            f"{len(last_m.text) if last_m else 0}:{last_m.is_complete if last_m else ''}:"
                            f"{meta.get('status')}:{meta.get('status_reason')}:{meta.get('read_state')}:"
                            f"{dsp_sig}:{cap_sig}"
                        )
                        if sig != last_msg_sig:
                            last_msg_sig = sig
                            payload = {
                                "type": "messages",
                                "provider": provider,
                                "session_id": session_id,
                                "messages": [m.to_dict() for m in msgs],
                                "meta": meta,
                                "dispatches": dispatches,
                                "send_capability": cap_dict,
                                "ts": int(time.time() * 1000),
                            }
                            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        elif tick % 20 == 0:
                            yield ": ping\n\n"
                    else:
                        if tick % 4 == 0:
                            def _poll_global():
                                sessions = svc.refresh(full_history=True)
                                analytics = svc.get_analytics()
                                folders = svc.db.list_folders()
                                primary, folded = svc.partition_home_sessions(sessions, include_folded=False)
                                enriched = [_enrich_session(s, s.to_dict(), live_verify=False) for s in sessions]
                                return sessions, analytics, folders, primary, folded, enriched

                            sessions, analytics, folders, primary, folded, enriched = await asyncio.to_thread(_poll_global)
                            ov = analytics["overview"]
                            fld_sig = ",".join(f"{f['folder_id']}:{f['name']}:{int(f['collapsed'])}" for f in folders)
                            snap_sig = (
                                f"{len(sessions)}:{ov['today_tokens']}:{ov['online_sessions']}:"
                                f"{ov['working_count']}:{ov['waiting_count']}:{ov['unread_count']}:{fld_sig}:"
                                f"{','.join(s['stable_key'] + ':' + s['status'] + ':' + ('1' if s['is_unread'] else '0') + ':' + ('1' if s.get('is_trashed') else '0') + ':' + (s.get('folder_id') or '') + ':' + (s.get('custom_title') or '') for s in enriched[:60])}"
                            )
                            if snap_sig != last_snap_sig:
                                last_snap_sig = snap_sig
                                payload = {
                                    "type": "snapshot",
                                    "overview": ov,
                                    "folders": folders,
                                    "projects": [p.to_dict() for p in svc._last_projects],
                                    "sessions": enriched,
                                    "home_session_keys": [s.stable_key for s in primary],
                                    "folded_online_keys": [s.stable_key for s in folded],
                                    "ts": int(time.time() * 1000),
                                }
                                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                            elif tick % 20 == 0:
                                yield ": ping\n\n"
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

    # 挂载构建好的前端静态资源（支持离线包 CCDASH_WEB_DIST、工作目录与源码仓库）
    dist_dir = static_dir
    if dist_dir is None:
        env_dist = os.environ.get("CCDASH_WEB_DIST", "").strip()
        candidates = []
        if env_dist:
            candidates.append(Path(env_dist).expanduser())
        candidates.append(Path.cwd() / "web" / "dist")
        candidates.append(Path(__file__).resolve().parents[3] / "web" / "dist")
        for candidate in candidates:
            if candidate.is_dir():
                dist_dir = candidate
                break

    if dist_dir and dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        index_html = dist_dir / "index.html"

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str, request: Request):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            if index_html.is_file():
                page = index_html.read_text(encoding="utf-8")
                if _is_authenticated_cookies(request.cookies):
                    token_meta = (
                        '<meta name="ccdash-write-token" content="'
                        + html.escape(api_write_token, quote=True)
                        + '" />'
                    )
                    if "</head>" in page:
                        page = page.replace("</head>", token_meta + "</head>", 1)
                return HTMLResponse(
                    content=page,
                    headers={
                        "Cache-Control": "no-cache, no-store, must-revalidate",
                        "Pragma": "no-cache",
                        "Expires": "0",
                    },
                )
            raise HTTPException(status_code=404, detail="Frontend build not found")

    return app
