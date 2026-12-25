"""weather 模块对外响应模型（时间 _utc…Z、数值带单位后缀、缺失 null、禁止 NaN）。"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.contracts.common import KpiItem, Severity, SourceRef, TimeWindow
from app.contracts.visual import MapSpec
from app.core.timeutil import UtcDateTime

Metric = Literal["rain_rate", "wind_gust", "rain_fade"]


def _finite_or_none(v: float | None) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)) and not math.isfinite(float(v)):
        return None
    return float(v)


class AntennaCount(BaseModel):
    ka: int = Field(default=0, ge=0)
    s: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)


class AntennaStatus(BaseModel):
    antenna_id: str = Field(min_length=1)
    code: str | None = None
    name: str | None = None
    band_mode: str | None = None
    enabled: bool = True
    unavailable_now: bool = False
    maintenance_count: int = Field(default=0, ge=0)
    ka_frequency_ghz: float | None = None
    ka_polarization: str | None = None
    clear_sky_margin_db: float | None = None
    min_remaining_margin_db: float | None = None


class StationWeather(BaseModel):
    station_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    lat_deg: float = Field(ge=-90, le=90)
    lon_deg: float = Field(ge=-180, le=180)
    alt_m: float | None = None
    region: str | None = None
    antennas: AntennaCount = Field(default_factory=AntennaCount)
    antennas_total: int = Field(default=0, ge=0)
    antennas_enabled: int = Field(default=0, ge=0)
    station_enabled: bool = True
    station_outage_now: bool = False
    station_outage_count: int = Field(default=0, ge=0)
    antenna_status: list[AntennaStatus] = Field(default_factory=list)
    observed_at_utc: UtcDateTime | None = None
    precip_rate_mm_h: float | None = None
    wind_gust_ms: float | None = None
    wind_speed_ms: float | None = None
    temperature_c: float | None = None
    precip_type: str | None = None
    source_name: str | None = None
    gust_source_name: str | None = None
    rain_severity: Severity = "info"
    gust_severity: Severity = "info"
    severity: Severity = "info"
    status_label: str = "正常"
    forecast_max_rain_mm_h: float | None = None
    forecast_max_rain_at_utc: UtcDateTime | None = None
    forecast_max_gust_ms: float | None = None
    forecast_max_gust_at_utc: UtcDateTime | None = None
    forecast_source_name: str | None = None
    rain_fade_max_24h_db: float | None = None
    rain_fade_max_at_utc: UtcDateTime | None = None
    rain_fade_remaining_margin_db: float | None = None
    rain_fade_rate_mbps: float | None = None
    rain_fade_max_rate_mbps: float | None = None
    rain_fade_antenna_id: str | None = None
    rain_fade_frequency_ghz: float | None = None
    rain_fade_elevation_deg: float | None = None
    rain_fade_severity: Severity = "info"

    @field_validator(
        "precip_rate_mm_h",
        "wind_gust_ms",
        "wind_speed_ms",
        "temperature_c",
        "forecast_max_rain_mm_h",
        "forecast_max_gust_ms",
        "rain_fade_max_24h_db",
        "rain_fade_remaining_margin_db",
        "rain_fade_rate_mbps",
        "rain_fade_max_rate_mbps",
        mode="before",
    )
    @classmethod
    def _finite(cls, v):
        return _finite_or_none(v)


class WeatherOverview(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    window: TimeWindow
    forecast_hours: int = Field(ge=1, le=72)
    demo_mode: bool
    stale: bool = False
    degraded: bool = False
    kpis: list[KpiItem] = Field(default_factory=list, max_length=6)
    stations: list[StationWeather] = Field(default_factory=list)
    map: MapSpec
    alert_count: int = Field(default=0, ge=0)
    radar_available: bool = False
    sources: list[SourceRef] = Field(default_factory=list)
    notes: str | None = None


class RadarFrame(BaseModel):
    frame_id: str = Field(min_length=1)
    time_utc: UtcDateTime
    tile_url_template: str = Field(min_length=1)


class RadarFrames(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    available: bool
    demo_mode: bool = False
    frames: list[RadarFrame] = Field(default_factory=list)
    basemap_url_template: str | None = None
    min_zoom: int = 3
    max_zoom: int = 8
    attribution: str = "雷达 © RainViewer · 底图 © Esri"
    note: str | None = None


class ExtremeRegion(BaseModel):
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    station_id: str | None = None
    match_count: int = Field(default=0, ge=0)


class ExtremeWeatherWarning(BaseModel):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    alert_type: str = Field(min_length=1)
    color: str = Field(min_length=1, description="预警颜色：红色/橙色/黄色/蓝色")
    severity: Severity
    issued_at_utc: UtcDateTime
    issued_local: str | None = None
    issuer: str | None = None
    region: str | None = None
    matched_region_key: str = Field(min_length=1)
    matched_region_name: str = Field(min_length=1)
    station_id: str | None = None
    source_name: str = Field(min_length=1)
    source_url: str | None = None


class ExtremeWarningsResponse(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    demo_mode: bool
    stale: bool = False
    degraded: bool = False
    items: list[ExtremeWeatherWarning] = Field(default_factory=list)
    total: int = Field(default=0, ge=0)
    source_total: int = Field(default=0, ge=0)
    excluded_count: int = Field(default=0, ge=0)
    critical_count: int = Field(default=0, ge=0)
    warning_count: int = Field(default=0, ge=0)
    watch_count: int = Field(default=0, ge=0)
    info_count: int = Field(default=0, ge=0)
    kpis: list[KpiItem] = Field(default_factory=list, max_length=6)
    regions: list[ExtremeRegion] = Field(default_factory=list)
    types: list[str] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    notes: str | None = None
