from __future__ import annotations

from copy import deepcopy
import logging
import os
from time import monotonic
from datetime import timedelta
from math import ceil
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from .models import normalize_utc
from .link_coverage_engine import BEIJING, MIN_DAILY_CONTACT_S, STEP_S, prepare_links, solve_link_coverage
from .orbit_api import build_orbit_scene, orbit_scene
from .planning_api import get_planning_store, get_resource_store
from .planning_models import satellite_day_plan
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

class RelaySettings(BaseModel):
    max_per_link: int = Field(default=2, ge=0, le=4)
    overlap_s: int = Field(default=60, ge=1, le=1800)


class ScheduleSolveRequest(BaseModel):
    relay: RelaySettings | None = None
    link_strategy: Literal["auto", "relay", "fixed"] | None = None
    relay_gain_s: int = Field(default=900, ge=0, le=3600)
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
    nsga_population: int | None = Field(default=None, ge=6, le=128)
    nsga_generations: int | None = Field(default=None, ge=2, le=200)
    random_seed: int = Field(default=13, ge=0, le=2147483647)
    coverage_epsilon: float | None = Field(default=None, ge=0.0, le=0.1)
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
        if self.coverage_epsilon is None:
            self.coverage_epsilon = 0.0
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


@router.get("/coverage-rules", summary="日计划连续建链规则")
def coverage_rules() -> dict:
    return {"single_daily_contact": True, "minimum_duration_s": MIN_DAILY_CONTACT_S,
            "pareto_duration_layers": True, "partial_service": True, "relay_paths": True,
            "replan_link_strategy": True,
            "relay_interval": True, "local_interval_replan": True, "daily_interval_supported": True, "daily_interval_hours": [24, 48, 72]}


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


def _check_daily_contacts(plan: dict, satellites, prepared=None) -> None:
    """Validate the actual bars and minutes before exposing any daily candidate."""
    start, end = parse_utc(plan["start_utc"]), parse_utc(plan["end_utc"])
    step = timedelta(seconds=STEP_S)
    times = {}
    rows = {(r["satellite_id"], r["date"]): r for r in plan.get("days", [])}
    if prepared is not None:
        from .daily_policy import check_handoffs
        check_handoffs(plan, prepared)
    for bar in plan["coverage_segments"]:
        at = parse_utc(bar["start_utc"])
        for sample in bar["samples"]:
            if (parse_utc(sample["at_utc"]) != at or not start <= at < end
                    or sorted(link["band"] for link in sample["links"]) != ["Ka", "Ka", "S"]):
                raise HTTPException(409, "建链段中存在缺失时刻或不完整的 2Ka+1S 链路，已取消保存")
            key = bar["satellite_id"], at.astimezone(BEIJING).date()
            times.setdefault(key, []).append(at)
            at += step
        if at != parse_utc(bar["end_utc"]):
            raise HTTPException(409, "建链段结束时间与实际通信不符，已取消保存")
    for sat in satellites:
        if not sat.enabled:
            continue
        day = start.astimezone(BEIJING).date()
        while day <= (end - step).astimezone(BEIJING).date():
            minutes = sorted(times.get((sat.id, day), []))
            if any(b - a != step for a, b in zip(minutes, minutes[1:])):
                raise HTTPException(409, f"{sat.code} 在 {day} 的建链存在中断，已取消保存")
            row = rows.get((sat.id, day.isoformat()))
            daily = satellite_day_plan(sat, day.isoformat())
            required = max(MIN_DAILY_CONTACT_S, (daily or sat).daily_min_link_s)
            covered = len(minutes)*STEP_S
            if not rows and prepared is None and covered >= required:
                day += timedelta(days=1)
                continue
            if (not row or row["coverage_s"] != covered or row["longest_chain_s"] != covered
                    or row["required_s"] != required or row["gap_s"] != max(0, required-covered)
                    or (covered < required and (not plan.get("partial") or row not in plan["unmet"]))):
                raise HTTPException(409, f"{sat.code} 在 {day} 的建链时长与缺口记录不一致，已取消保存")
            day += timedelta(days=1)


