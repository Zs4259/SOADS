from __future__ import annotations

import logging
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from .models import normalize_utc
from .link_coverage_engine import solve_link_coverage
from .orbit_api import orbit_scene
from .planning_api import get_planning_store, get_resource_store
from .planning_store import PlanningStore
from .schedule_engine import build_geometry_plan, state_fingerprint
from .schedule_multiobjective import solve_multiobjective
from .store import ResourceStore
from .weather_schedule import WeatherPlanner
from .weather_sources import parse_utc

router = APIRouter(tags=["智能调度"])
logger = logging.getLogger(__name__)


class ScheduleWeights(BaseModel):
    priority: float = Field(default=35.0, ge=0)
    completion: float = Field(default=25.0, ge=0)
    data: float = Field(default=20.0, ge=0)
    station_penalty: float = Field(default=20.0, ge=0)
    switch_penalty: float = Field(default=50.0, ge=0)


class LinkCoverageWeights(BaseModel):
    demand: float = Field(default=30.0, ge=0)
    coverage: float = Field(default=25.0, ge=0)
    fairness: float = Field(default=10.0, ge=0)
    quality: float = Field(default=10.0, ge=0)
    stability: float = Field(default=15.0, ge=0)
    data: float = Field(default=10.0, ge=0)

class ScheduleSolveRequest(BaseModel):
    start_utc: str
    hours: int = Field(default=24, ge=1, le=72)
    schedule_model: Literal["legacy_task", "link_coverage"] = "legacy_task"
    weather_enabled: bool = False
    method: Literal[
        "lexicographic",
        "weighted_sum",
        "epsilon",
        "pareto_scan",
        "nsga2",
        "nsga3",
    ] = "weighted_sum"
    weights: ScheduleWeights = Field(default_factory=ScheduleWeights)
    coverage_weights: LinkCoverageWeights = Field(default_factory=LinkCoverageWeights)
    epsilon: float = Field(default=0.0, ge=0.0, le=0.5)
    coverage_epsilon: float = Field(default=0.02, ge=0.0, le=0.1)
    min_link_duration_s: int = Field(default=300, ge=60, le=3600)
    max_solver_seconds: float = Field(default=60.0, ge=1.0, le=300.0)
    quality_enabled: bool = True
    fairness_enabled: bool = True
    high_elevation_enabled: bool = True
    continuity_enabled: bool = True
    allow_cross_station: bool = True
    continuous_daily_requirement: bool = False
    min_station_dwell_s: int = Field(default=300, ge=0, le=3600)
    max_station_switches_per_satellite_day: int | None = Field(
        default=4, ge=0, le=100
    )

    @field_validator("start_utc")
    @classmethod
    def validate_start(cls, value: str) -> str:
        return normalize_utc(value)

    @model_validator(mode="after")
    def validate_weighted_weights(self) -> "ScheduleSolveRequest":
        if self.method == "weighted_sum":
            total = (
                self.weights.priority
                + self.weights.completion
                + self.weights.data
                + self.weights.station_penalty
                + self.weights.switch_penalty
            )
            if total <= 0:
                raise ValueError("加权求和的权重之和必须大于 0")
            coverage_total = (
                self.coverage_weights.demand
                + self.coverage_weights.coverage
                + self.coverage_weights.fairness
                + self.coverage_weights.quality
                + self.coverage_weights.stability
                + self.coverage_weights.data
            )
            if coverage_total <= 0:
                raise ValueError("覆盖模型加权求和的权重之和必须大于 0")
        return self


@router.get("/weather", summary="查看调度时段内的有效气象缓存")
def schedule_weather(
    request: Request, start_utc: str, hours: int = Query(24, ge=1, le=72),
    resources: ResourceStore = Depends(get_resource_store),
) -> dict:
    try:
        start = parse_utc(normalize_utc(start_utc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="无效的预报开始时间") from exc
    return request.app.state.weather_cache.snapshot(
        resources.state(), start, start + timedelta(hours=hours))[0]


@router.post("/weather/refresh", summary="更新地面站预报")
def refresh_weather(
    request: Request, payload: ScheduleSolveRequest,
    resources: ResourceStore = Depends(get_resource_store),
) -> dict:
    start = parse_utc(payload.start_utc)
    return request.app.state.weather_cache.snapshot(
        resources.state(), start, start + timedelta(hours=payload.hours), "force")[0]


@router.post("/solve", summary="生成几何或气象感知调度计划")
def solve_schedule(
    payload: ScheduleSolveRequest,
    request: Request,
    planning: PlanningStore = Depends(get_planning_store),
    resources: ResourceStore = Depends(get_resource_store),
) -> dict:
    scene = orbit_scene(
        start=payload.start_utc,
        hours=payload.hours,
        step_s=60,
        planning=planning,
        resources=resources,
    )
    try:
        devices, tasks = resources.state(), planning.state()
        weather = None
        weather_snapshot = None
        epsilon = payload.epsilon
        hours = None
        summary = None
        link_model = payload.schedule_model == "link_coverage"
        if payload.weather_enabled:
            summary, hours = request.app.state.weather_cache.snapshot(
                devices, parse_utc(scene["start_utc"]), parse_utc(scene["end_utc"]), "auto")
            weather_snapshot = {
                "version": summary.get("version"),
                "generated_at_utc": summary.get("generated_at_utc"),
                "warning": summary.get("warning"),
                "start_utc": summary.get("start_utc"),
                "end_utc": summary.get("end_utc"),
                "stations": summary.get("stations") or [],
                "summary": summary,
                "hours": hours,
            }
            if not link_model:
                weather = WeatherPlanner(scene, tasks, devices, hours)
            if not link_model and "epsilon" not in payload.model_fields_set:
                epsilon = 0.05
            if not link_model and payload.method == "weighted_sum":
                epsilon = 0
        if link_model:
            plan = solve_link_coverage(
                scene,
                tasks,
                devices,
                start_utc=payload.start_utc,
                hours=payload.hours,
                weather_enabled=payload.weather_enabled,
                weather_snapshot=weather_snapshot,
                method=payload.method,
                epsilon=payload.coverage_epsilon,
                min_link_duration_s=payload.min_link_duration_s,
                max_solver_seconds=payload.max_solver_seconds,
                weights=payload.coverage_weights.model_dump(),
                quality_enabled=payload.quality_enabled,
                fairness_enabled=payload.fairness_enabled,
                high_elevation_enabled=payload.high_elevation_enabled,
                continuity_enabled=payload.continuity_enabled,
                allow_cross_station=payload.allow_cross_station,
                continuous_daily_requirement=payload.continuous_daily_requirement,
                min_station_dwell_s=payload.min_station_dwell_s,
                max_station_switches_per_satellite_day=(
                    payload.max_station_switches_per_satellite_day
                ),
            )
            if plan.get("error") or not plan.get("coverage_segments"):
                status = plan.get("solver", {}).get("status", "UNKNOWN")
                reason = plan.get("error") or "没有满足最短建链及设备占用条件的有效建链段"
                if getattr(request.app.state, "current_schedule_plan", None):
                    reason += "，已保留当前计划"
                raise HTTPException(
                    status_code=503 if status == "UNKNOWN" else 409,
                    detail=reason,
                )
            plan["input_fingerprint"] = state_fingerprint(devices, tasks)
            plan["input_updated_at"] = {
                "resources": devices.updated_at,
                "planning": tasks.updated_at,
            }
            frontier = plan.pop("_frontier_plans", [plan])
            result = {"plan": plan, "frontier": frontier}
            history_metadata = None
        else:
            options = dict(weather_enabled=payload.weather_enabled,
                           weather_pool=weather.pool if weather else None, epsilon=epsilon)
            if payload.method in {"pareto_scan", "nsga2", "nsga3"}:
                result = solve_multiobjective(
                    scene, tasks, devices, payload.method, **options,
                )
            else:
                plan = build_geometry_plan(
                    scene, tasks, devices, **options,
                    optimizer=payload.method,
                    weights=payload.weights.model_dump(),
                )
                result = {"plan": plan, "frontier": [plan]}
            if weather:
                for plan in result["frontier"]:
                    weather.attach(plan, summary, epsilon)
            history_metadata = None
        history_store = getattr(request.app.state, "plan_history", None)
        if history_store is not None:
            try:
                history_metadata = history_store.save_initial(
                    result["plan"],
                    devices.model_dump(mode="json"),
                    [] if link_model else [task.model_dump(mode="json") for task in tasks.tasks],
                    [satellite.model_dump(mode="json") for satellite in tasks.satellites],
                    weather_snapshot,
                )
            except Exception as exc:  # Keep a produced plan usable if history storage fails.
                logger.exception("历史计划自动保存失败")
                history_metadata = {"error": str(exc)}
        if history_metadata is not None:
            result["plan"]["history"] = history_metadata
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    request.app.state.current_schedule_plan = result["plan"]
    request.app.state.current_schedule_frontier = result.get("frontier", [])
    return {
        "plan": result["plan"],
        "frontier": result.get("frontier", []),
        "stale": False,
        "history": history_metadata if "history_metadata" in locals() else None,
    }


@router.get("/current", summary="当前调度计划")
def current_schedule(
    request: Request,
    planning: PlanningStore = Depends(get_planning_store),
    resources: ResourceStore = Depends(get_resource_store),
) -> dict:
    plan = getattr(request.app.state, "current_schedule_plan", None)
    if plan is None:
        return {"plan": None, "frontier": [], "stale": False}
    current_resources = resources.state()
    current_planning = planning.state()
    fingerprint = plan.get("input_fingerprint")
    if fingerprint:
        stale = fingerprint != state_fingerprint(current_resources, current_planning)
    else:
        inputs = plan.get("input_updated_at", {})
        stale = bool(
            inputs
            and (
                inputs.get("resources") != current_resources.updated_at
                or inputs.get("planning") != current_planning.updated_at
            )
        )
    if plan.get("weather_applied"):
        snapshot, _ = request.app.state.weather_cache.snapshot(
            current_resources, parse_utc(plan["start_utc"]), parse_utc(plan["end_utc"]))
        stale = stale or snapshot["version"] != plan["weather"]["version"]
    return {
        "plan": plan,
        "frontier": getattr(request.app.state, "current_schedule_frontier", []),
        "stale": stale,
    }
