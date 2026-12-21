"""CCDash 终端工作台 TUI 包。"""

from .app import CCDashTUI
from .input_parser import ClickArbitrator, InputEvent, StreamInputParser
from .renderer import HitMap, HitRegion, TUIRenderer

__all__ = [
    "CCDashTUI",
    "ClickArbitrator",
    "HitMap",
    "HitRegion",
    "InputEvent",
    "StreamInputParser",
    "TUIRenderer",
]
