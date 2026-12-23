"""Open-Meteo 适配器：全球气象基线，免 Key。"""
from __future__ import annotations

import time
from datetime import timedelta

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
from .util import nearest_value, safe_float, weather_code_type

_CURRENT_FIELDS = (
    "temperature_2m,relative_humidity_2m,precipitation,"
    "wind_speed_10m,wind_gusts_10m,wind_direction_10m,"
    "cloud_cover,pressure_msl,weather_code"
)
_HOURLY_FIELDS = (
    "freezing_level_height,temperature_2m,precipitation_probability,"
    "wind_direction_10m"
)
_MINUTELY_FIELDS = "precipitation,wind_speed_10m,wind_gusts_10m"


class OpenMeteoAdapter:
    id = "open_meteo"
    capabilities = {
        "current",
        "forecast",
        "precip",
        "gust",
        "wind",
        "freezing_level",
        "temperature",
    }

    def __init__(
        self,
        http: JsonHttpClient,
        *,
        base_url: str,
        model: str | None = None,
    ) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.model = (model or "").strip() or None

    def _params(self, point: GeoPoint) -> dict[str, object]:
        params: dict[str, object] = {
            "latitude": round(point.lat, 4),
            "longitude": round(point.lon, 4),
            "timezone": "UTC",
            "wind_speed_unit": "ms",
            "precipitation_unit": "mm",
            "temperature_unit": "celsius",
        }
        if self.model:
            params["models"] = self.model
        return params

    def _source(self, started: float, now) -> SourceInfo:
        return SourceInfo(
            id=self.id,
            model_name=self.model or "best_match",
            status="ok",
            latency_ms=round((time.perf_counter() - started) * 1000.0, 1),
            fetched_at=now,
        )

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        params = self._params(point)
        params.update({
            "current": _CURRENT_FIELDS,
            "hourly": "freezing_level_height",
            "forecast_days": 1,
        })
        started = time.perf_counter()
        data = await self.http.get_json(f"{self.base_url}/forecast", params=params)
        latency = (time.perf_counter() - started) * 1000.0

        current = data.get("current") if isinstance(data, dict) else None
        if not isinstance(current, dict):
            raise UpstreamBadData(
                "Open-Meteo 响应缺少 current 段",
                source=self.id,
            )

        observed = parse_utc(current.get("time")) or now
        hourly = data.get("hourly") or {}
        freezing = nearest_value(
            hourly.get("time") or [],
            hourly.get("freezing_level_height") or [],
            observed,
        )

        precipitation = safe_float(current.get("precipitation"))
        interval_s = safe_float(current.get("interval")) or 3600.0
        precip_rate = (
            precipitation * 3600.0 / interval_s
            if precipitation is not None and interval_s > 0
            else None
        )
        weather_code = current.get("weather_code")
        try:
            weather_code_int = int(weather_code) if weather_code is not None else None
        except (TypeError, ValueError):
            weather_code_int = None

        return WeatherNow(
            location=point,
            observed_at=observed,
            fetched_at=now,
            precip_rate_mm_h=precip_rate,
            precip_type=weather_code_type(weather_code_int),
            wind_speed_ms=safe_float(current.get("wind_speed_10m")),
            wind_gust_ms=safe_float(current.get("wind_gusts_10m")),
            wind_dir_deg=safe_float(current.get("wind_direction_10m")),
            temperature_c=safe_float(current.get("temperature_2m")),
            humidity_pct=safe_float(current.get("relative_humidity_2m")),
            pressure_hpa=safe_float(current.get("pressure_msl")),
            freezing_level_m_asl=freezing,
            cloud_cover_pct=safe_float(current.get("cloud_cover")),
            weather_code=weather_code_int,
            source=SourceInfo(
                id=self.id,
                model_name=self.model or "best_match",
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
        step_minutes: int = 15,
    ) -> ForecastSeries:
        if step_minutes >= 60:
            return await self._fetch_forecast_hourly(point, minutes=minutes)
        return await self._fetch_forecast_minutely(
            point,
            minutes=minutes,
            step_minutes=step_minutes,
        )

    async def _fetch_forecast_minutely(
        self,
        point: GeoPoint,
        *,
        minutes: int,
        step_minutes: int,
    ) -> ForecastSeries:
        now = now_utc()
        params = self._params(point)
        params.update({
            "minutely_15": _MINUTELY_FIELDS,
            "hourly": _HOURLY_FIELDS,
            "forecast_days": 2,
        })
        started = time.perf_counter()
        data = await self.http.get_json(f"{self.base_url}/forecast", params=params)
        latency = (time.perf_counter() - started) * 1000.0

        minutely = data.get("minutely_15") if isinstance(data, dict) else None
        if not isinstance(minutely, dict) or not minutely.get("time"):
            return await self._fetch_forecast_hourly(point, minutes=minutes)

        hourly = data.get("hourly") or {}
        hourly_times = hourly.get("time") or []
        hourly_temp = hourly.get("temperature_2m") or []
        hourly_freezing = hourly.get("freezing_level_height") or []
        hourly_prob = hourly.get("precipitation_probability") or []

        times = minutely.get("time") or []
        precip = minutely.get("precipitation") or []
        wind = minutely.get("wind_speed_10m") or []
        gust = minutely.get("wind_gusts_10m") or []

        start = now - timedelta(minutes=1)
        end = now + timedelta(minutes=int(minutes))
        points: list[ForecastPoint] = []
        for index, raw_time in enumerate(times):
            valid_at = parse_utc(raw_time)
            if valid_at is None or valid_at < start or valid_at > end:
                continue
            precip_rate = safe_float(precip[index]) if index < len(precip) else None
            if precip_rate is not None:
                # minutely_15 的 precipitation 是“每 15 分钟毫米数”
                precip_rate *= 4.0
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    precip_rate_mm_h=precip_rate,
                    precip_probability_pct=nearest_value(
                        hourly_times, hourly_prob, valid_at
                    ),
                    wind_speed_ms=(
                        safe_float(wind[index]) if index < len(wind) else None
                    ),
                    wind_gust_ms=(
                        safe_float(gust[index]) if index < len(gust) else None
                    ),
                    temperature_c=nearest_value(
                        hourly_times, hourly_temp, valid_at
                    ),
                    freezing_level_m_asl=nearest_value(
                        hourly_times, hourly_freezing, valid_at
                    ),
                )
            )

        if step_minutes == 30:
            points = points[::2]

        if not points:
            return await self._fetch_forecast_hourly(point, minutes=minutes)

        return ForecastSeries(
            location=point,
            issued_at=now,
            fetched_at=now,
            step_minutes=step_minutes,
            points=points,
            source=SourceInfo(
                id=self.id,
                model_name=self.model or "best_match",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def _fetch_forecast_hourly(
        self,
        point: GeoPoint,
        *,
        minutes: int,
    ) -> ForecastSeries:
        now = now_utc()
        params = self._params(point)
        params.update({
            "hourly": (
                "precipitation,wind_speed_10m,wind_gusts_10m,"
                "wind_direction_10m,temperature_2m,freezing_level_height,"
                "precipitation_probability"
            ),
            "forecast_days": 2,
        })
        started = time.perf_counter()
        data = await self.http.get_json(f"{self.base_url}/forecast", params=params)
        latency = (time.perf_counter() - started) * 1000.0

        hourly = data.get("hourly") if isinstance(data, dict) else None
        if not isinstance(hourly, dict) or not hourly.get("time"):
            raise UpstreamBadData(
                "Open-Meteo 响应缺少 hourly 段",
                source=self.id,
            )

        times = hourly.get("time") or []
        precip = hourly.get("precipitation") or []
        wind = hourly.get("wind_speed_10m") or []
        gust = hourly.get("wind_gusts_10m") or []
        temp = hourly.get("temperature_2m") or []
        freezing = hourly.get("freezing_level_height") or []
        prob = hourly.get("precipitation_probability") or []

        start = now - timedelta(minutes=1)
        end = now + timedelta(minutes=int(minutes))
        points: list[ForecastPoint] = []
        for index, raw_time in enumerate(times):
            valid_at = parse_utc(raw_time)
            if valid_at is None or valid_at < start or valid_at > end:
                continue
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    # hourly precipitation 是“每小时毫米数”，数值即 mm/h
                    precip_rate_mm_h=(
                        safe_float(precip[index]) if index < len(precip) else None
                    ),
                    precip_probability_pct=(
                        safe_float(prob[index]) if index < len(prob) else None
                    ),
                    wind_speed_ms=(
                        safe_float(wind[index]) if index < len(wind) else None
                    ),
                    wind_gust_ms=(
                        safe_float(gust[index]) if index < len(gust) else None
                    ),
                    temperature_c=(
                        safe_float(temp[index]) if index < len(temp) else None
                    ),
                    freezing_level_m_asl=(
                        safe_float(freezing[index]) if index < len(freezing) else None
                    ),
                )
            )

        if not points:
            raise UpstreamBadData(
                "Open-Meteo 预报时间窗内没有可用历元",
                source=self.id,
            )

        return ForecastSeries(
            location=point,
            issued_at=now,
            fetched_at=now,
            step_minutes=60,
            points=points,
            source=SourceInfo(
                id=self.id,
                model_name=self.model or "best_match",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def aclose(self) -> None:
        await self.http.aclose()
