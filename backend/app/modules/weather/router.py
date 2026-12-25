"""weather 模块 HTTP 层（参数校验 + 调 service，不写算法、不直接访问上游）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response

from app.contracts.visual import ChartSpec
from app.core.deps import get_context
from app.core.module import PlatformContext

from .schemas import ExtremeWarningsResponse, Metric, RadarFrames, WeatherOverview
from .service import (
    build_series,
    get_basemap_tile,
    get_extreme_warnings,
    get_overview,
    get_radar_frames,
    get_radar_tile,
    refresh_overview,
)

router = APIRouter()


@router.get("/overview", response_model=WeatherOverview, summary="气象态势总览（站点实况 + 24h 预报峰值 + 地图）")
def overview(ctx: PlatformContext = Depends(get_context)) -> WeatherOverview:
    return get_overview(ctx)


@router.post("/refresh", response_model=WeatherOverview, summary="手动补数据：忽略缓存重新抓取实况与预报")
def refresh(ctx: PlatformContext = Depends(get_context)) -> WeatherOverview:
    return refresh_overview(ctx)


@router.get("/series", response_model=ChartSpec, summary="站点降雨率/阵风/Ka 雨衰趋势（ChartSpec 单 Y 轴）")
def series(
    station_id: str | None = Query(default=None, description="站点 ID（缺省取主数据第一个站点）"),
    metric: Metric = Query(default="rain_rate", description="rain_rate | wind_gust | rain_fade"),
    antenna_id: str | None = Query(
        default=None,
        description="Ka 雨衰选用的天线（仅 KA/KAS；缺省取启用 Ka 天线中最坏情况）",
    ),
    elevation_deg: float | None = Query(
        default=None,
        ge=5,
        le=90,
        description="Ka 雨衰仰角（度，5~90；缺省读取配置假设值）",
    ),
    ctx: PlatformContext = Depends(get_context),
) -> ChartSpec:
    return build_series(
        ctx,
        station_id,
        metric,
        antenna_id=antenna_id,
        elevation_deg=elevation_deg,
    )


@router.get("/radar/frames", response_model=RadarFrames, summary="雷达帧列表（RainViewer，经后端代理）")
def radar_frames(ctx: PlatformContext = Depends(get_context)) -> RadarFrames:
    return get_radar_frames(ctx)


@router.get(
    "/radar/tiles/{frame_id}/{z}/{x}/{y}",
    summary="雷达瓦片代理（RainViewer PNG）",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
def radar_tile(
    frame_id: int,
    z: int,
    x: int,
    y: int,
    ctx: PlatformContext = Depends(get_context),
) -> Response:
    content, _ctype = get_radar_tile(ctx, frame_id, z, x, y)
    return Response(content=content, media_type="image/png", headers={"Cache-Control": "public, max-age=300"})


@router.get(
    "/radar/basemap/{z}/{x}/{y}",
    summary="雷达底图瓦片代理（Esri，JPEG）",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
)
def basemap_tile(
    z: int,
    x: int,
    y: int,
    ctx: PlatformContext = Depends(get_context),
) -> Response:
    content, ctype = get_basemap_tile(ctx, z, x, y)
    return Response(
        content=content,
        media_type=ctype or "image/jpeg",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/extreme-warnings", response_model=ExtremeWarningsResponse,
            summary="极端天气预警（中央气象台 NMC 预警信号；仅关注地区 + 极端类型白名单）")
def extreme_warnings(ctx: PlatformContext = Depends(get_context)) -> ExtremeWarningsResponse:
    return get_extreme_warnings(ctx)


@router.post("/extreme-warnings/refresh", response_model=ExtremeWarningsResponse,
             summary="刷新极端天气预警（忽略缓存重新抓取 NMC 预警列表并按配置过滤）")
def extreme_warnings_refresh(ctx: PlatformContext = Depends(get_context)) -> ExtremeWarningsResponse:
    return get_extreme_warnings(ctx, force=True)
