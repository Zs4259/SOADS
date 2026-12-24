from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, field_validator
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
    except ReplanError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PlanHistoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result.get("history"):
        request.app.state.current_schedule_plan = result["plan"]
        request.app.state.current_schedule_frontier = [result["plan"]]
    return result
