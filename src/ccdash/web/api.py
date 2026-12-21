"""FastAPI + SSE Web Dashboard 后端接口。

安全与边界：
- 默认仅绑定 127.0.0.1，通过 Windows SSH 端口转发访问。
- 不提供不受限制的 Web Shell；需要进入原会话时返回精确、可复制的 PowerShell/SSH/tmux 命令。
- 与 TUI 共享同一 SQLite 已读水位；页面获焦不自动标已读，仅在显式阅读完成或点击标记时推进。
"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import socket
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__
from ..config import CCDashConfig
from ..core.service import CCDashService


class MarkReadRequest(BaseModel):
    message_id: Optional[str] = None
    timestamp_ms: int = 0
    ordinal: int = 0
    source: str = "web:view"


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
) -> FastAPI:
    cfg = config or CCDashConfig.from_env()
    svc = service or CCDashService(cfg)
    ssh_target = os.environ.get("CCDASH_SSH_TARGET", f"{getpass.getuser()}@{socket.gethostname()}")

    app = FastAPI(title="CCDash API", version=__version__)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:18799", "http://localhost:18799", "http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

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
