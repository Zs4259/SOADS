from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from .schedule_api import RelaySettings, LinkCoverageWeights, Objective
from typing import Literal

from .models import normalize_utc
from .coverage_replan_engine import execute_coverage_replan
from .plan_history import PlanHistoryError, PlanHistoryStore
from .replan_engine import ReplanError, ReplanEvent, execute_replan

router = APIRouter(prefix="/replan", tags=["动态重排"])


class ReplanRequest(BaseModel):
    parent_plan_id: str
    event: ReplanEvent
    method: Literal[
        "lexicographic", "weighted_sum", "epsilon",
        "pareto_scan", "nsga2", "nsga3",
    ] | None = None
    objectives: list[Objective] | None = Field(default=None, min_length=1, max_length=3)
    coverage_weights: LinkCoverageWeights | None = None
    high_elevation_enabled: bool | None = None
    allow_cross_station: bool | None = None
    coverage_epsilon: float | None = Field(default=None, ge=0, le=.1)
    link_strategy: Literal["fixed", "auto", "relay"] | None = None
    relay: RelaySettings | None = None
    relay_gain_s: int | None = Field(default=None, ge=0, le=3600)
    min_station_dwell_s: int | None = Field(default=None, ge=0, le=3600)
    max_station_switches_per_satellite_day: int | None = Field(default=None, ge=0, le=100)
    freeze_before_utc: str | None = None
    expand_scope: bool = False
    compact_response: bool = False
    scope: Literal["local", "conflict", "all"] = "local"

    @field_validator("freeze_before_utc")
    @classmethod
    def validate_freeze_before(cls, value: str | None) -> str | None:
        return normalize_utc(value) if value else value


def _store(request: Request) -> PlanHistoryStore:
    return request.app.state.plan_history


@router.post("/execute", summary="基于历史计划执行局部动态重排")
def execute_replan_endpoint(payload: ReplanRequest, request: Request) -> dict:
    try:
        parent = _store(request).get_plan(payload.parent_plan_id)
    except PlanHistoryError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        if (parent.get("plan") or {}).get("model") == "link_coverage":
            result = execute_coverage_replan(
                parent,
                payload.event,
                _store(request),
                freeze_before_utc=payload.freeze_before_utc,
                expand_scope=payload.expand_scope,
                scope=payload.scope,
                cache_state=request.app.state,
                compact_response=payload.compact_response,
                method=payload.method,
                policy=payload.model_dump(exclude_unset=True, include={
                    "link_strategy", "relay", "relay_gain_s", "min_station_dwell_s",
                    "max_station_switches_per_satellite_day", "objectives", "coverage_weights",
                    "high_elevation_enabled", "allow_cross_station", "coverage_epsilon",
                }),
            )
        else:
            if payload.event.kind == "demand":
                raise ReplanError("旧任务型计划不支持每日建链需求事件")
            result = execute_replan(
                parent,
                payload.event,
                _store(request),
                freeze_before_utc=payload.freeze_before_utc,
                expand_scope=payload.expand_scope,
                scope=payload.scope,
            )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result.get("history"):
        request.app.state.current_schedule_plan = result["plan"]
        request.app.state.current_schedule_frontier = [result["plan"]]
    return result
