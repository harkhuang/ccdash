"""WebSocket <-> Linux PTY <-> `tmux -L ccdash` 实时双向终端桥接引擎。

核心设计：
1. 对等客户端（Peer Client）：每个网页终端连接分配独立 Linux PTY 执行
   `tmux -u -L <socket> attach-session -t =<target_session>`，与本地/SSH 终端共享同一 tmux 会话。
2. 帧协议分离：
   - Binary Frame：原始终端 UTF-8 / ANSI 字节流（零 Base64 开销，避免多字节中文跨 chunk 截断）。
   - Text JSON Frame：控制信令（resize / mode / ping / peers / ready / exit / error）。
3. 退出与 F12 隔离：连接期间将 slave_tty 登记到 `web_clients/`，目标进程退出时 Web 端正常收到
   EOF 通知而非被误切入 `ccdash-desk` TUI 看板。
4. 安全防护：强制校验 WebSocket `Origin` 防跨站劫持（CSWSH），支持 `CCDASH_WEB_TOKEN` 鉴权。
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import hmac
import json
import os
import pty
import re
import signal
import struct
import subprocess
import termios
import time
from typing import TYPE_CHECKING, Any, Mapping, Optional
from urllib.parse import urlparse

from fastapi import WebSocket, WebSocketDisconnect

from ..config import CCDashConfig

if TYPE_CHECKING:
    from ..core.service import CCDashService

AUTH_COOKIE_NAME = "ccdash_auth"
_VALID_SESSION_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "testserver"}


def compute_auth_digest(token: str) -> str:
    return hmac.new(token.encode("utf-8"), b"ccdash-web-auth-v1", hashlib.sha256).hexdigest()


def is_request_authenticated(
    cfg: CCDashConfig,
    cookies: Mapping[str, str],
    headers: Mapping[str, str],
    query_token: str = "",
) -> bool:
    expected_token = (cfg.web_token or "").strip()
    if not expected_token:
        return True

    cookie_val = (cookies.get(AUTH_COOKIE_NAME) or "").strip()
    if cookie_val and hmac.compare_digest(cookie_val, compute_auth_digest(expected_token)):
        return True

    hdr_tok = (headers.get("x-ccdash-token") or "").strip()
    if not hdr_tok:
        auth_hdr = (headers.get("authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            hdr_tok = auth_hdr[7:].strip()
    if hdr_tok and hmac.compare_digest(hdr_tok, expected_token):
        return True

    q_tok = (query_token or "").strip()
    if q_tok and hmac.compare_digest(q_tok, expected_token):
        return True

    return False


def verify_websocket_origin(ws: WebSocket) -> bool:
    """防御跨站 WebSocket 劫持（CSWSH）：浏览器发起的 WS 必须与当前 Host 同源（或本机开发端口）。"""
    origin = (ws.headers.get("origin") or "").strip()
    if not origin:
        return True
    host = (ws.headers.get("host") or "").strip().lower()
    try:
        parsed = urlparse(origin)
        origin_netloc = (parsed.netloc or "").strip().lower()
        origin_hostname = (parsed.hostname or "").strip().lower()
    except Exception:
        return False

    if not origin_netloc:
        return False
    if origin_netloc == host:
        return True

    host_only = host.split(":")[0].strip()
    if origin_hostname in _LOCAL_HOSTS and host_only in _LOCAL_HOSTS:
        return True
    return False


def _clamp_dim(val: int, lo: int, hi: int, default: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _set_winsize(fd: int, rows: int, cols: int) -> None:
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except OSError:
        pass


def _write_all_nonblocking(fd: int, data: bytes) -> None:
    mv = memoryview(data)
    offset = 0
    total = len(mv)
    retries = 0
    while offset < total:
        try:
            written = os.write(fd, mv[offset:])
            if written <= 0:
                break
            offset += written
            retries = 0
        except BlockingIOError:
            retries += 1
            if retries > 50:
                break
            time.sleep(0.002)
        except OSError:
            break


class TerminalBridgeManager:
    """管理所有活跃的 Web <-> PTY <-> tmux 实时终端连接。"""

    def __init__(self, service: "CCDashService", *, config: Optional[CCDashConfig] = None):
        self.service = service
        self.config = config or getattr(service, "config", None)

    def _collect_peers(self, target_session: str, self_tty: str) -> list[dict[str, Any]]:
        ctrl = self.service.tmux
        clients = ctrl.list_clients()
        web_map = getattr(ctrl, "load_web_clients", lambda: {})()
        peers: list[dict[str, Any]] = []
        for c in clients.values():
            if c.client_session != target_session:
                continue
            wmeta = web_map.get(c.client_tty)
            peers.append(
                {
                    "client_tty": c.client_tty,
                    "source": "web" if wmeta is not None else "cli",
                    "width": c.width,
                    "height": c.height,
                    "pid": c.pid,
                    "is_self": c.client_tty == self_tty,
                    "readonly": bool(wmeta.get("readonly", False)) if wmeta else False,
                }
            )
        return peers

    async def handle_websocket(
        self,
        websocket: WebSocket,
        target_session: str,
        *,
        cols: int = 120,
        rows: int = 36,
        readonly: bool = False,
        spectator_size: bool = False,
    ) -> None:
        target = (target_session or "").strip()
        if not target or not _VALID_SESSION_RE.match(target):
            await websocket.close(code=4400)
            return

        ctrl = self.service.tmux
        exists, err = await asyncio.to_thread(ctrl.has_session, target)
        if err or not exists:
            await websocket.accept()
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "error",
                        "message": err or f"目标共享终端 `{target}` 不存在或已退出",
                    },
                    ensure_ascii=False,
                )
            )
            await websocket.close(code=4404)
            return

        await asyncio.to_thread(ctrl.configure_server_bindings)
        await websocket.accept()

        init_cols = _clamp_dim(cols, 20, 500, 120)
        init_rows = _clamp_dim(rows, 6, 200, 36)

        master_fd, slave_fd = pty.openpty()
        slave_tty = ""
        proc: Optional[subprocess.Popen] = None
        loop = asyncio.get_running_loop()
        out_queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=256)
        reader_active = False

        state = {
            "readonly": bool(readonly),
            "spectator_size": bool(spectator_size),
            "cols": init_cols,
            "rows": init_rows,
        }

        def _pause_reader() -> None:
            nonlocal reader_active
            if reader_active:
                try:
                    loop.remove_reader(master_fd)
                except Exception:
                    pass
                reader_active = False

        def _resume_reader() -> None:
            nonlocal reader_active
            if not reader_active and master_fd >= 0:
                try:
                    loop.add_reader(master_fd, _on_pty_readable)
                    reader_active = True
                except Exception:
                    pass

        def _on_pty_readable() -> None:
            try:
                chunk = os.read(master_fd, 32768)
            except BlockingIOError:
                return
            except OSError:
                _pause_reader()
                try:
                    out_queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
                return
            if not chunk:
                _pause_reader()
                try:
                    out_queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
                return
            try:
                out_queue.put_nowait(chunk)
                if out_queue.full():
                    _pause_reader()
            except asyncio.QueueFull:
                _pause_reader()

        try:
            slave_tty = os.ttyname(slave_fd)
            _set_winsize(slave_fd, init_rows, init_cols)
            os.set_blocking(master_fd, False)

            if hasattr(ctrl, "register_web_client"):
                ctrl.register_web_client(
                    slave_tty,
                    bridge_pid=os.getpid(),
                    target_session=target,
                    readonly=state["readonly"],
                )

            env = dict(os.environ)
            env.pop("TMUX", None)
            env.pop("TMUX_PANE", None)
            env["TERM"] = "xterm-256color"
            env["COLORTERM"] = "truecolor"
            if not env.get("LANG"):
                env["LANG"] = "C.UTF-8"

            def _preexec() -> None:
                os.setsid()
                try:
                    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
                except OSError:
                    pass

            cmd = [ctrl.tmux_bin, "-u", "-L", ctrl.socket, "attach-session", "-t", f"={target}"]
            proc = subprocess.Popen(
                cmd,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
                preexec_fn=_preexec,
                env=env,
            )
            os.close(slave_fd)
            slave_fd = -1

            _resume_reader()

            await websocket.send_text(
                json.dumps(
                    {
                        "type": "ready",
                        "tmux_socket": ctrl.socket,
                        "tmux_session": target,
                        "client_tty": slave_tty,
                        "cols": init_cols,
                        "rows": init_rows,
                        "readonly": state["readonly"],
                        "spectator_size": state["spectator_size"],
                    },
                    ensure_ascii=False,
                )
            )

            stop_event = asyncio.Event()

            async def _pty_to_ws() -> None:
                try:
                    while not stop_event.is_set():
                        chunk = await out_queue.get()
                        if chunk is None:
                            break
                        if not out_queue.empty():
                            buf = bytearray(chunk)
                            eof_hit = False
                            while not out_queue.empty() and len(buf) < 65536:
                                nxt = out_queue.get_nowait()
                                if nxt is None:
                                    eof_hit = True
                                    break
                                buf.extend(nxt)
                            chunk = bytes(buf)
                            if eof_hit:
                                await websocket.send_bytes(chunk)
                                break
                        _resume_reader()
                        await websocket.send_bytes(chunk)
                finally:
                    stop_event.set()

            async def _ws_to_pty() -> None:
                try:
                    while not stop_event.is_set():
                        msg = await websocket.receive()
                        mtype = msg.get("type")
                        if mtype == "websocket.disconnect":
                            break
                        raw_bytes = msg.get("bytes")
                        if raw_bytes is not None:
                            if not state["readonly"] and raw_bytes:
                                await asyncio.to_thread(_write_all_nonblocking, master_fd, raw_bytes)
                            continue
                        raw_text = msg.get("text")
                        if not raw_text:
                            continue
                        try:
                            ctrl_msg = json.loads(raw_text)
                        except Exception:
                            if not state["readonly"]:
                                await asyncio.to_thread(
                                    _write_all_nonblocking, master_fd, raw_text.encode("utf-8", errors="replace")
                                )
                            continue

                        kind = ctrl_msg.get("type")
                        if kind == "input":
                            if not state["readonly"]:
                                data = str(ctrl_msg.get("data") or "")
                                if data:
                                    await asyncio.to_thread(
                                        _write_all_nonblocking, master_fd, data.encode("utf-8", errors="replace")
                                    )
                        elif kind == "resize":
                            c = _clamp_dim(ctrl_msg.get("cols"), 20, 500, state["cols"])
                            r = _clamp_dim(ctrl_msg.get("rows"), 6, 200, state["rows"])
                            state["cols"] = c
                            state["rows"] = r
                            if not state["spectator_size"]:
                                _set_winsize(master_fd, r, c)
                        elif kind == "mode":
                            if "readonly" in ctrl_msg:
                                state["readonly"] = bool(ctrl_msg["readonly"])
                            if "spectator_size" in ctrl_msg:
                                state["spectator_size"] = bool(ctrl_msg["spectator_size"])
                                if not state["spectator_size"]:
                                    _set_winsize(master_fd, state["rows"], state["cols"])
                            if hasattr(ctrl, "register_web_client") and slave_tty:
                                ctrl.register_web_client(
                                    slave_tty,
                                    bridge_pid=os.getpid(),
                                    target_session=target,
                                    readonly=state["readonly"],
                                )
                            await websocket.send_text(
                                json.dumps(
                                    {
                                        "type": "mode",
                                        "readonly": state["readonly"],
                                        "spectator_size": state["spectator_size"],
                                    }
                                )
                            )
                        elif kind == "ping":
                            await websocket.send_text(
                                json.dumps({"type": "pong", "ts": ctrl_msg.get("ts", 0)})
                            )
                except WebSocketDisconnect:
                    pass
                finally:
                    stop_event.set()

            async def _peer_monitor() -> None:
                last_sig = ""
                await asyncio.sleep(0.15)
                while not stop_event.is_set():
                    try:
                        peers = await asyncio.to_thread(self._collect_peers, target, slave_tty)
                        sig = json.dumps(peers, sort_keys=True)
                        if sig != last_sig:
                            last_sig = sig
                            await websocket.send_text(
                                json.dumps(
                                    {
                                        "type": "peers",
                                        "tmux_session": target,
                                        "self_tty": slave_tty,
                                        "peers": peers,
                                    },
                                    ensure_ascii=False,
                                )
                            )
                    except Exception:
                        pass
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=1.5)
                    except asyncio.TimeoutError:
                        continue

            tasks = [
                asyncio.create_task(_pty_to_ws()),
                asyncio.create_task(_ws_to_pty()),
                asyncio.create_task(_peer_monitor()),
            ]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            stop_event.set()
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            rc = proc.poll() if proc else None
            if rc is not None:
                try:
                    await websocket.send_text(
                        json.dumps({"type": "exit", "code": rc, "tmux_session": target})
                    )
                except Exception:
                    pass
        finally:
            _pause_reader()
            if slave_tty and hasattr(ctrl, "unregister_web_client"):
                ctrl.unregister_web_client(slave_tty)
            if slave_fd >= 0:
                try:
                    os.close(slave_fd)
                except OSError:
                    pass
            if master_fd >= 0:
                try:
                    os.close(master_fd)
                except OSError:
                    pass
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                try:
                    await asyncio.to_thread(proc.wait, 0.4)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            try:
                await websocket.close()
            except Exception:
                pass
