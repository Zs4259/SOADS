from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from .planning_models import (
    PlanningStateResponse,
    SatelliteDailyRequirementBatch,
    SatelliteUpdate,
    TaskCreate,
    TaskUpdate,
)
from .planning_store import PlanningStore
from .store import ConflictError, NotFoundError, ResourceStore, StoreError

router = APIRouter(prefix="/planning", tags=["任务计划"])


def get_planning_store(request: Request) -> PlanningStore:
    return request.app.state.planning_store


def get_resource_store(request: Request) -> ResourceStore:
    return request.app.state.store


@router.get("/state", response_model=PlanningStateResponse, summary="卫星与任务计划")
def planning_state(store: PlanningStore = Depends(get_planning_store)) -> PlanningStateResponse:
    return store.state()


@router.put(
    "/satellites/daily-link-demand",
    response_model=PlanningStateResponse,
    summary="批量设置卫星每日最低建链时长",
)
def set_daily_link_requirements(
    payload: SatelliteDailyRequirementBatch,
    store: PlanningStore = Depends(get_planning_store),
) -> PlanningStateResponse:
    try:
        return store.set_daily_link_requirements(payload)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.put(
    "/satellites/{satellite_id}",
    response_model=PlanningStateResponse,
    summary="修改卫星 TLE 和档案",
)
def update_satellite(
    satellite_id: str,
    payload: SatelliteUpdate,
    store: PlanningStore = Depends(get_planning_store),
) -> PlanningStateResponse:
    try:
        return store.update_satellite(satellite_id, payload)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post(
    "/tasks",
    response_model=PlanningStateResponse,
    status_code=201,
    summary="新增任务计划",
)
def create_task(
    payload: TaskCreate,
    store: PlanningStore = Depends(get_planning_store),
    resource_store: ResourceStore = Depends(get_resource_store),
) -> PlanningStateResponse:
    try:
        return store.create_task(payload, valid_station_ids=_station_ids(resource_store))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.put(
    "/tasks/{task_id}",
    response_model=PlanningStateResponse,
    summary="修改任务计划",
)
def update_task(
    task_id: str,
    payload: TaskUpdate,
    store: PlanningStore = Depends(get_planning_store),
    resource_store: ResourceStore = Depends(get_resource_store),
) -> PlanningStateResponse:
    try:
        return store.update_task(task_id, payload, valid_station_ids=_station_ids(resource_store))
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete(
    "/tasks/{task_id}",
    response_model=PlanningStateResponse,
    summary="删除任务计划",
)
def delete_task(
    task_id: str,
    store: PlanningStore = Depends(get_planning_store),
) -> PlanningStateResponse:
    try:
        return store.delete_task(task_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _station_ids(store: ResourceStore) -> set[str]:
    return {station.id for station in store.state().stations}
