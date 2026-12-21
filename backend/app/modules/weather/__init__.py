"""气象态势模块（A，示例/契约演示实现；真实气象算法不在此示例内）。"""

from __future__ import annotations

from typing import Any

from app.core.module import Module

from .alerts import collect_alerts
from .router import router
from .summary import build_summary


def _health() -> dict[str, Any]:
    return {"demo_fixture_ready": True}


MODULE = Module(
    id="weather",
    title="气象态势",
    owner="A",
    version="0.1.0",
    router=router,
    summary=build_summary,
    alerts=collect_alerts,
    health=_health,
)
