"""空间天气查询服务。"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..domain.errors import NoSourceAvailable, SourceNotConfigured
from ..domain.models import ResponseMeta, SourceInfo, SpaceWeatherAlert, SpaceWeatherNow
from ..domain.types import now_utc, parse_utc, to_utc_z
from ..infra.db import Database
from .cache import CacheService
from .meta import build_meta
from .routing import SpaceRouter

_CACHE_PREFIX = "space:current"


class SpaceService:
    def __init__(
        self,
        *,
        router: SpaceRouter,
        cache: CacheService,
        db: Database,
        config: dict[str, Any],
        logger: logging.Logger,
        event_source: Any | None = None,
    ) -> None:
        self.router = router
        self.cache = cache
        self.db = db
        self.logger = logger
        self.event_source = event_source
        space_cfg = config.get("space") or {}
        self.ttl = float(space_cfg.get("ttl_s", 300))
        self.max_stale = float(space_cfg.get("max_stale_s", 86400))
        self.event_ttl = float(space_cfg.get("event_ttl_s", self.ttl))
        self.event_cache_key = "space:events:donki"
        self._refreshing: set[str] = set()
        self._refresh_tasks: set[asyncio.Task] = set()

    def _key(self, sources: list[str] | None) -> str:
        return f"{_CACHE_PREFIX}:{','.join(sources) if sources else 'auto'}"

    async def get_current(
        self,
        *,
        sources: list[str] | None = None,
        allow_stale: bool = True,
        request_id: str = "",
    ) -> tuple[SpaceWeatherNow, ResponseMeta]:
        key = self._key(sources)
        entry = self.cache.get(key)
        now = now_utc()

        if entry is not None and entry.is_fresh(now):
            data = self._apply_cache_flag(
                SpaceWeatherNow.model_validate(entry.payload), "hit"
            )
            return data, self._meta(data, request_id, cache="hit")

        if entry is not None and allow_stale and entry.is_stale_ok(self.max_stale, now):
            data = self._apply_cache_flag(
                SpaceWeatherNow.model_validate(entry.payload), "stale"
            )
            self._schedule_refresh(key, sources)
            warnings = list(data.warnings) + [
                f"返回 {entry.age_s(now) / 60.0:.0f} 分钟前的缓存空间天气，后台刷新中"
            ]
            return data, self._meta(
                data,
                request_id,
                cache="stale",
                stale=True,
                degraded=True,
                warnings=warnings,
            )

        route = await self.router.fetch_current(sources=sources)
        data = self._apply_cache_flag(route.data, "miss")
        self._store(key, data)
        return data, self._meta(
            data,
            request_id,
            cache="miss",
            degraded=route.degraded or bool(data.warnings),
            sources=route.attempts,
            warnings=route.warnings + list(data.warnings),
        )

    async def get_events(
        self,
        *,
        sources: list[str] | None = None,
        allow_stale: bool = True,
        request_id: str = "",
        limit: int = 5,
    ) -> tuple[list[SpaceWeatherAlert], ResponseMeta]:
        """合并 SWPC 告警和 DONKI 的 CME/通知/GST 事件。"""
        requested = set(sources or [])
        unsupported = requested - {"swpc", "donki"}
        if unsupported:
            raise SourceNotConfigured(
                f"空间天气事件源未配置：{', '.join(sorted(unsupported))}",
                details={"requested": sorted(requested), "available": ["swpc", "donki"]},
            )
        if "donki" in requested and self.event_source is None:
            raise SourceNotConfigured(
                "DONKI 未配置：请在 .env 设置 ENVSVC_DONKI_API_KEY",
                details={"requested": sorted(requested), "available": ["swpc"]},
            )

        alerts: list[SpaceWeatherAlert] = []
        meta_sources: list[SourceInfo] = []
        warnings: list[str] = []
        primary: str | None = None
        stale = False
        current_attempted = False
        donki_attempted = False

        if not requested or "swpc" in requested:
            current_attempted = True
            try:
                data, meta = await self.get_current(
                    sources=["swpc"] if requested else None,
                    allow_stale=allow_stale,
                    request_id=request_id,
                )
                alerts.extend(data.alerts)
                meta_sources.extend(meta.sources)
                warnings.extend(meta.warnings)
                primary = data.source.id
                stale = stale or meta.stale
            except Exception as exc:
                warnings.append(f"SWPC: {exc}")

        if not requested or "donki" in requested:
            donki_attempted = True
            if self.event_source is not None:
                try:
                    donki_alerts, donki_source, donki_warnings, donki_stale = (
                        await self._get_donki_events(allow_stale=allow_stale)
                    )
                    alerts.extend(donki_alerts)
                    meta_sources.append(donki_source)
                    warnings.extend(donki_warnings)
                    primary = primary or "donki"
                    stale = stale or donki_stale
                except Exception as exc:
                    warnings.append(f"DONKI: {exc}")

        if not meta_sources:
            raise NoSourceAvailable(
                "空间天气事件源均不可用",
                details={
                    "warnings": warnings,
                    "swpc_attempted": current_attempted,
                    "donki_attempted": donki_attempted,
                },
            )

        unique: dict[tuple[Any, ...], SpaceWeatherAlert] = {}
        for alert in alerts:
            unique[(alert.product_id, alert.issued_at, alert.summary)] = alert
        ordered = sorted(
            unique.values(),
            key=lambda alert: alert.issued_at or now_utc(),
            reverse=True,
        )
        meta = build_meta(
            request_id=request_id,
            primary_source=primary,
            sources=meta_sources,
            stale=stale,
            degraded=bool(warnings) or stale,
            cache="mixed" if len(meta_sources) > 1 else "miss",
            warnings=warnings,
        )
        return ordered[: max(1, limit)], meta

    async def _get_donki_events(
        self,
        *,
        allow_stale: bool,
    ) -> tuple[list[SpaceWeatherAlert], SourceInfo, list[str], bool]:
        now = now_utc()
        entry = self.cache.get(self.event_cache_key)
        if entry is not None and entry.is_fresh(now):
            payload = entry.payload or {}
            alerts = [
                SpaceWeatherAlert.model_validate(item)
                for item in payload.get("alerts", [])
            ]
            source = SourceInfo(
                id="donki",
                model_name="nasa_donki",
                status="ok",
                fetched_at=parse_utc(payload.get("fetched_at")) or entry.created_at,
                cache="hit",
            )
            return alerts, source, list(payload.get("warnings") or []), False

        if (
            entry is not None
            and allow_stale
            and entry.is_stale_ok(self.max_stale, now)
        ):
            payload = entry.payload or {}
            alerts = [
                SpaceWeatherAlert.model_validate(item)
                for item in payload.get("alerts", [])
            ]
            source = SourceInfo(
                id="donki",
                model_name="nasa_donki",
                status="stale",
                fetched_at=parse_utc(payload.get("fetched_at")) or entry.created_at,
                cache="stale",
            )
            return (
                alerts,
                source,
                [f"DONKI: 返回 {entry.age_s(now) / 60.0:.0f} 分钟前的缓存事件"],
                True,
            )

        try:
            events = await self.event_source.fetch_events()
        except Exception:
            if (
                entry is not None
                and allow_stale
                and entry.is_stale_ok(self.max_stale, now)
            ):
                payload = entry.payload or {}
                alerts = [
                    SpaceWeatherAlert.model_validate(item)
                    for item in payload.get("alerts", [])
                ]
                source = SourceInfo(
                    id="donki",
                    model_name="nasa_donki",
                    status="stale",
                    fetched_at=parse_utc(payload.get("fetched_at")) or entry.created_at,
                    cache="stale",
                )
                return (
                    alerts,
                    source,
                    [f"DONKI: 上游失败，返回 {entry.age_s(now) / 60.0:.0f} 分钟前的缓存事件"],
                    True,
                )
            raise

        payload = {
            "alerts": [alert.model_dump(mode="json") for alert in events.alerts],
            "warnings": list(events.warnings),
            "fetched_at": to_utc_z(events.fetched_at or now),
        }
        self.cache.set(
            self.event_cache_key,
            payload,
            source="donki",
            product="space_events",
            ttl_s=self.event_ttl,
        )
        source = SourceInfo(
            id="donki",
            model_name="nasa_donki",
            status="ok",
            latency_ms=events.latency_ms,
            fetched_at=events.fetched_at,
            cache="miss",
        )
        return list(events.alerts), source, list(events.warnings), False

    async def refresh_current(
        self,
        *,
        sources: list[str] | None = None,
    ) -> SpaceWeatherNow:
        key = self._key(sources)
        route = await self.router.fetch_current(sources=sources)
        data = self._apply_cache_flag(route.data, "refresh")
        self._store(key, data)
        # 调度器会周期性调用 refresh_current；这里把空间天气快照落历史表。
        try:
            self.db.record_space_sample(
                source=data.source.id,
                product="current",
                observed_at=data.observed_at,
                fetched_at=data.fetched_at,
                payload=data.model_dump(mode="json"),
                latency_ms=data.source.latency_ms,
            )
        except Exception as exc:
            self.logger.warning(
                "space sample persist failed",
                extra={"error_code": type(exc).__name__},
            )
        return data

    async def refresh_events(
        self,
        *,
        sources: list[str] | None = None,
    ) -> list[SpaceWeatherAlert]:
        """把当前有效事件快照落库；事件频率低，建议 10 min 调度一次。"""
        now = now_utc()
        alerts, meta = await self.get_events(
            sources=sources,
            allow_stale=False,
            request_id="scheduled-space-events",
            limit=50,
        )
        source_label = "+".join(
            sorted({item.id for item in meta.sources if item.id})
        ) or "space_events"
        try:
            self.db.record_space_sample(
                source=source_label,
                product="events",
                observed_at=now,
                fetched_at=now,
                payload={
                    "alerts": [alert.model_dump(mode="json") for alert in alerts],
                    "warnings": list(meta.warnings),
                },
                latency_ms=None,
            )
        except Exception as exc:
            self.logger.warning(
                "space events persist failed",
                extra={"error_code": type(exc).__name__},
            )
        return alerts

    def _store(self, key: str, data: SpaceWeatherNow) -> None:
        self.cache.set(
            key,
            data.model_dump(mode="json"),
            source=data.source.id,
            product="space_current",
            ttl_s=self.ttl,
        )

    @staticmethod
    def _apply_cache_flag(data: SpaceWeatherNow, flag: str) -> SpaceWeatherNow:
        return data.model_copy(
            update={"source": data.source.model_copy(update={"cache": flag})}
        )

    def _meta(
        self,
        data: SpaceWeatherNow,
        request_id: str,
        *,
        cache: str,
        stale: bool = False,
        degraded: bool = False,
        sources=None,
        warnings: list[str] | None = None,
    ) -> ResponseMeta:
        return build_meta(
            request_id=request_id,
            primary_source=data.source.id,
            sources=sources or [data.source],
            stale=stale,
            degraded=degraded,
            cache=cache,
            warnings=warnings if warnings is not None else list(data.warnings),
        )

    def _schedule_refresh(self, key: str, sources: list[str] | None) -> None:
        if key in self._refreshing:
            return
        self._refreshing.add(key)
        task = asyncio.create_task(self._background_refresh(key, sources))
        self._refresh_tasks.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._refresh_tasks.discard(finished)
            self._refreshing.discard(key)

        task.add_done_callback(_done)

    async def _background_refresh(
        self,
        key: str,
        sources: list[str] | None,
    ) -> None:
        try:
            route = await self.router.fetch_current(sources=sources)
            data = self._apply_cache_flag(route.data, "refresh")
            self._store(key, data)
            self.logger.info(
                "space weather background refresh ok",
                extra={"source": data.source.id, "cache": "refresh"},
            )
        except Exception as exc:
            self.logger.warning(
                "space weather background refresh failed",
                extra={"error_code": getattr(exc, "code", type(exc).__name__)},
            )
