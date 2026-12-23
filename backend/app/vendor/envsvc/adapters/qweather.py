"""和风天气适配器：now / 24h / minutely 5m。"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

from ..domain.errors import EnvError, UpstreamBadData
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


def _precip_type(text: str | None) -> str | None:
    value = text or ""
    if "雷" in value:
        return "thunderstorm"
    if "雪" in value:
        return "snow"
    if "雨" in value:
        return "rain"
    return None


class QWeatherAdapter:
    id = "qweather"
    capabilities = {
        "current",
        "forecast",
        "precip",
        "wind",
        "temperature",
        "humidity",
        "pressure",
    }

    def __init__(
        self,
        http: JsonHttpClient,
        *,
        host: str,
        key: str,
    ) -> None:
        self.http = http
        self.host = host.strip().rstrip("/")
        if not self.host.startswith("http"):
            self.host = "https://" + self.host
        self.key = key

    def _get(self, path: str, params: dict[str, str]):
        return self.http.get_json(
            f"{self.host}{path}",
            params=params,
            headers={"X-QW-Api-Key": self.key},
        )

    def _location(self, point: GeoPoint) -> str:
        return f"{point.lon:.4f},{point.lat:.4f}"

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        started = time.perf_counter()
        data = await self._get(
            "/v7/weather/now",
            {"location": self._location(point)},
        )
        latency = (time.perf_counter() - started) * 1000.0

        if not isinstance(data, dict) or str(data.get("code")) != "200":
            raise UpstreamBadData(
                f"和风 now 返回异常：{data.get('code') if isinstance(data, dict) else 'no data'}",
                source=self.id,
            )
        current = data.get("now") or {}
        if not isinstance(current, dict):
            raise UpstreamBadData("和风 now 缺少 now 段", source=self.id)

        observed = parse_utc(current.get("obsTime")) or now
        wind_kmh = safe_float(current.get("windSpeed"))
        visibility_km = safe_float(current.get("vis"))
        icon = current.get("icon")
        try:
            weather_code = int(icon) if icon is not None else None
        except (TypeError, ValueError):
            weather_code = None

        # 和风 now.precip 是小时累计降水量（mm），不是速率且会滞后为 0，
        # 降水率取 minutely/5m 最近时次；该接口不可用时再退回 now.precip。
        precip_rate = await self._minutely_precip_rate(point, now)
        if precip_rate is None:
            precip_rate = safe_float(current.get("precip"))

        return WeatherNow(
            location=point,
            observed_at=observed,
            fetched_at=now,
            precip_rate_mm_h=precip_rate,
            precip_type=_precip_type(current.get("text")),
            wind_speed_ms=(wind_kmh / 3.6) if wind_kmh is not None else None,
            wind_dir_deg=safe_float(current.get("wind360")),
            temperature_c=safe_float(current.get("temp")),
            humidity_pct=safe_float(current.get("humidity")),
            pressure_hpa=safe_float(current.get("pressure")),
            freezing_level_m_asl=None,
            cloud_cover_pct=safe_float(current.get("cloud")),
            visibility_m=(visibility_km * 1000.0) if visibility_km is not None else None,
            weather_code=weather_code,
            source=SourceInfo(
                id=self.id,
                model_name="qweather_v7",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def _minutely_precip_rate(self, point: GeoPoint, now: datetime) -> float | None:
        try:
            data = await self._get(
                "/v7/minutely/5m",
                {"location": self._location(point)},
            )
        except EnvError:
            return None
        if not isinstance(data, dict) or str(data.get("code")) != "200":
            return None
        rows = data.get("minutely") or []
        if not isinstance(rows, list):
            return None
        best: tuple[float, float | None] | None = None
        for row in rows:
            stamp = parse_utc(row.get("fxTime"))
            if stamp is None:
                continue
            delta = abs((stamp - now).total_seconds())
            if best is None or delta < best[0]:
                best = (delta, safe_float(row.get("precip")))
        if best is None or best[0] > 600 or best[1] is None:
            return None
        # 5 分钟累计 mm → mm/h
        return best[1] * 12.0

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 15,
    ) -> ForecastSeries:
        if step_minutes <= 30 and minutes <= 120:
            return await self._fetch_minutely(
                point,
                minutes=minutes,
                step_minutes=step_minutes,
            )
        return await self._fetch_hourly(point, minutes=minutes)

    async def _fetch_minutely(
        self,
        point: GeoPoint,
        *,
        minutes: int,
        step_minutes: int,
    ) -> ForecastSeries:
        now = now_utc()
        started = time.perf_counter()
        data = await self._get(
            "/v7/minutely/5m",
            {"location": self._location(point)},
        )
        latency = (time.perf_counter() - started) * 1000.0
        if not isinstance(data, dict) or str(data.get("code")) != "200":
            raise UpstreamBadData(
                f"和风 minutely 返回异常：{data.get('code') if isinstance(data, dict) else 'no data'}",
                source=self.id,
            )

        rows = data.get("minutely") or []
        if not isinstance(rows, list) or not rows:
            raise UpstreamBadData("和风 minutely 没有可用历元", source=self.id)

        issued_at = parse_utc(data.get("updateTime")) or now
        start = now - timedelta(minutes=1)
        end = now + timedelta(minutes=min(minutes, 120))
        interval = max(1, int(step_minutes) // 5)
        points: list[ForecastPoint] = []
        for index in range(0, len(rows), interval):
            row = rows[index]
            valid_at = parse_utc(row.get("fxTime"))
            if valid_at is None or valid_at < start or valid_at > end:
                continue
            precip_5m = safe_float(row.get("precip"))
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    # 5 分钟累计 mm → mm/h
                    precip_rate_mm_h=(
                        precip_5m * 12.0 if precip_5m is not None else None
                    ),
                )
            )
        if not points:
            raise UpstreamBadData("和风 minutely 时间窗内没有可用历元", source=self.id)

        return ForecastSeries(
            location=point,
            issued_at=issued_at,
            fetched_at=now,
            step_minutes=int(step_minutes),
            points=points,
            source=SourceInfo(
                id=self.id,
                model_name="qweather_v7_minutely",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def _fetch_hourly(
        self,
        point: GeoPoint,
        *,
        minutes: int,
    ) -> ForecastSeries:
        now = now_utc()
        started = time.perf_counter()
        data = await self._get(
            "/v7/weather/24h",
            {"location": self._location(point)},
        )
        latency = (time.perf_counter() - started) * 1000.0
        if not isinstance(data, dict) or str(data.get("code")) != "200":
            raise UpstreamBadData(
                f"和风 24h 返回异常：{data.get('code') if isinstance(data, dict) else 'no data'}",
                source=self.id,
            )

        rows = data.get("hourly") or []
        if not isinstance(rows, list) or not rows:
            raise UpstreamBadData("和风 24h 没有可用历元", source=self.id)

        issued_at = parse_utc(data.get("updateTime")) or now
        start = now - timedelta(minutes=1)
        end = now + timedelta(minutes=min(minutes, 1440))
        points: list[ForecastPoint] = []
        for row in rows:
            valid_at = parse_utc(row.get("fxTime"))
            if valid_at is None or valid_at < start or valid_at > end:
                continue
            wind_kmh = safe_float(row.get("windSpeed"))
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    precip_rate_mm_h=safe_float(row.get("precip")),
                    precip_probability_pct=safe_float(row.get("pop")),
                    wind_speed_ms=(wind_kmh / 3.6) if wind_kmh is not None else None,
                    temperature_c=safe_float(row.get("temp")),
                )
            )
        if not points:
            raise UpstreamBadData("和风 24h 时间窗内没有可用历元", source=self.id)

        return ForecastSeries(
            location=point,
            issued_at=issued_at,
            fetched_at=now,
            step_minutes=60,
            points=points,
            source=SourceInfo(
                id=self.id,
                model_name="qweather_v7_24h",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def aclose(self) -> None:
        await self.http.aclose()