@router.post("/solve", summary="生成几何或气象感知调度计划")
def solve_schedule(
    payload: ScheduleSolveRequest,
    request: Request,
    planning: PlanningStore = Depends(get_planning_store),
    resources: ResourceStore = Depends(get_resource_store),
) -> dict:
    started = monotonic()
    app_state = request.app.state
    link_model = payload.schedule_model == "link_coverage"
    devices, tasks = resources.state(), planning.state()
    if link_model:
        # Keep only the last scene and radio table per app. Publish each key
        # and its immutable input together so concurrent calls cannot mix them.
        scene_key = (payload.start_utc, payload.hours, STEP_S,
                     tuple((s.id, s.tle_line1, s.tle_line2) for s in tasks.satellites))
        previous, scene = getattr(app_state, "coverage_scene", (None, None))
        scene_hit = previous == scene_key
        if not scene_hit:
            scene = build_orbit_scene(payload.start_utc, payload.hours, STEP_S, tasks, devices,
                                      visibility_details=False)
            app_state.coverage_scene = (scene_key, scene)
    else:
        scene = orbit_scene(start=payload.start_utc, hours=payload.hours, step_s=STEP_S,
                            planning=planning, resources=resources)
    scene_done = monotonic()
    try:
        weather = None
        weather_snapshot = None
        epsilon = payload.epsilon
        hours = None
        summary = None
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
            fingerprint = state_fingerprint(devices, tasks)
            radio_key = (scene_key, scene.get("orbit_source"), fingerprint,
                         payload.high_elevation_enabled, payload.weather_enabled,
                         os.getenv("SATMODB_RAIN_HEIGHT_KM"), deepcopy(hours))
            previous, prepared, duration_cache = getattr(app_state, "coverage_radio", (None, None, None))
            radio_hit = previous == radio_key
            if not radio_hit:
                prepared = prepare_links(scene, planning_state=tasks, resource_state=devices,
                                         weather_enabled=payload.weather_enabled,
                                         weather_snapshot=weather_snapshot,
                                         high_elevation_enabled=payload.high_elevation_enabled)
                # A duration proof is valid only for this exact RF table.
                duration_cache = {}
                app_state.coverage_radio = (radio_key, prepared, duration_cache)
            ready = monotonic()
            daily_overrides = {}
            high_overrides = {}
            high_thresholds = {}
            for satellite in tasks.satellites:
                for day in prepared.days:
                    plan = satellite_day_plan(satellite, day)
                    if plan is None:
                        continue
                    day_minutes = prepared.day_minutes.get(day, 1440)
                    scale = day_minutes / 1440.0
                    daily_seconds = max(
                        MIN_DAILY_CONTACT_S,
                        int(plan.daily_min_link_s),
                    )
                    daily_overrides[(satellite.id, day)] = (
                        daily_seconds
                        if day_minutes >= 1440
                        else ceil(daily_seconds * scale)
                    )
                    high_overrides[(satellite.id, day)] = (
                        plan.high_elevation_min_duration_s
                        if day_minutes >= 1440
                        else ceil(plan.high_elevation_min_duration_s * scale)
                    )
                    high_thresholds[(satellite.id, day)] = plan.high_elevation_min_deg
            plan = solve_link_coverage(
                scene,
                tasks,
                devices,
                prepared=prepared,
                duration_cache=duration_cache,
                start_utc=payload.start_utc,
                hours=payload.hours,
                weather_enabled=payload.weather_enabled,
                weather_snapshot=weather_snapshot,
                method=payload.method,
                epsilon=payload.coverage_epsilon,
                nsga_population=payload.nsga_population,
                nsga_generations=payload.nsga_generations,
                random_seed=payload.random_seed,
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
                relay=payload.relay.model_dump() if payload.relay else None,
                link_strategy=payload.link_strategy, relay_gain_s=payload.relay_gain_s,
                daily_requirements=daily_overrides,
                high_elevation_requirements=high_overrides,
                high_elevation_thresholds=high_thresholds,
                max_station_switches_per_satellite_day=(
                    payload.max_station_switches_per_satellite_day
                ),
            )
            if plan.get("error") or (not plan.get("coverage_segments") and not plan.get("partial")):
                status = plan.get("solver", {}).get("status", "UNKNOWN")
                reason = plan.get("error") or "没有满足最短建链及设备占用条件的有效建链段"
                if getattr(request.app.state, "current_schedule_plan", None):
                    reason += "，已保留当前计划"
                raise HTTPException(
                    status_code=503 if status == "UNKNOWN" else 409,
                    detail=reason,
                )
            plan["input_fingerprint"] = fingerprint
            plan["solver"]["timings"] = {
                "orbit_s": round(scene_done - started, 3),
                "radio_and_weather_s": round(ready - scene_done, 3),
                "model_and_solve_s": round(monotonic() - ready, 3),
                "orbit_cache_hit": scene_hit, "radio_cache_hit": radio_hit,
            }
            plan["input_updated_at"] = {
                "resources": devices.updated_at,
                "planning": tasks.updated_at,
            }
            frontier = plan.pop("_frontier_plans", [plan])
            if payload.hours >= 24:
                _check_daily_contacts(plan, tasks.satellites, prepared)
                for candidate in frontier:
                    if candidate is not plan:
                        _check_daily_contacts(candidate, tasks.satellites, prepared)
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
    summary_only: bool = False,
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
    frontier = getattr(request.app.state, "current_schedule_frontier", [])
    if summary_only:
        # Chart requests need no Gantt samples or minute-by-minute RF data.
        summary = (plan.get("solver") or {}).get("pareto_summary")
        keys = ("method", "optimization_method", "replan", "start_utc", "hours", "weather_enabled", "weather_applied",
                "quality_enabled", "fairness_enabled")
        axes = ("total_coverage_s", "coverage_weighted_quality",
                "opportunity_permille", "optimization_data_mb")
        return {
            "plan": {**{k: plan.get(k) for k in keys}, "solver": {"pareto_summary": summary}},
            "frontier": [{"metrics": {k: (item.get("metrics") or {}).get(k) for k in axes}}
                         for item in frontier],
            "stale": stale,
        }
    return {"plan": plan, "frontier": frontier, "stale": stale}
