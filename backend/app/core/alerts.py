"""告警聚合：校验 / 去重 / 有效期过滤 / 排序（阈值不在底座）。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Iterable

from pydantic import ValidationError

from app.contracts.alert import Alert, deep_link_matches
from app.contracts.common import SEVERITIES
from app.contracts.platform import AlertCounts
from app.core.module import Module, PlatformContext
from app.core.registry import ProviderTimeout, run_providers

logger = logging.getLogger("soads.alerts")

SEVERITY_RANK: dict[str, int] = {"critical": 0, "warning": 1, "watch": 2, "info": 3}


def normalize_alerts(entries: Iterable[tuple[str, Any]], now: datetime) -> list[Alert]:
    """entries: (提供模块 ID, Alert 或 dict)。返回有效、去重、排序后的告警。"""
    by_id: dict[str, Alert] = {}
    for module_id, raw in entries:
        try:
            alert = raw if isinstance(raw, Alert) else Alert.model_validate(raw)
        except ValidationError as exc:
            logger.warning(
                "丢弃不合规告警 module=%s reason=%s",
                module_id,
                "; ".join(str(e.get("msg", "")) for e in exc.errors()[:3]),
            )
            continue
        if alert.module_id != module_id:
            alert = alert.model_copy(update={"module_id": module_id})
        if not deep_link_matches(alert.deep_link, module_id):
            logger.warning(
                "丢弃告警 module=%s id=%s：deep_link 必须以 /m/%s 开头",
                module_id,
                alert.id,
                module_id,
            )
            continue
        existing = by_id.get(alert.id)
        if existing is None or alert.raised_at_utc > existing.raised_at_utc:
            by_id[alert.id] = alert

    active = [a for a in by_id.values() if a.valid_from_utc <= now < a.valid_to_utc]
    # 稳定排序两次：先 raised_at 倒序，再按级别；同级保持时间倒序
    active.sort(key=lambda a: a.raised_at_utc, reverse=True)
    active.sort(key=lambda a: SEVERITY_RANK.get(a.severity, 99))
    return active


def collect_alerts(modules: Iterable[Module], ctx: PlatformContext, timeout_s: float = 3.0) -> list[Alert]:
    mods = [m for m in modules if m.alerts is not None]
    providers = {m.id: (lambda m=m: m.alerts(ctx)) for m in mods}  # type: ignore[misc]
    results = run_providers(providers, timeout_s=timeout_s)
    entries: list[tuple[str, Any]] = []
    for module in mods:
        res = results.get(module.id)
        if isinstance(res, ProviderTimeout):
            logger.warning("模块告警提供者超时 module=%s", module.id)
            continue
        if isinstance(res, BaseException):
            logger.warning(
                "模块告警提供者异常 module=%s error=%s", module.id, type(res).__name__
            )
            continue
        if res is None:
            continue
        if not isinstance(res, (list, tuple)):
            logger.warning("忽略模块告警：返回值不是列表 module=%s", module.id)
            continue
        for raw in res:
            entries.append((module.id, raw))
    return normalize_alerts(entries, ctx.now_utc)


def count_by_severity(alerts: Iterable[Alert]) -> AlertCounts:
    counts: dict[str, int] = {s: 0 for s in SEVERITIES}
    for alert in alerts:
        counts[alert.severity] += 1
    return AlertCounts(**counts)


def filter_alerts(
    alerts: Iterable[Alert], module_id: str | None = None, severity: str | None = None
) -> list[Alert]:
    return [
        a
        for a in alerts
        if (module_id is None or a.module_id == module_id)
        and (severity is None or a.severity == severity)
    ]
