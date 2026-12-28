from __future__ import annotations

import json
import os
import logging
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .models import (
    AntennaCreate,
    AntennaUpdate,
    HealthResponse,
    MaintenanceReport,
    OutageInterval,
    StateResponse,
    StationCreate,
    StationUpdate,
)
from .orbit_api import router as orbit_router
from .orbit_engine import OrbitEngineError, warm_up as warm_up_orbit_engine
from .history_api import router as history_router
from .plan_history import PlanHistoryStore
from .plan_history_mysql import MySqlPlanHistoryStore
from .planning_api import router as planning_router
from .replan_api import router as replan_router
from .planning_store import PlanningStore
from .schedule_api import router as schedule_router
from .weather_cache import WeatherCache
from .store import ConflictError, NotFoundError, ResourceStore, StoreError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DEFAULT_DATA_FILE = PROJECT_ROOT / "data" / "resources.json"
DEFAULT_PLANNING_FILE = PROJECT_ROOT / "data" / "planning.json"
DEFAULT_MYSQL_CONFIG_FILE = PROJECT_ROOT / "data" / "mysql.json"
logger = logging.getLogger(__name__)


def mysql_history_config() -> dict | None:
    config_path = Path(
        os.environ.get("SATMODB_MYSQL_CONFIG", str(DEFAULT_MYSQL_CONFIG_FILE))
    )
    if config_path.is_file():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("host") and data.get("database"):
                return data
        except (OSError, ValueError):
            logger.exception("MySQL 历史库配置读取失败：%s", config_path)
    host = os.environ.get("SATMODB_MYSQL_HOST")
    if not host:
        return None
    return {
        "host": host,
        "port": int(os.environ.get("SATMODB_MYSQL_PORT", "3306")),
        "database": os.environ.get("SATMODB_MYSQL_DATABASE", "satops"),
        "user": os.environ.get("SATMODB_MYSQL_USER", "satops"),
        "password": os.environ.get("SATMODB_MYSQL_PASSWORD", ""),
    }


def get_store(request: Request) -> ResourceStore:
    return request.app.state.store


router = APIRouter()


@router.get("/health", response_model=HealthResponse, summary="健康检查", tags=["系统"])
def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service="satops-module-b",
        time=datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


@router.get(
    "/state",
    response_model=StateResponse,
    summary="站点、天线和汇总信息",
    tags=["资源"],
)
def get_state(store: ResourceStore = Depends(get_store)) -> StateResponse:
    return store.state()


