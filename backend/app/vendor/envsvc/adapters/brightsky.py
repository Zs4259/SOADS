"""Bright Sky (DWD) 适配器：德国/周边的官方地方源，免 Key。

Bright Sky 的 current_weather 提供 10/30/60 分钟降水累计和阵风，适合
做柏林点位的“地方源 vs 全球模式”对照；它不是全球源，也不能替代
Open-Meteo 的 0°C 层。天气端点返回逐小时记录，因此短临预报只支持
step_minutes >= 60。
"""
from __future__ import annotations

import time
from datetime import date, timedelta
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


def _condition_type(condition: str | None) -> str | None:
    text = (condition or "").lower()
    if "thunder" in text:
        return "thunderstorm"
    if "snow" in text or "sleet" in text:
        return "snow"
    if "rain" in text or "hail" in text:
        return "rain"
    return None


def _precip_rate(weather: dict[str, Any]) -> float | None:
    """优先用 10 min 窗口，其次 30/60 min，统一到 mm/h。"""
    for key, factor in (("precipitation_10", 6.0), ("precipitation_30", 2.0), ("precipitation_60", 1.0)):
        value = safe_float(weather.get(key))
        if value is not None:
            return value * factor
    return None


class BrightSkyAdapter:
    id = "brightsky"
    capabilities = {
        "current",
        "forecast",
        "precip",
        "gust",
        "wind",
        "temperature",
        "humidity",
        "pressure",
    }

    def __init__(self, http: JsonHttpClient, *, base_url: str) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        started = time.perf_counter()
        data = await self.http.get_json(
            f"{self.base_url}/current_weather",
            params={"lat": round(point.lat, 4), "lon": round(point.lon, 4)},
        )
        latency = (time.perf_counter() - started) * 1000.0
        if not isinstance(data, dict) or not isinstance(data.get("weather"), dict):
            raise UpstreamBadData("Bright Sky 响应缺少 weather", source=self.id)
        weather = data["weather"]
        try:
            observed = parse_utc(weather.get("timestamp")) or now
        except ValueError:
            observed = now
        wind_kmh = safe_float(weather.get("wind_speed_10"))
        gust_kmh = safe_float(weather.get("wind_gust_speed_10"))
        visibility = safe_float(weather.get("visibility"))

        return WeatherNow(
            location=point,
            observed_at=observed,
            fetched_at=now,
            precip_rate_mm_h=_precip_rate(weather),
            precip_type=_condition_type(weather.get("condition")),
            wind_speed_ms=(wind_kmh / 3.6) if wind_kmh is not None else None,
            wind_gust_ms=(gust_kmh / 3.6) if gust_kmh is not None else None,
            wind_dir_deg=safe_float(weather.get("wind_direction_10")),
            temperature_c=safe_float(weather.get("temperature")),
            humidity_pct=safe_float(weather.get("relative_humidity")),
            pressure_hpa=safe_float(weather.get("pressure_msl")),
            cloud_cover_pct=safe_float(weather.get("cloud_cover")),
            visibility_m=visibility,
            source=SourceInfo(
                id=self.id,
                model_name="brightsky_dwd",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def _fetch_day(self, point: GeoPoint, day: date) -> list[dict[str, Any]]:
        data = await self.http.get_json(
            f"{self.base_url}/weather",
            params={
                "lat": round(point.lat, 4),
                "lon": round(point.lon, 4),
                "date": day.isoformat(),
                "tz": "UTC",
            },
        )
        if not isinstance(data, dict):
            raise UpstreamBadData("Bright Sky weather 响应不是对象", source=self.id)
        rows = data.get("weather") or []
        return [row for row in rows if isinstance(row, dict)]

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 60,
    ) -> ForecastSeries:
        if step_minutes < 60:
            raise UpstreamBadData(
                "Bright Sky 天气端点仅提供逐小时预报，step_minutes 至少为 60",
                source=self.id,
            )
        now = now_utc()
        started = time.perf_counter()
        rows = await self._fetch_day(point, now.date())
        # 临近午夜时补下一天，保证 1~6 h 窗口有数据。
        if now.hour >= 20:
            rows.extend(await self._fetch_day(point, now.date() + timedelta(days=1)))
        latency = (time.perf_counter() - started) * 1000.0
        end = now + timedelta(minutes=max(15, minutes))
        points: list[ForecastPoint] = []
        seen: set[str] = set()
        for row in rows:
            raw_time = row.get("timestamp")
            if raw_time in seen:
                continue
            seen.add(str(raw_time))
            try:
                valid_at = parse_utc(raw_time)
            except ValueError:
                continue
            if valid_at is None or valid_at < now - timedelta(minutes=1) or valid_at > end:
                continue
            wind_kmh = safe_float(row.get("wind_speed"))
            gust_kmh = safe_float(row.get("wind_gust_speed"))
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    # Bright Sky 的 precipitation 为上一小时累计 mm，即 mm/h
                    precip_rate_mm_h=safe_float(row.get("precipitation")),
                    precip_probability_pct=safe_float(
                        row.get("precipitation_probability")
                    ),
                    wind_speed_ms=(wind_kmh / 3.6) if wind_kmh is not None else None,
                    wind_gust_ms=(gust_kmh / 3.6) if gust_kmh is not None else None,
                    temperature_c=safe_float(row.get("temperature")),
                )
            )
        if not points:
            raise UpstreamBadData("Bright Sky 时间窗内没有预报点", source=self.id)
        points.sort(key=lambda item: item.valid_at)
        return ForecastSeries(
            location=point,
            issued_at=now,
            fetched_at=now,
            step_minutes=60,
            points=points,
            source=SourceInfo(
                id=self.id,
                model_name="brightsky_dwd",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )
