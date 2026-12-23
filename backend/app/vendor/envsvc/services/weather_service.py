"""气象查询服务：缓存优先、stale-while-revalidate、按需/后台刷新。"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from ..domain.models import (
    ForecastSeries,
    GeoPoint,
    HistorySample,
    ResponseMeta,
    SourceInfo,
    WeatherNow,
)
from ..domain.types import now_utc
from ..infra.db import Database
from .cache import CacheEntry, CacheService
from .meta import build_meta
from .routing import WeatherRouter

_FIELD_CAPABILITIES = {
    "wind_gust_ms": "gust",
    "freezing_level_m_asl": "freezing_level",
}


class WeatherService:
    def __init__(
        self,
        *,
        router: WeatherRouter,
        cache: CacheService,
        db: Database,
        config: dict[str, Any],
        logger: logging.Logger,
    ) -> None:
        self.router = router
        self.cache = cache
        self.db = db
        self.logger = logger
        weather_cfg = config.get("weather") or {}
        self.ttl_current = float((weather_cfg.get("ttl_s") or {}).get("current", 600))
        self.ttl_forecast = float((weather_cfg.get("ttl_s") or {}).get("forecast", 1800))
        self.max_stale_current = float(
            (weather_cfg.get("max_stale_s") or {}).get("current", 7200)
        )
        self.max_stale_forecast = float(
            (weather_cfg.get("max_stale_s") or {}).get("forecast", 7200)
        )
        self.precision = int((config.get("cache") or {}).get("latlon_precision", 3))
        self.fill_missing_fields = [
            str(field) for field in (weather_cfg.get("fill_missing_fields") or [])
        ]
        self.fill_missing_from = [
            str(source) for source in (weather_cfg.get("fill_missing_from") or [])
        ]
        self._refreshing: set[str] = set()
        self._refresh_tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------
    # 对外查询
    # ------------------------------------------------------------------
    async def get_current(
        self,
        point: GeoPoint,
        *,
        sources: list[str] | None = None,
        require: list[str] | None = None,
        allow_stale: bool = True,
        fill_missing: bool = True,
        request_id: str = "",
    ) -> tuple[WeatherNow, ResponseMeta]:
        params = {"fill_missing": bool(fill_missing)}
        key = self.cache.make_key("current", point, sources, params)
        entry = self.cache.get(key)
        now = now_utc()

        if entry is not None and entry.is_fresh(now):
            data = self._apply_cache_flag(
                WeatherNow.model_validate(entry.payload), "hit"
            )
            return data, self._cache_meta(
                data, request_id, cache="hit", stale=False
            )

        if (
            entry is not None
            and allow_stale
            and entry.is_stale_ok(self.max_stale_current, now)
        ):
            data = self._apply_cache_flag(
                WeatherNow.model_validate(entry.payload), "stale"
            )
            self._schedule_refresh(
                key,
                "current",
                point,
                sources,
                require,
                params,
                fill_missing,
            )
            return data, self._cache_meta(
                data,
                request_id,
                cache="stale",
                stale=True,
                age_minutes=entry.age_s(now) / 60.0,
            )

        data, attempts, warnings, degraded = await self._fetch_current(
            point,
            sources=sources,
            require=require,
            fill_missing=fill_missing,
        )
        data = self._apply_cache_flag(data, "miss")
        self._store_current(key, point, data)
        return data, build_meta(
            request_id=request_id,
            primary_source=data.source.id,
            sources=attempts,
            degraded=degraded,
            cache="miss",
            warnings=warnings,
        )

    async def get_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 15,
        sources: list[str] | None = None,
        require: list[str] | None = None,
        allow_stale: bool = True,
        request_id: str = "",
    ) -> tuple[ForecastSeries, ResponseMeta]:
        params = {"minutes": int(minutes), "step_minutes": int(step_minutes)}
        key = self.cache.make_key("forecast", point, sources, params)
        entry = self.cache.get(key)
        now = now_utc()

        if entry is not None and entry.is_fresh(now):
            data = self._apply_cache_flag(
                ForecastSeries.model_validate(entry.payload), "hit"
            )
            return data, build_meta(
                request_id=request_id,
                primary_source=data.source.id,
                sources=[data.source],
                cache="hit",
            )

        if (
            entry is not None
            and allow_stale
            and entry.is_stale_ok(self.max_stale_forecast, now)
        ):
            data = self._apply_cache_flag(
                ForecastSeries.model_validate(entry.payload), "stale"
            )
            self._schedule_refresh(
                key, "forecast", point, sources, require, params
            )
            return data, build_meta(
                request_id=request_id,
                primary_source=data.source.id,
                sources=[data.source],
                stale=True,
                degraded=True,
                cache="stale",
                warnings=[
                    f"返回 {entry.age_s(now) / 60.0:.0f} 分钟前的缓存预报，后台刷新中"
                ],
            )

        route = await self.router.fetch_forecast(
            point,
            minutes=minutes,
            step_minutes=step_minutes,
            sources=sources,
            require=require,
        )
        data = self._apply_cache_flag(route.data, "miss")
        self._store_forecast(key, point, data, params)
        return data, build_meta(
            request_id=request_id,
            primary_source=data.source.id,
            sources=route.attempts,
            degraded=route.degraded,
            cache="miss",
            warnings=route.warnings,
        )

    # ------------------------------------------------------------------
    # 调度器/后台刷新
    # ------------------------------------------------------------------
    async def refresh_current(
        self,
        point: GeoPoint,
        *,
        sources: list[str] | None = None,
        require: list[str] | None = None,
        fill_missing: bool = True,
    ) -> WeatherNow:
        params = {"fill_missing": bool(fill_missing)}
        key = self.cache.make_key("current", point, sources, params)
        data, _attempts, _warnings, _degraded = await self._fetch_current(
            point,
            sources=sources,
            require=require,
            fill_missing=fill_missing,
        )
        data = self._apply_cache_flag(data, "refresh")
        self._store_current(key, point, data)
        return data

    async def refresh_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 15,
        sources: list[str] | None = None,
        require: list[str] | None = None,
    ) -> ForecastSeries:
        params = {"minutes": int(minutes), "step_minutes": int(step_minutes)}
        key = self.cache.make_key("forecast", point, sources, params)
        route = await self.router.fetch_forecast(
            point,
            minutes=minutes,
            step_minutes=step_minutes,
            sources=sources,
            require=require,
        )
        data = self._apply_cache_flag(route.data, "refresh")
        self._store_forecast(key, point, data, params)
        return data

    # ------------------------------------------------------------------
    # 历史
    # ------------------------------------------------------------------
    def get_history(
        self,
        point: GeoPoint,
        *,
        start: datetime | None,
        end: datetime | None,
        product: str = "current",
        limit: int = 500,
    ) -> list[HistorySample]:
        rows = self.db.list_samples(
            lat=round(point.lat, self.precision),
            lon=round(point.lon, self.precision),
            start=start,
            end=end,
            product=product,
            limit=limit,
        )
        return [HistorySample.model_validate(row) for row in rows]

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    @staticmethod
    def _apply_cache_flag(
        data: WeatherNow | ForecastSeries,
        flag: str,
    ):
        return data.model_copy(
            update={"source": data.source.model_copy(update={"cache": flag})}
        )

    async def _fetch_current(
        self,
        point: GeoPoint,
        *,
        sources: list[str] | None,
        require: list[str] | None,
        fill_missing: bool,
    ) -> tuple[WeatherNow, list[SourceInfo], list[str], bool]:
        route = await self.router.fetch_current(
            point, sources=sources, require=require
        )
        data = route.data
        attempts = list(route.attempts)
        warnings = list(route.warnings)
        degraded = route.degraded

        if not fill_missing or not self.fill_missing_fields:
            return data, attempts, warnings, degraded

        missing = [
            field for field in self.fill_missing_fields
            if getattr(data, field, None) is None
        ]
        if not missing:
            return data, attempts, warnings, degraded

        attempted = {item.id for item in attempts}
        fallback_ids = [
            source_id for source_id in self.fill_missing_from
            if source_id != data.source.id and source_id not in attempted
        ]
        if not fallback_ids:
            return data, attempts, warnings, degraded

        fallback_require = [
            _FIELD_CAPABILITIES.get(field, field) for field in missing
        ]
        try:
            fallback = await self.router.fetch_current(
                point,
                sources=fallback_ids,
                require=fallback_require,
            )
        except Exception as exc:
            warnings.append(f"补齐 {', '.join(missing)} 失败：{exc}")
            degraded = True
            return data, attempts, warnings, degraded

        updates: dict[str, Any] = {}
        field_sources = dict(data.field_sources)
        for field in missing:
            value = getattr(fallback.data, field, None)
            if value is not None:
                updates[field] = value
                field_sources[field] = fallback.data.source.id

        if updates:
            data = data.model_copy(
                update={
                    **updates,
                    "field_sources": field_sources,
                }
            )
            warnings.append(
                "补齐字段：" + "、".join(
                    f"{field}←{source_id}"
                    for field, source_id in field_sources.items()
                    if field in updates
                )
            )
        attempts.extend(fallback.attempts)
        warnings.extend(fallback.warnings)
        degraded = degraded or fallback.degraded
        return data, attempts, warnings, degraded

    def _cache_meta(
        self,
        data: WeatherNow,
        request_id: str,
        *,
        cache: str,
        stale: bool,
        age_minutes: float = 0.0,
    ) -> ResponseMeta:
        sources = [data.source]
        warnings: list[str] = []
        fallback_ids = sorted(
            {
                source_id
                for source_id in data.field_sources.values()
                if source_id != data.source.id
            }
        )
        for source_id in fallback_ids:
            sources.append(
                SourceInfo(id=source_id, status="ok", cache=cache)
            )
        if data.field_sources:
            warnings.append(
                "补齐字段：" + "、".join(
                    f"{field}←{source_id}"
                    for field, source_id in data.field_sources.items()
                )
            )
        if stale:
            warnings.append(
                f"返回 {age_minutes:.0f} 分钟前的缓存数据，后台刷新中"
            )
        return build_meta(
            request_id=request_id,
            primary_source=data.source.id,
            sources=sources,
            stale=stale,
            degraded=stale,
            cache=cache,
            warnings=warnings,
        )

    def _store_current(self, key: str, point: GeoPoint, data: WeatherNow) -> None:
        self.cache.set(
            key,
            data.model_dump(mode="json"),
            source=data.source.id,
            product="current",
            ttl_s=self.ttl_current,
        )
        self.db.record_sample(
            source=data.source.id,
            product="current",
            lat=round(point.lat, self.precision),
            lon=round(point.lon, self.precision),
            observed_at=data.observed_at,
            fetched_at=data.fetched_at,
            payload=data.model_dump(mode="json"),
            latency_ms=data.source.latency_ms,
        )

    def _store_forecast(
        self,
        key: str,
        point: GeoPoint,
        data: ForecastSeries,
        params: dict[str, Any],
    ) -> None:
        self.cache.set(
            key,
            data.model_dump(mode="json"),
            source=data.source.id,
            product="forecast",
            ttl_s=self.ttl_forecast,
        )
        self.db.record_sample(
            source=data.source.id,
            product="forecast",
            lat=round(point.lat, self.precision),
            lon=round(point.lon, self.precision),
            observed_at=data.issued_at,
            fetched_at=data.fetched_at,
            payload=data.model_dump(mode="json"),
            latency_ms=data.source.latency_ms,
        )

    def _schedule_refresh(
        self,
        key: str,
        product: str,
        point: GeoPoint,
        sources: list[str] | None,
        require: list[str] | None,
        params: dict[str, Any],
        fill_missing: bool = False,
    ) -> None:
        if key in self._refreshing:
            return
        self._refreshing.add(key)
        task = asyncio.create_task(
            self._background_refresh(
                key,
                product,
                point,
                sources,
                require,
                params,
                fill_missing,
            )
        )
        self._refresh_tasks.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._refresh_tasks.discard(finished)
            self._refreshing.discard(key)

        task.add_done_callback(_done)

    async def _background_refresh(
        self,
        key: str,
        product: str,
        point: GeoPoint,
        sources: list[str] | None,
        require: list[str] | None,
        params: dict[str, Any],
        fill_missing: bool = False,
    ) -> None:
        try:
            if product == "current":
                data, _attempts, _warnings, _degraded = await self._fetch_current(
                    point,
                    sources=sources,
                    require=require,
                    fill_missing=fill_missing,
                )
                data = self._apply_cache_flag(data, "refresh")
                self._store_current(key, point, data)
            else:
                route = await self.router.fetch_forecast(
                    point,
                    minutes=int(params.get("minutes", 360)),
                    step_minutes=int(params.get("step_minutes", 15)),
                    sources=sources,
                    require=require,
                )
                data = self._apply_cache_flag(route.data, "refresh")
                self._store_forecast(key, point, data, params)
            self.logger.info(
                "background refresh ok",
                extra={"source": data.source.id, "cache": "refresh"},
            )
        except Exception as exc:
            self.logger.warning(
                "background refresh failed",
                extra={"error_code": getattr(exc, "code", type(exc).__name__)},
            )
