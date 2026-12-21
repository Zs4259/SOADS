"""轨道预警模块（C）：空间天气监测、轨道衰减分析与 SGP4 接近预警。"""

from __future__ import annotations

from typing import Any

from app.core.module import Module

from .alerts import collect_alerts
from .router import router
from .summary import build_summary


def _health() -> dict[str, Any]:
    from .service import _load_fixture  # noqa: PLC0415

    fixture = _load_fixture()
    return {"demo_fixture_ready": bool(fixture.get("snapshot")), "module": "orbit"}


MODULE = Module(
    id="orbit",
    title="轨道预警",
    owner="C",
    version="0.1.0",
    router=router,
    summary=build_summary,
    alerts=collect_alerts,
    health=_health,
)
