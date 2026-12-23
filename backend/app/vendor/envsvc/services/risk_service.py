"""把气象/空间天气数据折算成可配置的风险等级。"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..domain.models import (
    GeoPoint,
    RainForecastPeak,
    RainForecastPoint,
    RainForecastSeries,
    ResponseMeta,
    RiskAssessment,
    RiskItem,
    RiskLevel,
    SpaceWeatherNow,
    WeatherNow,
)
from ..domain.types import now_utc
from .meta import build_meta
from .rain_attenuation import estimate_rain_attenuation, supported_frequencies
from .space_service import SpaceService
from .weather_service import WeatherService

_RANK = {
    RiskLevel.unknown: -1,
    RiskLevel.normal: 0,
    RiskLevel.watch: 1,
    RiskLevel.warning: 2,
    RiskLevel.severe: 3,
}


class RiskService:
    def __init__(
        self,
        *,
        weather_service: WeatherService,
        space_service: SpaceService,
        thresholds: dict[str, Any],
        logger: logging.Logger,
    ) -> None:
        self.weather_service = weather_service
        self.space_service = space_service
        self.thresholds = thresholds
        self.logger = logger

    async def assess(
        self,
        point: GeoPoint,
        *,
        request_id: str = "",
        sources: list[str] | None = None,
        elevation_deg: float = 30.0,
        frequencies_ghz: list[float] | None = None,
        polarization: str = "circular",
        station_altitude_m_asl: float = 0.0,
        rain_height_m_asl: float | None = None,
    ) -> tuple[RiskAssessment, ResponseMeta]:
        weather_result, space_result = await asyncio.gather(
            self.weather_service.get_current(
                point,
                sources=sources,
                allow_stale=True,
                request_id=request_id,
            ),
            self.space_service.get_current(
                allow_stale=True,
                request_id=request_id,
            ),
            return_exceptions=True,
        )

        warnings: list[str] = []
        weather: WeatherNow | None = None
        space: SpaceWeatherNow | None = None
        sources = []
        stale = False
        degraded = False

        if isinstance(weather_result, Exception):
            warnings.append(f"气象数据不可用：{weather_result}")
            degraded = True
        else:
            weather, weather_meta = weather_result
            sources.extend(weather_meta.sources)
            warnings.extend(weather_meta.warnings)
            stale = stale or weather_meta.stale
            degraded = degraded or weather_meta.degraded

        if isinstance(space_result, Exception):
            warnings.append(f"空间天气数据不可用：{space_result}")
            degraded = True
        else:
            space, space_meta = space_result
            sources.extend(space_meta.sources)
            warnings.extend(space_meta.warnings)
            stale = stale or space_meta.stale
            degraded = degraded or space_meta.degraded

        rain_fade = self._ascending_item(
            "rain_fade",
            weather.precip_rate_mm_h if weather else None,
            weather.source.id if weather else None,
            note="工程阈值，需按 Ka 链路预算标定",
        )
        rain_attenuation = None
        if weather is not None and weather.precip_rate_mm_h is not None:
            rain_attenuation = estimate_rain_attenuation(
                rain_rate_mm_h=weather.precip_rate_mm_h,
                rain_height_m_asl=(
                    rain_height_m_asl
                    if rain_height_m_asl is not None
                    else weather.freezing_level_m_asl
                ),
                station_altitude_m_asl=station_altitude_m_asl,
                elevation_deg=elevation_deg,
                frequencies_ghz=frequencies_ghz,
                polarization=polarization,
                latitude=point.lat,
            )
            if rain_attenuation is not None:
                warnings.extend(rain_attenuation.warnings)
                for band in rain_attenuation.bands:
                    rain_fade.details[
                        f"attenuation_db_{band.frequency_ghz:g}ghz"
                    ] = band.attenuation_db
        antenna_wind = self._ascending_item(
            "antenna_wind",
            weather.wind_gust_ms if weather else None,
            weather.source.id if weather else None,
            note="工程阈值，需按天线口径/收藏规程标定",
        )
        seu = self._ascending_item(
            "seu",
            space.proton_flux_gt10mev_pfu if space else None,
            space.source.id if space else None,
            note="NOAA 量级参考，不等价于器件 SEL/SEU 认证",
        )
        charging = self._ascending_item(
            "charging",
            space.electron_flux_gt2mev_pfu if space else None,
            space.source.id if space else None,
            note="NOAA 量级参考，需结合星表/材料评估",
        )
        geomagnetic = self._geomagnetic_item(space)

        items = [rain_fade, antenna_wind, seu, charging, geomagnetic]
        known = [item.level for item in items if item.level != RiskLevel.unknown]
        overall = max(known, key=lambda level: _RANK[level]) if known else RiskLevel.unknown

        assessment = RiskAssessment(
            location=point,
            assessed_at=now_utc(),
            rain_fade=rain_fade,
            antenna_wind=antenna_wind,
            seu=seu,
            charging=charging,
            geomagnetic=geomagnetic,
            rain_attenuation=rain_attenuation,
            overall=overall,
            warnings=warnings,
        )
        meta = build_meta(
            request_id=request_id,
            primary_source=None,
            sources=sources,
            stale=stale,
            degraded=degraded,
            cache=None,
            warnings=warnings,
        )
        return assessment, meta

    async def rain_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 120,
        step_minutes: int = 15,
        sources: list[str] | None = None,
        allow_stale: bool = True,
        request_id: str = "",
        elevation_deg: float = 30.0,
        frequencies_ghz: list[float] | None = None,
        polarization: str = "circular",
        station_altitude_m_asl: float = 0.0,
        rain_height_m_asl: float | None = None,
    ) -> tuple[RainForecastSeries, ResponseMeta]:
        forecast, forecast_meta = await self.weather_service.get_forecast(
            point,
            minutes=minutes,
            step_minutes=step_minutes,
            sources=sources,
            allow_stale=allow_stale,
            request_id=request_id,
        )
        frequencies = frequencies_ghz or supported_frequencies()
        warnings = list(forecast_meta.warnings)
        forecast_points: list[RainForecastPoint] = []
        peak_values: dict[float, tuple[float, Any, int]] = {}

        for forecast_point in forecast.points:
            lead_minutes = int(
                round(
                    (forecast_point.valid_at - forecast.issued_at).total_seconds()
                    / 60.0
                )
            )
            attenuation = None
            if forecast_point.precip_rate_mm_h is not None:
                attenuation = estimate_rain_attenuation(
                    rain_rate_mm_h=forecast_point.precip_rate_mm_h,
                    rain_height_m_asl=(
                        rain_height_m_asl
                        if rain_height_m_asl is not None
                        else forecast_point.freezing_level_m_asl
                    ),
                    station_altitude_m_asl=station_altitude_m_asl,
                    elevation_deg=elevation_deg,
                    frequencies_ghz=frequencies,
                    polarization=polarization,
                    latitude=point.lat,
                )
                if attenuation is not None:
                    warnings.extend(attenuation.warnings)
                    for band in attenuation.bands:
                        if band.attenuation_db is None:
                            continue
                        current = peak_values.get(band.frequency_ghz)
                        if current is None or band.attenuation_db > current[0]:
                            peak_values[band.frequency_ghz] = (
                                band.attenuation_db,
                                forecast_point.valid_at,
                                lead_minutes,
                            )
            forecast_points.append(
                RainForecastPoint(
                    valid_at=forecast_point.valid_at,
                    lead_minutes=lead_minutes,
                    precip_rate_mm_h=forecast_point.precip_rate_mm_h,
                    rain_attenuation=attenuation,
                )
            )

        peaks = []
        for frequency in frequencies:
            if frequency in peak_values:
                value, valid_at, lead_minutes = peak_values[frequency]
                peaks.append(
                    RainForecastPeak(
                        frequency_ghz=frequency,
                        max_attenuation_db=value,
                        valid_at=valid_at,
                        lead_minutes=lead_minutes,
                    )
                )
            else:
                peaks.append(RainForecastPeak(frequency_ghz=frequency))
        data = RainForecastSeries(
            location=point,
            issued_at=forecast.issued_at,
            fetched_at=forecast.fetched_at,
            step_minutes=forecast.step_minutes,
            points=forecast_points,
            peaks=peaks,
            source=forecast.source,
        )
        meta = build_meta(
            request_id=request_id,
            primary_source=forecast_meta.primary_source,
            sources=forecast_meta.sources,
            stale=forecast_meta.stale,
            degraded=forecast_meta.degraded or bool(warnings),
            cache=forecast_meta.cache,
            warnings=warnings,
        )
        return data, meta

    # ------------------------------------------------------------------
    # 等级换算
    # ------------------------------------------------------------------
    def _ascending_item(
        self,
        section: str,
        value: float | None,
        source: str | None,
        *,
        note: str,
    ) -> RiskItem:
        cfg = self.thresholds.get(section) or {}
        thresholds = cfg.get("thresholds") or {}
        return RiskItem(
            metric=str(cfg.get("metric") or section),
            level=self._level_ascending(value, thresholds),
            value=value,
            unit=cfg.get("unit"),
            source=source,
            note=note,
        )

    @staticmethod
    def _level_ascending(
        value: float | None,
        thresholds: dict[str, float],
    ) -> RiskLevel:
        if value is None:
            return RiskLevel.unknown
        if value >= float(thresholds.get("severe", float("inf"))):
            return RiskLevel.severe
        if value >= float(thresholds.get("warning", float("inf"))):
            return RiskLevel.warning
        if value >= float(thresholds.get("watch", float("inf"))):
            return RiskLevel.watch
        return RiskLevel.normal

    @staticmethod
    def _level_descending(
        value: float | None,
        thresholds: dict[str, float],
    ) -> RiskLevel:
        if value is None:
            return RiskLevel.unknown
        if value <= float(thresholds.get("severe", float("-inf"))):
            return RiskLevel.severe
        if value <= float(thresholds.get("warning", float("-inf"))):
            return RiskLevel.warning
        if value <= float(thresholds.get("watch", float("-inf"))):
            return RiskLevel.watch
        return RiskLevel.normal

    def _geomagnetic_item(self, space: SpaceWeatherNow | None) -> RiskItem:
        cfg = self.thresholds.get("geomagnetic") or {}
        kp_cfg = (cfg.get("kp") or {}).get("thresholds") or {}
        dst_cfg = (cfg.get("dst") or {}).get("thresholds") or {}
        kp = space.kp if space else None
        dst = space.dst_nt if space else None
        kp_level = self._level_ascending(kp, kp_cfg)
        dst_level = self._level_descending(dst, dst_cfg)
        known = [level for level in (kp_level, dst_level) if level != RiskLevel.unknown]
        level = max(known, key=lambda item: _RANK[item]) if known else RiskLevel.unknown
        return RiskItem(
            metric="kp,dst_nt",
            level=level,
            value=kp,
            unit="Kp",
            source=space.source.id if space else None,
            note="Kp 用于磁暴等级，Dst 用于环电流强度；取两者较严重者",
            details={"kp": kp, "dst_nt": dst},
        )
