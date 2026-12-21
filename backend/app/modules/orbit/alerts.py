"""orbit 告警提供者：只读最近结果缓存/fixture，级别蓝→info / 黄→watch / 橙→warning / 红→critical。"""
from __future__ import annotations

from app.contracts.alert import Alert
from app.core.module import PlatformContext

from .service import build_alerts_for_ctx


def collect_alerts(ctx: PlatformContext) -> list[Alert]:
    return build_alerts_for_ctx(ctx)
