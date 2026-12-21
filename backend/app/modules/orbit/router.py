"""orbit 模块 HTTP 层（参数校验 + 调 service；不写算法、不直接访问上游）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.contracts.visual import ChartSpec
from app.core.deps import get_context
from app.core.module import PlatformContext

from . import schemas
from .schemas import ConjunctionDetail, ConjunctionList, OrbitOverview
from .service import (
    get_conjunction_detail,
    get_conjunctions,
    get_decay_chart,
    get_overview,
)

router = APIRouter()


@router.get("/overview", response_model=OrbitOverview, summary="轨道预警总览（KPI + 空间天气 + 衰减曲线 + 计数）")
def overview(
    window_days: int | None = Query(default=None, description="预测窗口天数：3 / 5 / 7"),
    satellite_id: str | None = Query(default=None, description="衰减曲线选中的卫星 ID（NORAD 号字符串）"),
    ctx: PlatformContext = Depends(get_context),
) -> OrbitOverview:
    return get_overview(ctx, window_days=window_days, satellite_id=satellite_id)


@router.get("/decay", response_model=ChartSpec, summary="选中卫星高度衰减曲线（ChartSpec 单 Y 轴 km）")
def decay(
    satellite_id: str | None = Query(default=None, description="卫星 ID（NORAD 号字符串）"),
    ctx: PlatformContext = Depends(get_context),
) -> ChartSpec:
    return get_decay_chart(ctx, satellite_id=satellite_id)


@router.get("/conjunctions", response_model=ConjunctionList, summary="接近事件列表（TCA 距离初筛）")
def conjunctions(
    window_days: int | None = Query(default=None, description="预测窗口天数：3 / 5 / 7"),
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
