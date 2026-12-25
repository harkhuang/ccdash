"""CCDash 全局路径与运行时配置。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CCDashConfig:
    """支持通过环境变量覆盖，便于隔离测试。"""

    home_dir: Path
    data_dir: Path
    db_path: Path
    managed_dir: Path
    jump_log_path: Path
    claude_dir: Path
    codex_dir: Path
    tmux_socket: str
    desk_session_name: str
    web_host: str
    web_port: int
    refresh_interval_ms: int
    message_poll_ms: int
    orchestration_interval_ms: int = 1000
    web_token: str = ""
    web_clients_dir: Path | None = None

    @classmethod
    def from_env(cls) -> "CCDashConfig":
        home_dir = Path(os.environ.get("CCDASH_USER_HOME", os.path.expanduser("~"))).resolve()
        data_dir = Path(
            os.environ.get("CCDASH_DATA_DIR", str(home_dir / ".local" / "share" / "ccdash"))
        ).resolve()
        claude_dir = Path(
            os.environ.get("CCDASH_CLAUDE_DIR", str(home_dir / ".claude"))
        ).resolve()
        codex_dir = Path(
            os.environ.get("CCDASH_CODEX_DIR", str(home_dir / ".codex"))
        ).resolve()
        tmux_socket = os.environ.get("CCDASH_TMUX_SOCKET", "ccdash").strip() or "ccdash"
        desk_session_name = os.environ.get("CCDASH_DESK_SESSION", "ccdash-desk").strip() or "ccdash-desk"
        web_host = os.environ.get("CCDASH_WEB_HOST", "127.0.0.1").strip() or "127.0.0.1"
        web_port = int(os.environ.get("CCDASH_WEB_PORT", "18799"))
        refresh_interval_ms = int(os.environ.get("CCDASH_REFRESH_MS", "1500"))
        message_poll_ms = int(os.environ.get("CCDASH_MESSAGE_POLL_MS", "500"))
        orchestration_interval_ms = int(os.environ.get("CCDASH_ORCH_INTERVAL_MS", "1000"))
        web_token = os.environ.get("CCDASH_WEB_TOKEN", "").strip()

        return cls(
            home_dir=home_dir,
            data_dir=data_dir,
            db_path=data_dir / "ccdash.sqlite",
            managed_dir=data_dir / "managed",
            jump_log_path=data_dir / "jump.log",
            claude_dir=claude_dir,
            codex_dir=codex_dir,
            tmux_socket=tmux_socket,
            desk_session_name=desk_session_name,
            web_host=web_host,
            web_port=web_port,
            refresh_interval_ms=refresh_interval_ms,
            message_poll_ms=message_poll_ms,
            orchestration_interval_ms=orchestration_interval_ms,
            web_token=web_token,
            web_clients_dir=data_dir / "web_clients",
        )

    @property
    def resolved_web_clients_dir(self) -> Path:
        return self.web_clients_dir or (self.data_dir / "web_clients")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.managed_dir.mkdir(parents=True, exist_ok=True)
        self.resolved_web_clients_dir.mkdir(parents=True, exist_ok=True)
