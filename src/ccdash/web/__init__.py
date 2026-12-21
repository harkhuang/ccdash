"""CCDash Web 后端（FastAPI + SSE，默认仅监听 127.0.0.1）。"""

from .api import create_app

__all__ = ["create_app"]
