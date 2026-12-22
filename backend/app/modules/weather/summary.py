"""weather 摘要提供者：demo 走 fixture；真实模式读缓存/已落盘结果（无缓存时抓取一次），不触发全量算法。"""

from __future__ import annotations

from app.contracts.summary import SituationSummary
from app.core.module import PlatformContext

from .service import build_summary_for_ctx


def build_summary(ctx: PlatformContext) -> SituationSummary:
    return build_summary_for_ctx(ctx)
