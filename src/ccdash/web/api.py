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
import hmac
import html
import json
import os
import secrets
import socket
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__
from ..config import CCDashConfig
from ..core.service import CCDashService
from ..models import Session


class MarkReadRequest(BaseModel):
    message_id: Optional[str] = None
    timestamp_ms: int = 0
    ordinal: int = 0
    source: str = "web:view"


class SendMessageRequest(BaseModel):
    text: str
    client_request_id: str


def _is_loopback_origin(url_value: str) -> bool:
    try:
        parsed = urlparse(url_value)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _verify_write_security(request: Request, expected_token: str, *, require_token: bool = True) -> None:
    """校验来源与写令牌，阻断跨站请求伪造 (CSRF) 与非授权写入。"""
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        raise HTTPException(status_code=403, detail="拒绝跨站写请求 (Sec-Fetch-Site: cross-site)")

    origin = (request.headers.get("origin") or "").strip()
    if origin and not _is_loopback_origin(origin):
        raise HTTPException(status_code=403, detail=f"非法请求来源 Origin: {origin}")

    referer = (request.headers.get("referer") or "").strip()
    if referer and not _is_loopback_origin(referer):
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
        remote_cmd = f"tmux -L {sock} attach-session -t ={tsess}"
        ps_cmd = f'ssh -t {ssh_target} "{remote_cmd}"'
        return {
            "can_jump": True,
            "powershell_command": ps_cmd,
            "remote_command": remote_cmd,
            "pane": pane,
            "note": "在 PowerShell 运行该命令即可直接进入原始终端（按 F12 可随时切回共享 DASH）",
        }
    prov = sess_dict.get("provider", "claude")
    return {
        "can_jump": False,
        "powershell_command": f'ssh -t {ssh_target} "ccdash"',
        "remote_command": f"ccdash start {prov}",
        "pane": None,
        "note": sess_dict.get("jump_reason") or f"当前会话为只读；新会话请用 ccdash start {prov} 启动以支持直达",
    }


def create_app(
    config: Optional[CCDashConfig] = None,
    *,
    service: Optional[CCDashService] = None,
    static_dir: Optional[Path] = None,
    write_token: Optional[str] = None,
) -> FastAPI:
    cfg = config or CCDashConfig.from_env()
    svc = service or CCDashService(cfg)
    ssh_target = os.environ.get("CCDASH_SSH_TARGET", f"{getpass.getuser()}@{socket.gethostname()}")
    api_write_token = write_token or os.environ.get("CCDASH_WEB_WRITE_TOKEN") or secrets.token_urlsafe(32)

    app = FastAPI(title="CCDash API", version=__version__)
    app.state.write_token = api_write_token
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
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-CCDash-Token"],
    )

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
            "projects": [p.to_dict() for p in svc._last_projects],
            "sessions": [_enrich_session(s, s.to_dict(), live_verify=False) for s in sessions],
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
                                primary, folded = svc.partition_home_sessions(sessions, include_folded=False)
                                enriched = [_enrich_session(s, s.to_dict(), live_verify=False) for s in sessions]
                                return sessions, analytics, primary, folded, enriched

                            sessions, analytics, primary, folded, enriched = await asyncio.to_thread(_poll_global)
                            ov = analytics["overview"]
                            snap_sig = (
                                f"{len(sessions)}:{ov['today_tokens']}:{ov['online_sessions']}:"
                                f"{ov['working_count']}:{ov['waiting_count']}:{ov['unread_count']}:"
                                f"{','.join(s['stable_key'] + ':' + s['status'] + ':' + ('1' if s['is_unread'] else '0') + ':' + ('1' if (s.get('send_capability') or {}).get('can_send') else '0') for s in enriched[:40])}"
                            )
                            if snap_sig != last_snap_sig:
                                last_snap_sig = snap_sig
                                payload = {
                                    "type": "snapshot",
                                    "overview": ov,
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
            if index_html.is_file():
                page = index_html.read_text(encoding="utf-8")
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
