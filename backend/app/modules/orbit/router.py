"""orbit 模块 HTTP 层（参数校验 + 调 service；不写算法、不直接访问上游）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.contracts.visual import ChartSpec
from app.core.deps import get_context
from app.core.module import PlatformContext

from .schemas import (
    AdvisoriesResponse,
    ConjunctionDetail,
    ConjunctionList,
    DecayAnalysisResponse,
    GlobeResponse,
    OrbitOverview,
)
from .service import (
    get_advisories,
    get_conjunction_detail,
    get_conjunctions,
    get_decay_analysis,
    get_decay_chart,
    get_globe,
    get_overview,
    refresh_orbit,
)

router = APIRouter()


@router.get("/overview", response_model=OrbitOverview, summary="轨道预警总览（KPI + 空间天气 + 衰减/外推曲线 + 计数）")
def overview(
    window_days: int | None = Query(default=None, description="预测窗口天数：1–14（缺省 7）"),
    satellite_id: str | None = Query(default=None, description="衰减曲线选中的卫星 ID（NORAD 号字符串）"),
    ctx: PlatformContext = Depends(get_context),
) -> OrbitOverview:
    return get_overview(ctx, window_days=window_days, satellite_id=satellite_id)


@router.get("/decay", response_model=ChartSpec, summary="选中卫星高度曲线（历史实测 + 未来 SGP4 外推，单 Y 轴 km）")
def decay(
    satellite_id: str | None = Query(default=None, description="卫星 ID（NORAD 号字符串）"),
    window_days: int | None = Query(default=None, description="外推窗口天数：1–14（缺省 7）"),
    ctx: PlatformContext = Depends(get_context),
) -> ChartSpec:
    return get_decay_chart(ctx, satellite_id=satellite_id, window_days=window_days)


@router.get("/decay/analysis", response_model=DecayAnalysisResponse,
            summary="低轨衰减分析（逐日衰减率、相关性、滞后扫描、磁暴叠加历元、高度分组）")
def decay_analysis(
    satellite_id: str | None = Query(default=None, description="逐日衰减率曲线选中的卫星 ID（缺省首个 LEO 样本星）"),
    ctx: PlatformContext = Depends(get_context),
) -> DecayAnalysisResponse:
    return get_decay_analysis(ctx, satellite_id=satellite_id)


@router.get("/conjunctions", response_model=ConjunctionList, summary="接近事件列表（TCA 距离初筛，含残骸/火箭体）")
def conjunctions(
    window_days: int | None = Query(default=None, description="预测窗口天数：1–14（缺省 7）"),
    satellite_id: str | None = Query(default=None, description="按主星 ID 过滤（可选）"),
    ctx: PlatformContext = Depends(get_context),
) -> ConjunctionList:
    return get_conjunctions(ctx, window_days=window_days, satellite_id=satellite_id)


@router.get("/conjunctions/{event_id}", response_model=ConjunctionDetail, summary="接近事件详情与简报")
def conjunction_detail(
    event_id: str,
    ctx: PlatformContext = Depends(get_context),
) -> ConjunctionDetail:
    return get_conjunction_detail(ctx, event_id=event_id)


@router.get("/globe", response_model=GlobeResponse, summary="3D 空间态势（主星轨道 + 接近目标/残骸 ECEF 位置与轨道）")
def globe(
    window_days: int | None = Query(default=None, description="预测窗口天数：1–14（缺省 7）"),
    satellite_id: str | None = Query(default=None, description="主星 ID（NORAD 号字符串）"),
    ctx: PlatformContext = Depends(get_context),
) -> GlobeResponse:
    return get_globe(ctx, window_days=window_days, satellite_id=satellite_id)


@router.get("/advisories", response_model=AdvisoriesResponse,
            summary="空间天气预警播报（NOAA SWPC 警报/预警 · NASA DONKI 事件 · 极区吸收/极光 · Kp 与 3 天预报）")
def advisories(ctx: PlatformContext = Depends(get_context)) -> AdvisoriesResponse:
    return get_advisories(ctx)


@router.post("/refresh", response_model=OrbitOverview,
             summary="手动刷新轨道预警（跳过快照 TTL，节流拉取最新 Space-Track/CelesTrak GP 与空间天气后重算）")
def refresh(
    window_days: int | None = Query(default=None, description="预测窗口天数：1–14（缺省 7）"),
    satellite_id: str | None = Query(default=None, description="选中的卫星 ID（可选）"),
    ctx: PlatformContext = Depends(get_context),
) -> OrbitOverview:
    return refresh_orbit(ctx, window_days=window_days, satellite_id=satellite_id)


@router.post("/advisories/refresh", response_model=AdvisoriesResponse,
             summary="手动刷新空间天气预警播报（跳过各源缓存 TTL，重新抓取 NOAA SWPC / NASA DONKI）")
def advisories_refresh(ctx: PlatformContext = Depends(get_context)) -> AdvisoriesResponse:
    return get_advisories(ctx, refresh=True)
