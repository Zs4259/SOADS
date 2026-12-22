"""weather 告警提供者：阈值来自 config/modules/weather.yaml；真实模式只读缓存/已落盘结果。"""

from __future__ import annotations

from app.contracts.alert import Alert
from app.core.module import PlatformContext

from .service import build_alerts_for_ctx


def collect_alerts(ctx: PlatformContext) -> list[Alert]:
    return build_alerts_for_ctx(ctx)
