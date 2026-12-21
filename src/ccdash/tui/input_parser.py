"""原始终端输入流解析器与每终端独立单/双击仲裁器。

特性：
- 完整支持 tmux 守卫转发的原子 OSC-777 来源封包：\x1b]777;ccdash;<kind>;<client_tty>;<arg1>;<arg2>\x07
- 健壮处理拆包（跨 read 边界）、粘包（单次 read 多条封包）、异常/截断序列与非法坐标。
- 同时兼容直接终端 SGR 鼠标 (\x1b[<btn;x;yM/m) 及标准 ANSI 键盘序列与 UTF-8 中文输入。
- 单/双击仲裁按 (source_client, page, target_key, region) 严格隔离，绝不将两个不同终端的点击合成双击。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

OSC_PREFIX = b"\x1b]777;ccdash;"
SGR_MOUSE_RE = re.compile(rb"^\x1b\[<(\d+);(\d+);(\d+)([Mm])")
CSI_KEY_MAP: dict[bytes, str] = {
    b"\x1b[A": "UP",
    b"\x1b[B": "DOWN",
    b"\x1b[C": "RIGHT",
    b"\x1b[D": "LEFT",
    b"\x1b[H": "HOME",
    b"\x1b[F": "END",
    b"\x1b[1~": "HOME",
    b"\x1b[4~": "END",
    b"\x1b[5~": "PGUP",
    b"\x1b[6~": "PGDN",
    b"\x1b[Z": "SHIFT_TAB",
    b"\x1b[24~": "F12",
    b"\x1bOH": "HOME",
    b"\x1bOF": "END",
}


@dataclass
class InputEvent:
    kind: str                 # "key" | "mouse_down" | "mouse_up" | "wheel_up" | "wheel_down" | "invalid"
    key: str = ""             # 键盘字符或键名，如 "J", "N", "UP", "ENTER", "ESC", "TAB"
    x: int = 0                # 0-based 视觉列坐标
    y: int = 0                # 0-based 行坐标
    source_client: str = ""   # 经 tmux 原子传递的 #{client_tty}；直连模式为空字符串
    raw_error: str = ""       # 异常/被拒序列诊断


class StreamInputParser:
    """增量字节流解析器，支持拆包与粘包。"""

    MAX_OSC_LEN = 512

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[InputEvent]:
        if not data:
            return []
        self._buf.extend(data)
        events: list[InputEvent] = []

        while self._buf:
            b0 = self._buf[0]

            # 1. ESC 开头：OSC-777 封包、SGR 鼠标、CSI 方向/功能键 或独立 Esc
            if b0 == 0x1B:
                if len(self._buf) == 1:
                    # 单独的 ESC（若调用方在超时后 flush，可由 flush_escape 取出）
                    break

                b1 = self._buf[1]
                # 1a. OSC 序列 \x1b]...
                if b1 == ord("]"):
                    bel = self._buf.find(b"\x07", 2)
                    st = self._buf.find(b"\x1b\\", 2)
                    end_pos = -1
                    end_len = 0
                    if bel != -1 and (st == -1 or bel < st):
                        end_pos, end_len = bel, 1
                    elif st != -1:
                        end_pos, end_len = st, 2

                    if end_pos == -1:
                        if len(self._buf) > self.MAX_OSC_LEN:
                            # 超长畸形序列，丢弃并上报 invalid
                            del self._buf[:2]
                            events.append(InputEvent(kind="invalid", raw_error="OSC 序列超长被丢弃"))
                            continue
                        # 拆包尚未收齐，等待下一次 feed
                        break

                    frame = bytes(self._buf[:end_pos])
                    del self._buf[: end_pos + end_len]
                    ev = self._parse_osc_frame(frame)
                    if ev is not None:
                        events.append(ev)
                    continue

                # 1b. CSI 序列 \x1b[...
                if b1 == ord("["):
                    if len(self._buf) == 2:
                        break
                    # SGR 鼠标 \x1b[<btn;x;yM/m
                    if self._buf[2] == ord("<"):
                        m_idx = -1
                        for i in range(3, min(len(self._buf), 48)):
                            if self._buf[i] in (ord("M"), ord("m")):
                                m_idx = i
                                break
                        if m_idx == -1:
                            if len(self._buf) >= 48:
                                del self._buf[:3]
                                events.append(InputEvent(kind="invalid", raw_error="畸形 SGR 鼠标序列"))
                                continue
                            break
                        seq = bytes(self._buf[: m_idx + 1])
                        del self._buf[: m_idx + 1]
                        ev = self._parse_sgr_mouse(seq)
                        if ev:
                            events.append(ev)
                        continue

                    # 常规 CSI 按键，直到末字节 0x40..0x7E
                    end_i = -1
                    for i in range(2, min(len(self._buf), 24)):
                        if 0x40 <= self._buf[i] <= 0x7E:
                            end_i = i
                            break
                    if end_i == -1:
                        if len(self._buf) >= 24:
                            del self._buf[:2]
                            continue
                        break
                    seq = bytes(self._buf[: end_i + 1])
                    del self._buf[: end_i + 1]
                    kname = CSI_KEY_MAP.get(seq)
                    if kname:
                        events.append(InputEvent(kind="key", key=kname))
                    continue

                # 1c. SS3 序列 \x1bO...
                if b1 == ord("O"):
                    if len(self._buf) < 3:
                        break
                    seq = bytes(self._buf[:3])
                    del self._buf[:3]
                    kname = CSI_KEY_MAP.get(seq)
                    if kname:
                        events.append(InputEvent(kind="key", key=kname))
                    continue

                # 1d. 未知 ESC 组合，视为单独 ESC
                del self._buf[:1]
                events.append(InputEvent(kind="key", key="ESC"))
                continue

            # 2. 控制字符与普通 ASCII / UTF-8 字符
            if b0 in (0x0D, 0x0A):
                del self._buf[:1]
                events.append(InputEvent(kind="key", key="ENTER"))
                continue
            if b0 == 0x09:
                del self._buf[:1]
                events.append(InputEvent(kind="key", key="TAB"))
                continue
            if b0 in (0x7F, 0x08):
                del self._buf[:1]
                events.append(InputEvent(kind="key", key="BACKSPACE"))
                continue
            if b0 == 0x03:
                del self._buf[:1]
                events.append(InputEvent(kind="key", key="CTRL_C"))
                continue
            if b0 < 0x20:
                del self._buf[:1]
                continue

            # UTF-8 多字节字符（中文等）
            if b0 < 0x80:
                ch = chr(b0)
                del self._buf[:1]
                events.append(InputEvent(kind="key", key=ch))
                continue

            # 判断 UTF-8 期望字节长度
            if (b0 & 0xE0) == 0xC0:
                need = 2
            elif (b0 & 0xF0) == 0xE0:
                need = 3
            elif (b0 & 0xF8) == 0xF0:
                need = 4
            else:
                del self._buf[:1]
                continue

            if len(self._buf) < need:
                # 多字节 UTF-8 拆包，等待剩余字节
                break
            chunk = bytes(self._buf[:need])
            del self._buf[:need]
            try:
                ch = chunk.decode("utf-8")
                events.append(InputEvent(kind="key", key=ch))
            except UnicodeDecodeError:
                pass

        return events

    def flush_pending_escape(self) -> list[InputEvent]:
        """当超时没有后续字节时，将缓冲中孤立的 ESC 字节作为 ESC 按键发出。"""
        if bytes(self._buf) == b"\x1b":
            self._buf.clear()
            return [InputEvent(kind="key", key="ESC")]
        return []

    def _parse_osc_frame(self, frame: bytes) -> Optional[InputEvent]:
        if not frame.startswith(OSC_PREFIX):
            return None
        body = frame[len(OSC_PREFIX) :].decode("utf-8", errors="replace")
        parts = body.split(";")
        if len(parts) < 3:
            return InputEvent(kind="invalid", raw_error=f"OSC 字段不足: {body}")
        code, client_tty, arg1 = parts[0], parts[1].strip(), parts[2]
        arg2 = parts[3] if len(parts) >= 4 else "0"
        # 严格校验来源客户端格式（必须为有效 tty 路径，禁止空值或未展开的 tmux 占位符）
        if not client_tty or "#{" in client_tty or not client_tty.startswith("/dev/"):
            return InputEvent(kind="invalid", raw_error=f"无效来源终端标识: {client_tty!r}")

        if code == "k":
            if arg1 not in ("J", "N"):
                return InputEvent(kind="invalid", raw_error=f"未知来源按键: {arg1!r}")
            return InputEvent(kind="key", key=arg1, source_client=client_tty)

        if code in ("md", "mu", "wu", "wd"):
            if len(parts) < 4:
                return InputEvent(kind="invalid", raw_error=f"鼠标 OSC 缺少坐标: {body}")
            try:
                x = int(arg1)
                y = int(arg2)
            except ValueError:
                return InputEvent(kind="invalid", raw_error=f"非法鼠标坐标: ({arg1}, {arg2})")
            if x < 0 or y < 0:
                return InputEvent(kind="invalid", raw_error=f"负鼠标坐标: ({x}, {y})")
            kind_map = {
                "md": "mouse_down",
                "mu": "mouse_up",
                "wu": "wheel_up",
                "wd": "wheel_down",
            }
            return InputEvent(kind=kind_map[code], x=x, y=y, source_client=client_tty)

        return InputEvent(kind="invalid", raw_error=f"未知 OSC 动作码: {code!r}")

    def _parse_sgr_mouse(self, seq: bytes) -> Optional[InputEvent]:
        m = SGR_MOUSE_RE.match(seq)
        if not m:
            return InputEvent(kind="invalid", raw_error="SGR 鼠标解析失败")
        btn = int(m.group(1))
        x = max(0, int(m.group(2)) - 1)  # SGR 为 1-based，统一转 0-based
        y = max(0, int(m.group(3)) - 1)
        action = m.group(4)
        if btn == 64:
            return InputEvent(kind="wheel_up", x=x, y=y, source_client="")
        if btn == 65:
            return InputEvent(kind="wheel_down", x=x, y=y, source_client="")
        if (btn & 0x03) == 0:
            kind = "mouse_down" if action == b"M" else "mouse_up"
            return InputEvent(kind=kind, x=x, y=y, source_client="")
        return None


@dataclass
class PendingClick:
    source_client: str
    page: str
    region_kind: str
    target_key: str
    provider: str
    session_id: str
    project_key: str
    ts: float


@dataclass
class ResolvedMouseAction:
    action_type: str          # "single_click" | "double_click"
    source_client: str
    page: str
    region_kind: str
    target_key: str
    provider: str
    session_id: str
    project_key: str


class ClickArbitrator:
    """区分正文/项目名单击与双击，并保证不同来源终端绝不错误合成双击。

    规则：
    - 仅 `body` 与 `project_row` 参与单击/双击延迟区分；按钮与状态标签由调用方即时触发。
    - 两次点击必须满足：同一 source_client、同一 page、同一 target_key、同一 region_kind 且间隔 <= threshold_s。
    - 双击触发后立刻取消挂起的单击，避免先打开消息页并误标已读再跳走。
    """

    def __init__(self, double_click_window_s: float = 0.30):
        self.window_s = double_click_window_s
        # 按 source_client 独立跟踪按下与待定单击
        self._mouse_down: dict[str, tuple[str, str, str]] = {}
        self._pending: dict[str, PendingClick] = {}

    def record_down(self, source_client: str, page: str, region_kind: str, target_key: str) -> None:
        self._mouse_down[source_client] = (page, region_kind, target_key)

    def handle_up(
        self,
        *,
        source_client: str,
        page: str,
        region_kind: str,
        target_key: str,
        provider: str = "",
        session_id: str = "",
        project_key: str = "",
        now: Optional[float] = None,
    ) -> Optional[ResolvedMouseAction]:
        """处理抬起事件；若命中有效双击则立即返回 double_click，否则挂起等待超时发出 single_click。"""
        t = now if now is not None else time.monotonic()
        # 校验按下与抬起匹配同一区域与目标（防拖动误触）
        down = self._mouse_down.pop(source_client, None)
        if down is not None and down != (page, region_kind, target_key):
            return None

        prev = self._pending.get(source_client)
        if (
            prev is not None
            and (t - prev.ts) <= self.window_s
            and prev.page == page
            and prev.region_kind == region_kind
            and prev.target_key == target_key
        ):
            # 命中双击：立刻销毁挂起单击，确保只触发一次动作
            self._pending.pop(source_client, None)
            return ResolvedMouseAction(
                action_type="double_click",
                source_client=source_client,
                page=page,
                region_kind=region_kind,
                target_key=target_key,
                provider=provider,
                session_id=session_id,
                project_key=project_key,
            )

        # 挂起为待定单击
        self._pending[source_client] = PendingClick(
            source_client=source_client,
            page=page,
            region_kind=region_kind,
            target_key=target_key,
            provider=provider,
            session_id=session_id,
            project_key=project_key,
            ts=t,
        )
        return None

    def flush_due(self, now: Optional[float] = None) -> list[ResolvedMouseAction]:
        """到期未等到第二次点击的挂起项，作为 single_click 发出。"""
        t = now if now is not None else time.monotonic()
        ready: list[ResolvedMouseAction] = []
        expired_keys: list[str] = []
        for client, p in self._pending.items():
            if (t - p.ts) >= self.window_s:
                expired_keys.append(client)
                ready.append(
                    ResolvedMouseAction(
                        action_type="single_click",
                        source_client=p.source_client,
                        page=p.page,
                        region_kind=p.region_kind,
                        target_key=p.target_key,
                        provider=p.provider,
                        session_id=p.session_id,
                        project_key=p.project_key,
                    )
                )
        for k in expired_keys:
            self._pending.pop(k, None)
        return ready

    def cancel_client(self, source_client: str) -> None:
        self._pending.pop(source_client, None)
        self._mouse_down.pop(source_client, None)
