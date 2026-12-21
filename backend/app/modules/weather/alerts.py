"""weather 告警提供者：阈值来自 config/modules/weather.yaml。"""

from __future__ import annotations

from app.contracts.alert import Alert
from app.core.module import PlatformContext

from .service import build_demo_alerts


def collect_alerts(ctx: PlatformContext) -> list[Alert]:
    if not ctx.demo_mode:
        return []
    return build_demo_alerts(ctx)