@router.post(
    "/stations",
    response_model=StateResponse,
    status_code=201,
    summary="新增站点",
    tags=["站点"],
)
def create_station(
    payload: StationCreate, store: ResourceStore = Depends(get_store)
) -> StateResponse:
    try:
        return store.create_station(payload)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.put(
    "/stations/{station_id}",
    response_model=StateResponse,
    summary="修改站点",
    tags=["站点"],
)
def update_station(
    station_id: str,
    payload: StationUpdate,
    store: ResourceStore = Depends(get_store),
) -> StateResponse:
    try:
        return store.update_station(station_id, payload)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete(
    "/stations/{station_id}",
    response_model=StateResponse,
    summary="删除站点（连带删除该站天线）",
    tags=["站点"],
)
def delete_station(
    station_id: str, store: ResourceStore = Depends(get_store)
) -> StateResponse:
    try:
        return store.delete_station(station_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post(
    "/antennas",
    response_model=StateResponse,
    status_code=201,
    summary="新增天线",
    tags=["天线"],
)
def create_antenna(
    payload: AntennaCreate, store: ResourceStore = Depends(get_store)
) -> StateResponse:
    try:
        return store.create_antenna(payload)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.put(
    "/antennas/{antenna_id}",
    response_model=StateResponse,
    summary="修改天线",
    tags=["天线"],
)
def update_antenna(
    antenna_id: str,
    payload: AntennaUpdate,
    store: ResourceStore = Depends(get_store),
) -> StateResponse:
    try:
        return store.update_antenna(antenna_id, payload)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete(
    "/antennas/{antenna_id}",
    response_model=StateResponse,
    summary="删除天线",
    tags=["天线"],
)
def delete_antenna(
    antenna_id: str, store: ResourceStore = Depends(get_store)
) -> StateResponse:
    try:
        return store.delete_antenna(antenna_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post(
    "/maintenance",
    response_model=StateResponse,
    status_code=201,
    summary="上报站点或天线维护/不可用区间",
    tags=["维护"],
)
def report_maintenance(
    payload: MaintenanceReport,
    store: ResourceStore = Depends(get_store),
) -> StateResponse:
    interval = OutageInterval(
        kind=payload.kind,
        start_utc=payload.start_utc,
        end_utc=payload.end_utc,
        reason=payload.reason,
    )
    try:
        if payload.target_type == "station":
            return store.report_station_maintenance(payload.target_id, interval)
        return store.report_antenna_maintenance(payload.target_id, interval)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete(
    "/maintenance/{target_type}/{target_id}/{interval_id}",
    response_model=StateResponse,
    summary="取消站点或天线维护记录",
    tags=["维护"],
)
def cancel_maintenance(
    target_type: str,
    target_id: str,
    interval_id: str,
    store: ResourceStore = Depends(get_store),
) -> StateResponse:
    try:
        if target_type == "station":
            return store.cancel_station_maintenance(target_id, interval_id)
        if target_type == "antenna":
            return store.cancel_antenna_maintenance(target_id, interval_id)
        raise HTTPException(status_code=422, detail="target_type 必须是 station 或 antenna")
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def create_app(
    data_file: Path | None = None,
    planning_file: Path | None = None,
    history_db: Path | None = None,
) -> FastAPI:
    configured = data_file or Path(
        os.environ.get("SATMODB_DATA_FILE", str(DEFAULT_DATA_FILE))
    )
    store = ResourceStore(configured)
    if planning_file is None:
        if data_file is not None:
            planning_file = Path(data_file).with_name("planning.json")
        else:
            planning_file = Path(
                os.environ.get("SATMODB_PLANNING_FILE", str(DEFAULT_PLANNING_FILE))
            )
    planning_store = PlanningStore(planning_file)

    app = FastAPI(
        title="SatOps 模块 B · 站点与天线配置",
        version="0.1.0",
        description=(
            "模块 B 第一阶段：站点、天线和扩展参数配置。"
            "所有时间使用 UTC，接口统一前缀 /api/v1。"
        ),
    )
    app.state.store = store
    from starlette.middleware.gzip import GZipMiddleware
    app.add_middleware(GZipMiddleware, minimum_size=4096, compresslevel=2)
    app.state.weather_cache = WeatherCache(Path(configured).with_name("weather.json"))
    if history_db is not None:
        history_store = PlanHistoryStore(history_db)
        history_backend = "sqlite"
    elif data_file is None and os.environ.get("SATMODB_HISTORY_BACKEND", "sqlite").lower() != "sqlite":
        config = mysql_history_config()
        if config is not None:
            try:
                history_store = MySqlPlanHistoryStore(
                    host=config["host"],
                    port=config.get("port", 3306),
                    database=config["database"],
                    user=config["user"],
                    password=config["password"],
                    charset=config.get("charset", "utf8mb4"),
                )
            except Exception as exc:
                raise RuntimeError(
                    "MySQL 历史计划库连接失败；请先启动 MySQL 或设置 "
                    "SATMODB_HISTORY_BACKEND=sqlite。"
                ) from exc
            history_backend = "mysql"
        else:
            history_store = PlanHistoryStore(
                Path(
                    os.environ.get(
                        "SATMODB_HISTORY_DB",
                        str(Path(configured).with_name("schedule_history.sqlite3")),
                    )
                )
            )
            history_backend = "sqlite"
    else:
        history_store = PlanHistoryStore(
            Path(
                os.environ.get(
                    "SATMODB_HISTORY_DB",
                    str(Path(configured).with_name("schedule_history.sqlite3")),
                )
            )
        )
        history_backend = "sqlite"
    app.state.plan_history = history_store
    app.state.history_backend = history_backend
    app.state.planning_store = planning_store
    app.state.current_schedule_plan = None
    app.state.current_schedule_frontier = []
    try:
        warm_up_orbit_engine()
    except OrbitEngineError as exc:
        logger.warning("Orekit 预热失败，三维轨道将回退到 SGP4：%s", exc)
    app.include_router(router)
    app.include_router(planning_router)
    app.include_router(orbit_router)
    app.include_router(schedule_router)
    app.include_router(history_router)
    app.include_router(replan_router)

    @app.middleware("http")
    async def no_cache_frontend(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    if FRONTEND_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        index_file = FRONTEND_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(
                status_code=503,
                detail="frontend/index.html 尚未创建",
            )
        return FileResponse(index_file)

    return app
