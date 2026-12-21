"""orbit 摘要提供者：只读最近结果缓存/fixture，3 秒内返回，不触发全量算法。"""
from __future__ import annotations

from app.contracts.summary import SituationSummary
from app.core.module import PlatformContext

from .service import build_summary_for_ctx


def build_summary(ctx: PlatformContext) -> SituationSummary:
    return build_summary_for_ctx(ctx)
