"""进程内环境数据接入：复用 ENV Gateway（轨道定轨_测试版）的适配器与服务实现。

SOADS 不再依赖外部 8101 服务：气象实况/24h 预报（彩云/和风/Open-Meteo 字段级合并）、
短临雨衰（ITU-R P.838/P.618）、空间天气实况/事件（NOAA SWPC + NASA DONKI）在本进程内直连上游；
缓存与额度库位于 <data_dir>/envsvc/envsvc.db。异步调用统一跑在一条独立事件循环线程上，对外提供同步接口。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import TimeoutError as FuturesTimeoutError
from pathlib import Path
from typing import Any, Coroutine

import yaml

from app.core.config import PlatformConfig
from app.core.errors import AppError
from app.vendor.envsvc.adapters.registry import build_registry
from app.vendor.envsvc.domain.models import GeoPoint
from app.vendor.envsvc.infra.budget import BudgetGuard
from app.vendor.envsvc.infra.circuit import CircuitBreaker
from app.vendor.envsvc.infra.db import Database
from app.vendor.envsvc.services.cache import CacheService
from app.vendor.envsvc.services.risk_service import RiskService
from app.vendor.envsvc.services.routing import SpaceRouter, WeatherRouter
from app.vendor.envsvc.services.space_service import SpaceService
from app.vendor.envsvc.services.weather_service import WeatherService
from app.vendor.envsvc.settings import Settings as EnvSettings

logger = logging.getLogger("soads.envdata")

_VENDOR_CONFIG_DIR = Path(__file__).resolve().parents[1] / "vendor" / "envsvc" / "config"


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def _app_error(exc: BaseException) -> AppError:
    """把 envsvc 上游异常映射为平台统一 AppError（不暴露上游 URL 等细节）。"""
    if isinstance(exc, AppError):
        return exc
    name = type(exc).__name__
    if isinstance(exc, TimeoutError) or "Timeout" in name:
        return AppError(
            "UPSTREAM_TIMEOUT", 504, "上游数据源超时", "环境数据上游请求超时，请稍后重试", retryable=True
        )
    logger.warning("环境数据上游失败：%s", name)
    return AppError(
        "UPSTREAM_ERROR", 502, "上游数据源不可用", "环境数据上游获取失败，请稍后重试", retryable=True
    )


class EnvDataService:
    """进程内环境数据服务（envsvc 核心的同步门面）。"""

    def __init__(self, config: PlatformConfig) -> None:
        data_dir = Path(config.data_dir) / "envsvc"
        data_dir.mkdir(parents=True, exist_ok=True)
        settings = EnvSettings(
            offline=False,
            enable_scheduler=False,
            db_path=data_dir / "envsvc.db",
            sources_config=_VENDOR_CONFIG_DIR / "sources.yaml",
            thresholds_config=_VENDOR_CONFIG_DIR / "thresholds.yaml",
            caiyun_token=config.caiyun_token or None,
            qweather_key=config.qweather_key or None,
            qweather_host=config.qweather_host or None,
            donki_api_key=config.donki_api_key or None,
        )
        sources_config = _load_yaml(settings.sources_file)
        thresholds = _load_yaml(settings.thresholds_file)
        env_logger = logging.getLogger("soads.envdata.envsvc")
        db = Database(settings.db_file)
        registry = build_registry(settings, sources_config)
        cache = CacheService(db, sources_config)
        circuit = CircuitBreaker()
        budget = BudgetGuard(db, sources_config.get("budgets") or {})
        weather_router = WeatherRouter(
            registry=registry, config=sources_config, db=db, circuit=circuit,
            logger=env_logger, offline=settings.offline, budget=budget,
        )
        space_router = SpaceRouter(
            registry=registry, config=sources_config, db=db, circuit=circuit,
            logger=env_logger, offline=settings.offline, budget=budget,
        )
        self._weather = WeatherService(
            router=weather_router, cache=cache, db=db, config=sources_config, logger=env_logger,
        )
        self._space = SpaceService(
            router=space_router, cache=cache, db=db, config=sources_config, logger=env_logger,
            event_source=registry.space.get("donki"),
        )
        self._risk = RiskService(
            weather_service=self._weather, space_service=self._space,
            thresholds=thresholds, logger=env_logger,
        )
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="soads-envdata")
        self._thread.start()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _gather(self, coros: list[Coroutine[Any, Any, Any]], timeout: float) -> list[Any]:
        async def _run() -> list[Any]:
            return await asyncio.gather(*coros, return_exceptions=True)

        future = asyncio.run_coroutine_threadsafe(_run(), self._loop)
        try:
            return list(future.result(timeout=timeout))
        except FuturesTimeoutError as exc:
            raise AppError(
                "UPSTREAM_TIMEOUT", 504, "上游数据源超时", "环境数据上游请求超时，请稍后重试", retryable=True
            ) from exc

    # ------------------------------------------------------------------
    # 气象：实况 + 24h 预报（批量站点并发）
    # ------------------------------------------------------------------

    def weather_bundle(
        self,
        points: list[dict[str, Any]],
        *,
        minutes: int,
        step_minutes: int,
        forecast_sources: list[str] | None = None,
        timeout: float = 40.0,
    ) -> dict[str, Any]:
        gps = [GeoPoint(lat=float(p["lat"]), lon=float(p["lon"]), name=p.get("name")) for p in points]
        coros: list[Coroutine[Any, Any, Any]] = [
            self._weather.get_current(gp, fill_missing=True) for gp in gps
        ] + [
            self._weather.get_forecast(
                gp, minutes=int(minutes), step_minutes=int(step_minutes),
                sources=list(forecast_sources) if forecast_sources else None,
            )
            for gp in gps
        ]
        results = self._gather(coros, timeout)
        n = len(gps)

        def _split(res: list[Any]) -> tuple[list[dict[str, Any] | None], list[str | None]]:
            data: list[dict[str, Any] | None] = []
            errors: list[str | None] = []
            for item in res:
                if isinstance(item, BaseException):
                    data.append(None)
                    errors.append(type(item).__name__)
                else:
                    model, _meta = item
                    data.append(model.model_dump(mode="json"))
                    errors.append(None)
            return data, errors

        current, current_errors = _split(results[:n])
        forecast, forecast_errors = _split(results[n:])
        if all(x is None for x in current) and all(x is None for x in forecast):
            first = next(
                (r for r in results if isinstance(r, BaseException)),
                None,
            )
            raise _app_error(first or RuntimeError("no data"))
        return {
            "current": current,
            "forecast": forecast,
            "current_errors": current_errors,
            "forecast_errors": forecast_errors,
        }

    # ------------------------------------------------------------------
    # 短临 Ka 雨衰预报（ITU-R P.838/P.618）
    # ------------------------------------------------------------------

    def rain_forecast(
        self,
        *,
        lat: float,
        lon: float,
        minutes: int,
        step_minutes: int,
        elevation_deg: float,
        frequencies_ghz: list[float],
        station_altitude_m_asl: float,
        sources: list[str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        point = GeoPoint(lat=float(lat), lon=float(lon))
        result = self._gather(
            [
                self._risk.rain_forecast(
                    point,
                    minutes=int(minutes),
                    step_minutes=int(step_minutes),
                    sources=list(sources) if sources else None,
                    elevation_deg=float(elevation_deg),
                    frequencies_ghz=frequencies_ghz,
                    station_altitude_m_asl=float(station_altitude_m_asl),
                )
            ],
            timeout,
        )[0]
        if isinstance(result, BaseException):
            raise _app_error(result)
        model, _meta = result
        return model.model_dump(mode="json")

    # ------------------------------------------------------------------
    # 空间天气：当前实况 + 事件（SWPC + DONKI）
    # ------------------------------------------------------------------

    def space_current_and_events(self, *, limit: int = 20, timeout: float = 30.0,
                                 wait_fresh: bool = False) -> dict[str, Any]:
        """空间天气实况 + 事件。wait_fresh=True 时先同步拉取新数据（不用旧缓存立即返回），失败再回退旧缓存。"""
        coro = self._space.get_current(allow_stale=not wait_fresh)
        cur_res = self._gather([coro], timeout)[0]
        if wait_fresh and isinstance(cur_res, BaseException):
            cur_res = self._gather([self._space.get_current(allow_stale=True)], timeout)[0]
        current: dict[str, Any] | None = None
        meta: dict[str, Any] = {}
        if not isinstance(cur_res, BaseException):
            model, m = cur_res
            current = model.model_dump(mode="json")
            meta = m.model_dump(mode="json")
        ev_res = self._gather([self._space.get_events(limit=limit)], timeout)[0]
        events: list[dict[str, Any]] = []
        if not isinstance(ev_res, BaseException):
            evs, _m = ev_res
            events = [e.model_dump(mode="json") for e in evs]
        if current is None and not events:
            raise _app_error(cur_res if isinstance(cur_res, BaseException) else ev_res)
        return {"current": current, "meta": meta, "events": events}


_SERVICES: dict[str, EnvDataService] = {}
_SERVICES_LOCK = threading.Lock()


def _service_key(config: PlatformConfig) -> str:
    return "|".join(
        [
            str(Path(config.data_dir).resolve()),
            "1" if config.caiyun_token else "0",
            "1" if config.qweather_key else "0",
            "1" if config.qweather_host else "0",
            "1" if config.donki_api_key else "0",
        ]
    )


def get_env_service(config: PlatformConfig) -> EnvDataService:
    """按数据目录/密钥配置复用进程内环境数据服务实例。"""
    key = _service_key(config)
    with _SERVICES_LOCK:
        service = _SERVICES.get(key)
        if service is None:
            service = EnvDataService(config)
            _SERVICES[key] = service
        return service


def reset_env_services() -> None:
    """测试用：丢弃已建服务（下次调用重新创建）。"""
    with _SERVICES_LOCK:
        _SERVICES.clear()
