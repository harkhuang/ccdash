"""托管会话登记表（由 `ccdash start claude|codex` 写入，并与 /proc 交叉核验）。"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from .proc_scan import ProcInfo


@dataclass
class ManagedRecord:
    provider: str
    pid: int
    proc_start: str
    tmux_socket: str
    tmux_session: str
    tmux_window: str
    tmux_pane: str
    pane_tty: str
    cwd: str
    started_at_ms: int
    session_id: Optional[str] = None
    record_path: Optional[str] = None


class ManagedRegistry:
    def __init__(self, managed_dir: Path):
        self.managed_dir = Path(managed_dir)
        self.managed_dir.mkdir(parents=True, exist_ok=True)

    def _record_file(self, provider: str, pid: int, proc_start: str) -> Path:
        return self.managed_dir / f"{provider}_{pid}_{proc_start}.json"

    def write(self, rec: ManagedRecord) -> Path:
        self.managed_dir.mkdir(parents=True, exist_ok=True)
        path = self._record_file(rec.provider, rec.pid, rec.proc_start)
        tmp = path.with_suffix(".json.tmp")
        payload = asdict(rec)
        payload.pop("record_path", None)
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        rec.record_path = str(path)
        return path

    def load_all(self, live_procs: Optional[dict[int, ProcInfo]] = None) -> list[ManagedRecord]:
        if not self.managed_dir.is_dir():
            return []
        records: list[ManagedRecord] = []
        now_ms = int(time.time() * 1000)
        for p in sorted(self.managed_dir.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                rec = ManagedRecord(
                    provider=str(data["provider"]),
                    pid=int(data["pid"]),
                    proc_start=str(data["proc_start"]),
                    tmux_socket=str(data["tmux_socket"]),
                    tmux_session=str(data["tmux_session"]),
                    tmux_window=str(data["tmux_window"]),
                    tmux_pane=str(data["tmux_pane"]),
                    pane_tty=str(data["pane_tty"]),
                    cwd=str(data.get("cwd", "")),
                    started_at_ms=int(data.get("started_at_ms", 0)),
                    session_id=data.get("session_id"),
                    record_path=str(p),
                )
            except Exception:
                continue

            if live_procs is not None:
                proc = live_procs.get(rec.pid)
                if proc is None or str(proc.proc_start) != str(rec.proc_start):
                    # 超过 10 秒的已退出登记自动清理
                    if now_ms - rec.started_at_ms > 10_000:
                        try:
                            p.unlink(missing_ok=True)
                        except Exception:
                            pass
                    continue
            records.append(rec)
        return records
