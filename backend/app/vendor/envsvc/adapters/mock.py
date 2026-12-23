"""离线/测试用确定性 mock 源。不伪装成真实数据。"""
from __future__ import annotations

import math
from datetime import timedelta

from ..domain.models import (
    ForecastPoint,
    ForecastSeries,
    GeoPoint,
    SourceInfo,
    SpaceWeatherNow,
    WeatherNow,
)
from ..domain.types import now_utc


def _wave(value: float) -> float:
    return (math.sin(value) + 1.0) / 2.0


class MockWeatherAdapter:
    id = "mock_weather"
    capabilities = {
        "current",
        "forecast",
        "precip",
        "gust",
        "wind",
        "freezing_level",
        "temperature",
    }

    def _source(self, now) -> SourceInfo:
        return SourceInfo(
            id=self.id,
            model_name="mock",
            status="ok",
            latency_ms=0.0,
            fetched_at=now,
        )

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        phase = point.lat / 20.0 + point.lon / 30.0 + now.hour / 3.0
        precip = 12.0 * max(0.0, math.sin(phase)) ** 2
        wind = 3.0 + 9.0 * _wave(phase * 1.7)
        gust = wind + 2.0 + 5.0 * _wave(phase * 2.3)
        temp = 24.0 - point.lat * 0.35 + 3.0 * math.sin(now.hour / 4.0)
        return WeatherNow(
            location=point,
            observed_at=now - timedelta(minutes=5),
            fetched_at=now,
            precip_rate_mm_h=round(precip, 2),
            precip_type="rain" if precip > 0.1 else None,
            wind_speed_ms=round(wind, 2),
            wind_gust_ms=round(gust, 2),
            wind_dir_deg=round((phase * 57.3) % 360.0, 1),
            temperature_c=round(temp, 1),
            humidity_pct=round(40.0 + 40.0 * _wave(phase), 1),
            pressure_hpa=round(1008.0 + 6.0 * math.sin(phase), 1),
            freezing_level_m_asl=round(4200.0 - temp * 80.0, 0),
            cloud_cover_pct=round(100.0 * _wave(phase * 1.2), 1),
            source=self._source(now),
        )

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 15,
    ) -> ForecastSeries:
        now = now_utc()
        points: list[ForecastPoint] = []
        phase = point.lat / 20.0 + point.lon / 30.0
        for offset in range(0, int(minutes) + 1, int(step_minutes)):
            valid_at = now + timedelta(minutes=offset)
            local_phase = phase + offset / 90.0
            precip = 12.0 * max(0.0, math.sin(local_phase)) ** 2
            wind = 3.0 + 9.0 * _wave(local_phase * 1.7)
            gust = wind + 2.0 + 5.0 * _wave(local_phase * 2.3)
            temp = 24.0 - point.lat * 0.35 + 3.0 * math.sin(local_phase)
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    precip_rate_mm_h=round(precip, 2),
                    precip_probability_pct=round(100.0 * _wave(local_phase), 1),
                    wind_speed_ms=round(wind, 2),
                    wind_gust_ms=round(gust, 2),
                    temperature_c=round(temp, 1),
                    freezing_level_m_asl=round(4200.0 - temp * 80.0, 0),
                )
            )
        return ForecastSeries(
            location=point,
            issued_at=now,
            fetched_at=now,
            step_minutes=int(step_minutes),
            points=points,
            source=self._source(now),
        )


class MockSpaceAdapter:
    id = "mock_space"
    capabilities = {
        "space_current",
        "proton",
        "electron",
        "kp",
        "dst",
        "xray",
        "alerts",
    }

    async def fetch_current(self) -> SpaceWeatherNow:
        now = now_utc()
        kp = 2.0 + 2.0 * _wave(now.timestamp() / 3600.0)
        return SpaceWeatherNow(
            observed_at=now - timedelta(minutes=3),
            fetched_at=now,
            proton_flux_gt10mev_pfu=0.4,
            proton_flux_gt100mev_pfu=0.2,
            electron_flux_gt2mev_pfu=850.0,
            kp=round(kp, 2),
            kp_observed_at=now - timedelta(hours=1),
            dst_nt=-12.0,
            dst_observed_at=now - timedelta(minutes=40),
            xray_flux_wm2=2.5e-7,
            xray_class="B2.5",
            alerts=[],
            source=SourceInfo(
                id=self.id,
                model_name="mock",
                status="ok",
                latency_ms=0.0,
                fetched_at=now,
            ),
        )
