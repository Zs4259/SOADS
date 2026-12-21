"""weather 摘要提供者：只读 fixture/缓存，不触发全量算法。"""

from __future__ import annotations

from app.contracts.summary import SituationSummary
from app.core.module import PlatformContext

from .service import build_demo_summary


def build_summary(ctx: PlatformContext) -> SituationSummary:
    if not ctx.demo_mode:
        return SituationSummary.unavailable(
            module_id="weather",
            module_title="气象态势",
            as_of_utc=ctx.now_utc,
            reason="示例模块仅在演示模式提供数据",
        )
    return build_demo_summary(ctx)
