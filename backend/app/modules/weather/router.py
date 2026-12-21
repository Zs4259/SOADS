"""weather 示例模块 HTTP 层（只做参数校验与调用 service，不写算法）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.contracts.visual import ChartSpec, MapSpec
from app.core.deps import get_context
from app.core.module import PlatformContext

from .service import get_demo_series, get_station_status

router = APIRouter()


@router.get("/demo-series", response_model=ChartSpec, summary="示例雨衰趋势（示例数据）")
def demo_series(
    station_id: str | None = Query(default=None),
    hours: int = Query(default=72, ge=1, le=72),
    ctx: PlatformContext = Depends(get_context),
) -> ChartSpec:
    return get_demo_series(ctx, station_id=station_id, hours=hours)


@router.get("/station-status", response_model=MapSpec, summary="示例站点状态（示例数据）")
def station_status(ctx: PlatformContext = Depends(get_context)) -> MapSpec:
    return get_station_status(ctx)
