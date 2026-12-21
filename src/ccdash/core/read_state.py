"""单调持久化已读未读计算与更新引擎。

核心规则：
- 未读只基于最新已完成回复、后续真实用户输入与已读水位判断。
- 允许自动确认已读：阅读到最新完成回复后返回、跳转原会话核验成功（仅确认跳转前快照）、用户后续真实输入、手动 M。
- 禁止自动确认已读：看板启动/重连、自动刷新、AI 进入 idle、浏览诊断详情、跳转失败、F12 返回本身、Web 获焦。
- 跨天、重启、并发打开均不丢失、不回退。
"""

from __future__ import annotations

from typing import Optional

from ..db import CCDashDB
from ..models import ReadState


def compute_unread(
    *,
    latest_completed_msg_id: Optional[str],
    latest_completed_msg_ts_ms: int,
    latest_completed_msg_ordinal: int,
    latest_real_user_ts_ms: int,
    read_state: Optional[ReadState],
) -> bool:
    """判断会话是否存在未读完成回复。"""
    if not latest_completed_msg_id or latest_completed_msg_ts_ms <= 0:
        return False
    # 若用户在最新完成回复之后已发送新的真实输入，则上一轮视为已确认
    if latest_real_user_ts_ms > latest_completed_msg_ts_ms:
        return False
    if read_state is None:
        return True
    # 同一条消息 ID 或已读水位 >= 最新完成回复水位 -> 已读
    if read_state.read_message_id and read_state.read_message_id == latest_completed_msg_id:
        return False
    if (read_state.read_timestamp_ms, read_state.read_ordinal) >= (
        latest_completed_msg_ts_ms,
        latest_completed_msg_ordinal,
    ):
        return False
    return True


class ReadStateManager:
    def __init__(self, db: CCDashDB):
        self.db = db

    def get(self, provider: str, session_id: str) -> Optional[ReadState]:
        return self.db.get_read_state(provider, session_id)

    def get_all(self) -> dict[tuple[str, str], ReadState]:
        return self.db.get_all_read_states()

    def mark_read_up_to(
        self,
        provider: str,
        session_id: str,
        *,
        message_id: Optional[str],
        timestamp_ms: int,
        ordinal: int,
        source: str,
    ) -> Optional[ReadState]:
        """按指定消息水位单调推进已读位置（可用于查看至第 N 条或跳转前快照）。"""
        if timestamp_ms <= 0 and ordinal <= 0 and not message_id:
            return self.get(provider, session_id)
        return self.db.advance_read_state(
            provider,
            session_id,
            message_id=message_id,
            timestamp_ms=max(0, int(timestamp_ms)),
            ordinal=max(0, int(ordinal)),
            updated_by=source,
        )
