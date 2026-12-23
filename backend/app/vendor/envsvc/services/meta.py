"""统一响应 meta 构造。"""
from __future__ import annotations

from ..domain.models import ResponseMeta, SourceInfo
from ..domain.units import UNITS


def build_meta(
    *,
    request_id: str,
    primary_source: str | None,
    sources: list[SourceInfo],
    stale: bool = False,
    degraded: bool = False,
    cache: str | None = None,
    warnings: list[str] | None = None,
) -> ResponseMeta:
    unique_warnings: list[str] = []
    for warning in warnings or []:
        if warning and warning not in unique_warnings:
            unique_warnings.append(warning)
    return ResponseMeta(
        request_id=request_id,
        primary_source=primary_source,
        sources=sources,
        stale=stale,
        degraded=degraded,
        cache=cache,
        units=dict(UNITS),
        warnings=unique_warnings,
    )
