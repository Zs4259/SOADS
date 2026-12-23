"""按区域/能力/健康度选择上游，失败自动切换。"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from ..adapters.registry import SourceRegistry
from ..domain.errors import EnvError, NoSourceAvailable, SourceNotConfigured
from ..domain.models import (
    ForecastSeries,
    GeoPoint,
    SourceInfo,
    SpaceWeatherNow,
    WeatherNow,
)
from ..domain.types import now_utc
from ..infra.budget import BudgetGuard
from ..infra.circuit import CircuitBreaker
from ..infra.db import Database

T = TypeVar("T")


@dataclass
class RouteResult(Generic[T]):
    data: T
    attempts: list[SourceInfo] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def degraded(self) -> bool:
        return any(item.status != "ok" for item in self.attempts) or len(self.attempts) > 1


class _BaseRouter:
    def __init__(
        self,
        *,
        registry: SourceRegistry,
        config: dict[str, Any],
        db: Database,
        circuit: CircuitBreaker,
        logger: logging.Logger,
        offline: bool = False,
        budget: BudgetGuard | None = None,
    ) -> None:
        self.registry = registry
        self.config = config
        self.db = db
        self.circuit = circuit
        self.logger = logger
        self.offline = offline
        self.budget = budget

    def _finish_success(
        self,
        source_id: str,
        started: float,
        attempts: list[SourceInfo],
    ) -> None:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        self.circuit.record_success(source_id)
        self.db.record_success(source_id, latency_ms)

    def _finish_failure(
        self,
        source_id: str,
        exc: Exception,
        started: float,
        attempts: list[SourceInfo],
    ) -> None:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        self.circuit.record_failure(source_id)
        self.db.record_failure(source_id, str(exc), latency_ms)
        attempts.append(
            SourceInfo(
                id=source_id,
                status="error",
                latency_ms=latency_ms,
                error=f"{type(exc).__name__}: {exc}",
            )
        )
        self.logger.warning(
            "upstream failed",
            extra={
                "source": source_id,
                "latency_ms": latency_ms,
                "error_code": getattr(exc, "code", type(exc).__name__),
            },
        )


class WeatherRouter(_BaseRouter):
    def _in_cn(self, point: GeoPoint) -> bool:
        weather_cfg = self.config.get("weather") or {}
        bbox = weather_cfg.get("cn_bbox") or [18.0, 73.0, 54.0, 136.0]
        min_lat, min_lon, max_lat, max_lon = bbox
        return min_lat <= point.lat <= max_lat and min_lon <= point.lon <= max_lon

    def _candidate_ids(
        self,
        point: GeoPoint,
        requested: list[str] | None,
        require: list[str] | None,
        product: str = "current",
    ) -> list[str]:
        if requested:
            missing = [sid for sid in requested if sid not in self.registry.weather]
            if missing:
                raise SourceNotConfigured(
                    f"数据源未配置：{', '.join(missing)}",
                    details={"requested": requested, "available": sorted(self.registry.weather)},
                )
            candidates = list(requested)
        else:
            weather_cfg = self.config.get("weather") or {}
            order_key = "cn_order" if self._in_cn(point) else "default_order"
            candidates = list(weather_cfg.get(order_key) or [])
            candidates = [sid for sid in candidates if sid in self.registry.weather]
            if not candidates:
                if self.offline:
                    candidates = [
                        sid for sid in self.registry.weather if sid.startswith("mock")
                    ]
                if not candidates:
                    raise NoSourceAvailable(
                        "当前区域没有可用的气象数据源",
                        details={"configured_order": weather_cfg.get(order_key) or []},
                    )

        required = set(require or [])
        if product:
            required.add(product)
        if required:
            filtered = [
                sid for sid in candidates
                if required.issubset(set(self.registry.weather[sid].capabilities))
            ]
            if not filtered:
                raise NoSourceAvailable(
                    "没有数据源同时具备所需字段/产品",
                    details={
                        "require": sorted(required),
                        "product": product,
                        "candidates": {
                            sid: sorted(self.registry.weather[sid].capabilities)
                            for sid in candidates
                        },
                    },
                )
            candidates = filtered
        return candidates

    async def fetch_current(
        self,
        point: GeoPoint,
        *,
        sources: list[str] | None = None,
        require: list[str] | None = None,
    ) -> RouteResult[WeatherNow]:
        candidate_ids = self._candidate_ids(
            point, sources, require, product="current"
        )
        attempts: list[SourceInfo] = []
        warnings: list[str] = []
        last_error: Exception | None = None

        for source_id in candidate_ids:
            if not self.circuit.allow(source_id):
                attempts.append(
                    SourceInfo(id=source_id, status="error", error="circuit_open")
                )
                warnings.append(f"{source_id}: 熔断器打开，已跳过")
                continue
            if self.budget is not None and not self.budget.allow(source_id):
                attempts.append(
                    SourceInfo(
                        id=source_id,
                        status="error",
                        error="daily_budget_exceeded",
                    )
                )
                warnings.append(f"{source_id}: 今日调用额度已用尽，已跳过")
                continue
            adapter = self.registry.weather[source_id]
            started = time.perf_counter()
            try:
                data = await adapter.fetch_current(point)
            except Exception as exc:
                self._finish_failure(source_id, exc, started, attempts)
                warnings.append(f"{source_id}: {exc}")
                last_error = exc
                continue

            self._finish_success(source_id, started, attempts)
            attempts.append(
                SourceInfo(
                    id=source_id,
                    model_name=data.source.model_name,
                    status="ok",
                    latency_ms=data.source.latency_ms,
                    fetched_at=data.fetched_at,
                )
            )
            return RouteResult(data=data, attempts=attempts, warnings=warnings)

        self._raise_if_all_failed(last_error, attempts)

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int,
        step_minutes: int,
        sources: list[str] | None = None,
        require: list[str] | None = None,
    ) -> RouteResult[ForecastSeries]:
        candidate_ids = self._candidate_ids(
            point, sources, require, product="forecast"
        )
        attempts: list[SourceInfo] = []
        warnings: list[str] = []
        last_error: Exception | None = None

        for source_id in candidate_ids:
            if not self.circuit.allow(source_id):
                attempts.append(
                    SourceInfo(id=source_id, status="error", error="circuit_open")
                )
                warnings.append(f"{source_id}: 熔断器打开，已跳过")
                continue
            if self.budget is not None and not self.budget.allow(source_id):
                attempts.append(
                    SourceInfo(
                        id=source_id,
                        status="error",
                        error="daily_budget_exceeded",
                    )
                )
                warnings.append(f"{source_id}: 今日调用额度已用尽，已跳过")
                continue
            adapter = self.registry.weather[source_id]
            started = time.perf_counter()
            try:
                data = await adapter.fetch_forecast(
                    point,
                    minutes=minutes,
                    step_minutes=step_minutes,
                )
            except Exception as exc:
                self._finish_failure(source_id, exc, started, attempts)
                warnings.append(f"{source_id}: {exc}")
                last_error = exc
                continue

            self._finish_success(source_id, started, attempts)
            attempts.append(
                SourceInfo(
                    id=source_id,
                    model_name=data.source.model_name,
                    status="ok",
                    latency_ms=data.source.latency_ms,
                    fetched_at=data.fetched_at,
                )
            )
            return RouteResult(data=data, attempts=attempts, warnings=warnings)

        self._raise_if_all_failed(last_error, attempts)

    @staticmethod
    def _raise_if_all_failed(
        last_error: Exception | None,
        attempts: list[SourceInfo],
        *,
        label: str = "气象",
    ) -> None:
        details = {"attempts": [item.model_dump(mode="json") for item in attempts]}
        if isinstance(last_error, EnvError):
            last_error.details = {**(last_error.details or {}), **details}
            raise last_error
        raise NoSourceAvailable(
            f"所有候选{label}源均失败",
            details=details,
        ) from last_error


class SpaceRouter(_BaseRouter):
    def _candidate_ids(self, requested: list[str] | None) -> list[str]:
        if requested:
            missing = [sid for sid in requested if sid not in self.registry.space]
            if missing:
                raise SourceNotConfigured(
                    f"空间天气源未配置：{', '.join(missing)}",
                    details={"requested": requested, "available": sorted(self.registry.space)},
                )
            return list(requested)

        space_cfg = self.config.get("space") or {}
        candidates = [
            sid for sid in (space_cfg.get("order") or ["swpc"])
            if sid in self.registry.space
        ]
        if not candidates:
            if self.offline:
                candidates = [
                    sid for sid in self.registry.space if sid.startswith("mock")
                ]
            if not candidates:
                raise NoSourceAvailable("没有可用的空间天气数据源")
        return candidates

    async def fetch_current(
        self,
        *,
        sources: list[str] | None = None,
    ) -> RouteResult[SpaceWeatherNow]:
        candidate_ids = self._candidate_ids(sources)
        attempts: list[SourceInfo] = []
        warnings: list[str] = []
        last_error: Exception | None = None

        for source_id in candidate_ids:
            if not self.circuit.allow(source_id):
                attempts.append(
                    SourceInfo(id=source_id, status="error", error="circuit_open")
                )
                warnings.append(f"{source_id}: 熔断器打开，已跳过")
                continue
            if self.budget is not None and not self.budget.allow(source_id):
                attempts.append(
                    SourceInfo(
                        id=source_id,
                        status="error",
                        error="daily_budget_exceeded",
                    )
                )
                warnings.append(f"{source_id}: 今日调用额度已用尽，已跳过")
                continue
            adapter = self.registry.space[source_id]
            started = time.perf_counter()
            try:
                data = await adapter.fetch_current()
            except Exception as exc:
                self._finish_failure(source_id, exc, started, attempts)
                warnings.append(f"{source_id}: {exc}")
                last_error = exc
                continue

            self._finish_success(source_id, started, attempts)
            attempts.append(
                SourceInfo(
                    id=source_id,
                    model_name=data.source.model_name,
                    status="ok",
                    latency_ms=data.source.latency_ms,
                    fetched_at=data.fetched_at,
                )
            )
            return RouteResult(data=data, attempts=attempts, warnings=warnings)

        WeatherRouter._raise_if_all_failed(
            last_error,
            attempts,
            label="空间天气",
        )
