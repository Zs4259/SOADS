"""MET Norway Locationforecast 2.0 适配器（全球对照，免 Key）。

MET Norway 的 compact 响应是逐小时 timeseries；没有阵风和 0°C 层，
定位为海外/全球备选源，不替代 Open-Meteo 的完整字段。
"""
from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from ..domain.errors import UpstreamBadData
from ..domain.models import (
    ForecastPoint,
    ForecastSeries,
    GeoPoint,
    SourceInfo,
    WeatherNow,
)
from ..domain.types import now_utc, parse_utc
from .http import JsonHttpClient
from .util import safe_float


def _instant(details: dict[str, Any] | None) -> dict[str, Any]:
    return (details or {}).get("instant", {}).get("details", {}) or {}


def _next_hour(details: dict[str, Any] | None) -> dict[str, Any]:
    return ((details or {}).get("next_1_hours") or {}).get("details", {}) or {}


class MetNorwayAdapter:
    id = "met_norway"
    capabilities = {
        "current",
        "forecast",
        "precip",
        "wind",
        "temperature",
        "humidity",
        "pressure",
    }

    def __init__(self, http: JsonHttpClient, *, base_url: str) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def _fetch(self, point: GeoPoint) -> tuple[dict[str, Any], float]:
        started = time.perf_counter()
        data = await self.http.get_json(
            self.base_url,
            params={"lat": round(point.lat, 4), "lon": round(point.lon, 4)},
        )
        latency = (time.perf_counter() - started) * 1000.0
        if not isinstance(data, dict):
            raise UpstreamBadData("MET Norway 响应不是对象", source=self.id)
        properties = data.get("properties") or {}
        timeseries = properties.get("timeseries") or []
        if not isinstance(timeseries, list) or not timeseries:
            raise UpstreamBadData("MET Norway 响应缺少 timeseries", source=self.id)
        return data, latency

    @staticmethod
    def _entry_time(entry: dict[str, Any]):
        try:
            return parse_utc(entry.get("time"))
        except ValueError:
            return None

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        data, latency = await self._fetch(point)
        timeseries = data["properties"]["timeseries"]
        # compact 首条通常是当前时次；取离当前时刻最近的条目，避免把下一小时当实况。
        candidates = []
        for entry in timeseries:
            at = self._entry_time(entry)
            if at is not None:
                candidates.append((abs((at - now).total_seconds()), at, entry))
        if not candidates:
            raise UpstreamBadData("MET Norway 没有可解析时次", source=self.id)
        _, observed, entry = min(candidates, key=lambda item: item[0])
        details = entry.get("data") or {}
        instant = _instant(details)
        next_hour = _next_hour(details)
        precip = safe_float(next_hour.get("precipitation_amount"))

        return WeatherNow(
            location=point,
            observed_at=observed,
            fetched_at=now,
            # next_1_hours 的 precipitation_amount 是未来 1 小时累计，可直接视为 mm/h
            precip_rate_mm_h=precip,
            wind_speed_ms=safe_float(instant.get("wind_speed")),
            wind_dir_deg=safe_float(instant.get("wind_from_direction")),
            temperature_c=safe_float(instant.get("air_temperature")),
            humidity_pct=safe_float(instant.get("relative_humidity")),
            pressure_hpa=safe_float(instant.get("air_pressure_at_sea_level")),
            cloud_cover_pct=safe_float(instant.get("cloud_area_fraction")),
            source=SourceInfo(
                id=self.id,
                model_name="met_norway_compact",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 60,
    ) -> ForecastSeries:
        if step_minutes < 60:
            raise UpstreamBadData(
                "MET Norway compact 仅提供逐小时预报，step_minutes 至少为 60",
                source=self.id,
            )
        now = now_utc()
        data, latency = await self._fetch(point)
        properties = data["properties"]
        timeseries = properties["timeseries"]
        try:
            issued_at = parse_utc((properties.get("meta") or {}).get("updated_at")) or now
        except ValueError:
            issued_at = now
        end = now + timedelta(minutes=max(15, minutes))
        points: list[ForecastPoint] = []
        for entry in timeseries:
            valid_at = self._entry_time(entry)
            if valid_at is None or valid_at < now - timedelta(minutes=1) or valid_at > end:
                continue
            details = entry.get("data") or {}
            instant = _instant(details)
            next_hour = _next_hour(details)
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    precip_rate_mm_h=safe_float(next_hour.get("precipitation_amount")),
                    wind_speed_ms=safe_float(instant.get("wind_speed")),
                    temperature_c=safe_float(instant.get("air_temperature")),
                    freezing_level_m_asl=None,
                )
            )
        if not points:
            raise UpstreamBadData("MET Norway 时间窗内没有预报点", source=self.id)
        return ForecastSeries(
            location=point,
            issued_at=issued_at,
            fetched_at=now,
            step_minutes=60,
            points=points,
            source=SourceInfo(
                id=self.id,
                model_name="met_norway_compact",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )
