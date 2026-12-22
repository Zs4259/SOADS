from __future__ import annotations

from copy import deepcopy

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .plan_history import (
    PlanHistoryError,
    PlanHistoryNotFoundError,
    PlanHistoryStore,
)

router = APIRouter(prefix="/history", tags=["历史计划"])


class RenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)


def _store(request: Request) -> PlanHistoryStore:
    return request.app.state.plan_history


def _metadata(record: dict) -> dict:
    return {
        "plan_id": record["id"],
        "family_id": record["family_id"],
        "family_name": record.get("family_name", ""),
        "version": record["version"],
        "name": record["name"],
        "created_at_utc": record["created_at_utc"],
        "plan_type": record["plan_type"],
        "model": record.get("model", "legacy_task"),
    }


@router.get("", summary="列出历史计划")
def list_history(
    request: Request,
    q: str | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    mode: str | None = Query(None),
    optimizer: str | None = Query(None),
    plan_type: str | None = Query(None),
) -> dict:
    return {
        "families": _store(request).list_families(
            query=q,
            date_from=date_from,
            date_to=date_to,
            mode=mode,
            optimizer=optimizer,
            plan_type=plan_type,
        )
    }


@router.get("/{plan_id}", summary="读取历史计划详情")
def get_history(plan_id: str, request: Request) -> dict:
    try:
        return _store(request).get_plan(plan_id)
    except PlanHistoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{plan_id}", summary="重命名历史计划版本")
def rename_history(plan_id: str, payload: RenameRequest, request: Request) -> dict:
    try:
        return _store(request).rename_plan(plan_id, payload.name)
    except PlanHistoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanHistoryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/families/{family_id}", summary="重命名历史计划组")
def rename_family(family_id: str, payload: RenameRequest, request: Request) -> dict:
    try:
        return _store(request).rename_family(family_id, payload.name)
    except PlanHistoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanHistoryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/{plan_id}", summary="删除历史计划版本")
def delete_history(
    plan_id: str,
    request: Request,
    cascade: bool = Query(False),
) -> dict:
    try:
        return _store(request).delete_plan(plan_id, cascade=cascade)
    except PlanHistoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanHistoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/families/{family_id}", summary="删除整个历史计划组")
def delete_family(family_id: str, request: Request) -> dict:
    try:
        return _store(request).delete_family(family_id)
    except PlanHistoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{plan_id}/load", summary="载入历史计划为当前计划")
def load_history(plan_id: str, request: Request) -> dict:
    try:
        record = _store(request).get_plan(plan_id)
    except PlanHistoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    plan = deepcopy(record["plan"])
    metadata = _metadata(record)
    plan["history"] = metadata
    request.app.state.current_schedule_plan = plan
    request.app.state.current_schedule_frontier = [plan]
    return {
        "plan": plan,
        "frontier": [plan],
        "stale": False,
        "history": metadata,
    }
