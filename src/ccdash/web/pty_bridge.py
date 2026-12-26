"""原生 PTY <-> WebSocket 实时终端桥接。

通过在服务端分配真实伪终端 (PTY) 执行 `tmux -u -L <socket> -f /dev/null attach-session -t =<tmux_session>`，
让 Web 端 xterm.js 与本地 Terminal 共享完全一致的原生 Claude Code 交互界面：
- 二进制字节流直通，避免 UTF-8 多字节中文/框线在 read 边界被截断产生乱码
- TIOCSWINSZ 动态同步尺寸，配合 tmux `window-size latest` 实现多端切换自适应重绘
- WebSocket 断开仅脱离当前 Web client，绝不终止后台正在运行的 Claude 进程
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import os
import pty
import signal
import struct
import subprocess
import termios
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

from ..tmux_ctrl.server import TmuxController


def set_pty_winsize(fd: int, rows: int, cols: int) -> None:
    safe_rows = max(5, min(int(rows or 36), 250))
    safe_cols = max(20, min(int(cols or 120), 500))
    winsize = struct.pack("HHHH", safe_rows, safe_cols, 0, 0)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)


def _child_MakeControllingTty() -> None:
    os.setsid()
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


async def _write_all_nonblocking(fd: int, data: bytes) -> None:
    view = memoryview(data)
    offset = 0
    total = len(data)
    while offset < total:
        try:
            written = os.write(fd, view[offset:])
            if written <= 0:
                await asyncio.sleep(0.005)
                continue
            offset += written
        except BlockingIOError:
            await asyncio.sleep(0.005)
        except InterruptedError:
            continue


async def bridge_tmux_pty(
    websocket: WebSocket,
    tmux: TmuxController,
    tmux_session: str,
    *,
    initial_cols: int = 120,
    initial_rows: int = 36,
) -> None:
    """将已通过鉴权并 accept 的 WebSocket 桥接到指定 tmux_session。"""
    tmux.configure_server()

    master_fd, slave_fd = pty.openpty()
    proc: Optional[subprocess.Popen[bytes]] = None
    loop = asyncio.get_running_loop()
    reader_registered = False

    try:
        set_pty_winsize(slave_fd, initial_rows, initial_cols)

        env = tmux.build_client_env(
            {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        )
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        lang = env.get("LANG", "")
        if "utf-8" not in lang.lower() and "utf8" not in lang.lower():
            env["LANG"] = "C.UTF-8"

        cmd = tmux._base_cmd() + ["attach-session", "-t", f"={tmux_session}"]
        proc = subprocess.Popen(
            cmd,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            preexec_fn=_child_MakeControllingTty,
            close_fds=True,
            env=env,
        )
        os.close(slave_fd)
        slave_fd = -1

        os.set_blocking(master_fd, False)
        set_pty_winsize(master_fd, initial_rows, initial_cols)

        out_queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue()

        def _on_pty_readable() -> None:
            nonlocal reader_registered
            while True:
                try:
                    chunk = os.read(master_fd, 32768)
                except BlockingIOError:
                    return
                except OSError as exc:
                    if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                        return
                    if reader_registered:
                        loop.remove_reader(master_fd)
                        reader_registered = False
                    out_queue.put_nowait(None)
                    return

                if not chunk:
                    if reader_registered:
                        loop.remove_reader(master_fd)
                        reader_registered = False
                    out_queue.put_nowait(None)
                    return
                out_queue.put_nowait(chunk)

        loop.add_reader(master_fd, _on_pty_readable)
        reader_registered = True

        async def _pty_to_ws() -> None:
            while True:
                first = await out_queue.get()
                if first is None:
                    try:
                        await websocket.send_text(
                            json.dumps({"type": "exit", "reason": "终端会话已结束或已脱离"}, ensure_ascii=False)
                        )
                    except Exception:
                        pass
                    return

                # 合并已在队列中的相邻块，兼顾极低延迟与高频刷屏吞吐
                buf = bytearray(first)
                while len(buf) < 65536 and not out_queue.empty():
                    nxt = out_queue.get_nowait()
                    if nxt is None:
                        await websocket.send_bytes(bytes(buf))
                        try:
                            await websocket.send_text(
                                json.dumps({"type": "exit", "reason": "终端会话已结束或已脱离"}, ensure_ascii=False)
                            )
                        except Exception:
                            pass
                        return
                    buf.extend(nxt)

                await websocket.send_bytes(bytes(buf))

        async def _ws_to_pty() -> None:
            while True:
                msg = await websocket.receive()
                mtype = msg.get("type")
                if mtype == "websocket.disconnect":
                    return

                raw_bytes = msg.get("bytes")
                if raw_bytes:
                    await _write_all_nonblocking(master_fd, raw_bytes)
                    continue

                raw_text = msg.get("text")
                if raw_text:
                    try:
                        ctrl = json.loads(raw_text)
                    except Exception:
                        await _write_all_nonblocking(master_fd, raw_text.encode("utf-8"))
                        continue

                    if not isinstance(ctrl, dict):
                        continue
                    ctype = ctrl.get("type")
                    if ctype == "resize":
                        try:
                            cols = int(ctrl.get("cols") or 120)
                            rows = int(ctrl.get("rows") or 36)
                            if ctrl.get("force"):
                                # 触发 SIGWINCH 让 tmux window-size=latest 立即切到当前聚焦的 Web 终端尺寸
                                set_pty_winsize(master_fd, rows, max(20, cols - 1))
                            set_pty_winsize(master_fd, rows, cols)
                        except Exception:
                            pass
                    elif ctype == "input":
                        data_str = ctrl.get("data")
                        if isinstance(data_str, str) and data_str:
                            await _write_all_nonblocking(master_fd, data_str.encode("utf-8"))
                    elif ctype == "ping":
                        await websocket.send_text('{"type":"pong"}')

        tasks = [
            asyncio.create_task(_pty_to_ws()),
            asyncio.create_task(_ws_to_pty()),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for t in done:
            try:
                t.result()
            except (WebSocketDisconnect, asyncio.CancelledError):
                pass
            except Exception:
                pass
    finally:
        if reader_registered:
            try:
                loop.remove_reader(master_fd)
            except Exception:
                pass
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
        if proc is not None:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGHUP)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                for _ in range(10):
                    if proc.poll() is not None:
                        break
                    await asyncio.sleep(0.03)
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass
