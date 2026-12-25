"""统一领域模型：对外 API 与内部服务共用，不暴露上游字段。"""
from __future__ import annotations

from enum import Enum
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from .types import UtcDateTime


class GeoPoint(BaseModel):
    model_config = ConfigDict(extra="ignore")

    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    name: str | None = None


class SourceInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    model_name: str | None = None
    status: str = "ok"  # ok | error | stale
    latency_ms: float | None = None
    fetched_at: UtcDateTime | None = None
    cache: str | None = None  # hit | miss | stale | refresh
    error: str | None = None


class WeatherNow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    location: GeoPoint
    observed_at: UtcDateTime
    fetched_at: UtcDateTime
    precip_rate_mm_h: float | None = None
    precip_type: str | None = None
    wind_speed_ms: float | None = None
    wind_gust_ms: float | None = None
    wind_dir_deg: float | None = None
    temperature_c: float | None = None
    humidity_pct: float | None = None
    pressure_hpa: float | None = None
    freezing_level_m_asl: float | None = None
    cloud_cover_pct: float | None = None
    visibility_m: float | None = None
    weather_code: int | None = None
    source: SourceInfo
    field_sources: dict[str, str] = Field(default_factory=dict)


class ForecastPoint(BaseModel):
    model_config = ConfigDict(extra="ignore")

    valid_at: UtcDateTime
    precip_rate_mm_h: float | None = None
    precip_probability_pct: float | None = None
    wind_speed_ms: float | None = None
    wind_gust_ms: float | None = None
    temperature_c: float | None = None
    freezing_level_m_asl: float | None = None


class ForecastSeries(BaseModel):
    model_config = ConfigDict(extra="ignore")

    location: GeoPoint
    issued_at: UtcDateTime
    fetched_at: UtcDateTime
    step_minutes: int
    points: list[ForecastPoint] = Field(default_factory=list)
    source: SourceInfo


class SpaceWeatherAlert(BaseModel):
    model_config = ConfigDict(extra="ignore")

    product_id: str | None = None
    issued_at: UtcDateTime | None = None
    valid_until: UtcDateTime | None = None
    severity: str | None = None  # watch | warning | severe | info
    summary: str
    message: str | None = None


class SpaceWeatherNow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    observed_at: UtcDateTime
    fetched_at: UtcDateTime
    proton_flux_gt10mev_pfu: float | None = None
    proton_flux_gt100mev_pfu: float | None = None
    electron_flux_gt2mev_pfu: float | None = None
    kp: float | None = None
    kp_observed_at: UtcDateTime | None = None
    dst_nt: float | None = None
    dst_observed_at: UtcDateTime | None = None
    xray_flux_wm2: float | None = None
    xray_class: str | None = None
    solar_wind_speed_kms: float | None = None
    solar_wind_density_pcm3: float | None = None
    bz_nt: float | None = None
    imf_bt_nt: float | None = None
    alerts: list[SpaceWeatherAlert] = Field(default_factory=list)
    source: SourceInfo
    warnings: list[str] = Field(default_factory=list)


class RiskLevel(str, Enum):
    unknown = "unknown"
    normal = "normal"
    watch = "watch"
    warning = "warning"
    severe = "severe"


class RiskItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    metric: str
    level: RiskLevel
    value: float | None = None
    unit: str | None = None
    source: str | None = None
    note: str | None = None
    details: dict[str, float | None] = Field(default_factory=dict)


class RainBandAttenuation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    frequency_ghz: float
    specific_attenuation_db_km: float | None = None
    path_length_km: float | None = None
    effective_path_km: float | None = None
    attenuation_db: float | None = None


class RainAttenuation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str
    rain_rate_mm_h: float | None = None
    rain_height_m_asl: float | None = None
    station_altitude_m_asl: float = 0.0
    elevation_deg: float = 30.0
    polarization: str = "circular"
    bands: list[RainBandAttenuation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RiskAssessment(BaseModel):
    model_config = ConfigDict(extra="ignore")

    location: GeoPoint
    assessed_at: UtcDateTime
    rain_fade: RiskItem
    antenna_wind: RiskItem
    seu: RiskItem
    charging: RiskItem
    geomagnetic: RiskItem
    rain_attenuation: RainAttenuation | None = None
    overall: RiskLevel
    warnings: list[str] = Field(default_factory=list)


class RainForecastPoint(BaseModel):
    model_config = ConfigDict(extra="ignore")

    valid_at: UtcDateTime
    lead_minutes: int
    precip_rate_mm_h: float | None = None
    rain_attenuation: RainAttenuation | None = None


class RainForecastPeak(BaseModel):
    model_config = ConfigDict(extra="ignore")

    frequency_ghz: float
    max_attenuation_db: float | None = None
    valid_at: UtcDateTime | None = None
    lead_minutes: int | None = None


class RainForecastSeries(BaseModel):
    model_config = ConfigDict(extra="ignore")

    location: GeoPoint
    issued_at: UtcDateTime
    fetched_at: UtcDateTime
    step_minutes: int
    points: list[RainForecastPoint] = Field(default_factory=list)
    peaks: list[RainForecastPeak] = Field(default_factory=list)
    source: SourceInfo


class ResponseMeta(BaseModel):
    model_config = ConfigDict(extra="ignore")

    request_id: str
    primary_source: str | None = None
    sources: list[SourceInfo] = Field(default_factory=list)
    stale: bool = False
    degraded: bool = False
    cache: str | None = None
    units: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


T = TypeVar("T")


class ApiResponse(BaseModel, Generic[T]):
    request_id: str
    data: T
    meta: ResponseMeta


class ErrorBody(BaseModel):
    code: str
    message: str
    retryable: bool = False
    source: str | None = None
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    request_id: str
    error: ErrorBody


class SourceDescriptor(BaseModel):
    id: str
    kind: Literal["weather", "space"]
    capabilities: list[str] = Field(default_factory=list)
    configured: bool = True
    base_url: str | None = None


class SourceCatalog(BaseModel):
    weather: list[SourceDescriptor] = Field(default_factory=list)
    space: list[SourceDescriptor] = Field(default_factory=list)


class SourceHealth(BaseModel):
    source: str
    kind: Literal["weather", "space"]
    configured: bool = True
    capabilities: list[str] = Field(default_factory=list)
    last_ok_at: UtcDateTime | None = None
    last_error_at: UtcDateTime | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    total_success: int = 0
    total_failure: int = 0
    last_latency_ms: float | None = None
    circuit: str = "closed"
    calls_today: int | None = None
    daily_limit: int | None = None
    remaining_today: int | None = None


class HistorySample(BaseModel):
    source: str
    product: str
    observed_at: UtcDateTime | None = None
    fetched_at: UtcDateTime
    data: dict[str, Any]


class BatchPoint(BaseModel):
    id: str | None = None
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    name: str | None = None


class BatchRequest(BaseModel):
    points: list[BatchPoint] = Field(min_length=1, max_length=50)
    kind: Literal["current", "forecast"] = "current"
    minutes: int = Field(default=360, ge=15, le=1440)
    step_minutes: int = Field(default=15, ge=15, le=60)
    sources: list[str] | None = None
    require: list[str] | None = None
    fill_missing: bool = True


class BatchPointResult(BaseModel):
    id: str | None = None
    location: GeoPoint
    kind: Literal["current", "forecast"]
    data: WeatherNow | ForecastSeries | None = None
    error: ErrorBody | None = None
