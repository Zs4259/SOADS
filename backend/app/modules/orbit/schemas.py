"""orbit 模块对外响应模型（时间 _utc…Z、数值带单位后缀、缺失 null、禁止 NaN）。"""
from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.contracts.common import KpiItem, ListEnvelope, Severity, SourceRef, TimeWindow
from app.contracts.visual import ChartSpec
from app.core.timeutil import UtcDateTime

Level = Literal["red", "orange", "yellow", "blue"]


def _finite_or_none(v: float | None) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)) and not math.isfinite(float(v)):
        return None
    return float(v)


class TargetRef(BaseModel):
    name: str = Field(min_length=1)
    norad_id: int
    cospar_id: str | None = None
    object_group: str | None = None
    object_type: str | None = None
    role: Literal["primary", "secondary"] = "secondary"
    satellite_id: str | None = None


class RtnComponents(BaseModel):
    """主星 RTN 系下的相对位置分量（主星 − 次星，km）。"""
    radial_km: float
    in_track_km: float
    cross_track_km: float


class SatelliteOption(BaseModel):
    satellite_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    norad_id: int
    regime: str
    role: Literal["primary", "decay_reference"]
    epoch_utc: UtcDateTime | None = None
    epoch_age_days: float | None = None
    gp_source: str | None = None
    period_minutes: float | None = None


class SpaceWeatherIndex(BaseModel):
    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    value: float | str | None
    unit: str | None = None
    severity: Severity = "info"
    observed_at_utc: UtcDateTime
    hint: str | None = None

    @field_validator("value")
    @classmethod
    def _finite_value(cls, v):
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError("空间天气 KPI 不允许 NaN/Infinity")
        return v


class SpaceWeatherEvent(BaseModel):
    event_id: str = Field(min_length=1)
    kind: Literal["alert", "flare", "cme", "storm"]
    title: str = Field(min_length=1)
    severity: Severity = "info"
    start_utc: UtcDateTime
    end_utc: UtcDateTime | None = None
    detail: str | None = None
    source_name: str = Field(min_length=1)


class SpaceWeatherPanel(BaseModel):
    indices: list[SpaceWeatherIndex] = Field(default_factory=list, max_length=10)
    events: list[SpaceWeatherEvent] = Field(default_factory=list, max_length=30)
    kp_chart: ChartSpec | None = None
    sources: list[SourceRef] = Field(default_factory=list)
    stale: bool = False
    degraded: bool = False
    demo_mode: bool = False


class ScreeningStats(BaseModel):
    catalog_total: int = 0
    catalog_groups: int = 0
    shell_kept: int = 0
    shell_debris_like: int = 0
    candidate_pairs: int = 0
    refine_calls: int = 0
    events_total: int = 0
    red: int = 0
    orange: int = 0
    yellow: int = 0
    blue: int = 0
    runtime_seconds: float | None = None
    horizon_days: float | None = None


class OrbitOverview(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    window: TimeWindow
    horizon_days: int
    demo_mode: bool
    stale: bool = False
    kpis: list[KpiItem] = Field(default_factory=list, max_length=6)
    space_weather: SpaceWeatherPanel
    satellites: list[SatelliteOption] = Field(default_factory=list)
    selected_satellite_id: str = Field(min_length=1)
    decay_chart: ChartSpec
    alert_event_count: int = Field(ge=0)
    monitor_event_count: int = Field(ge=0)
    min_miss_distance_km: float | None = None
    screening_stats: ScreeningStats | None = None
    sources: list[SourceRef] = Field(default_factory=list)
    notes: str | None = None


class ConjunctionEvent(BaseModel):
    event_id: str = Field(min_length=1)
    satellite_id: str = Field(min_length=1)
    primary: TargetRef
    secondary: TargetRef
    tca_utc: UtcDateTime
    miss_distance_km: float = Field(ge=0)
    relative_speed_km_s: float = Field(ge=0)
    components_rtn_km: RtnComponents | None = None
    primary_epoch_age_days: float | None = None
    secondary_epoch_age_days: float | None = None
    primary_epoch_stale: bool = False
    secondary_epoch_stale: bool = False
    fast_approach: bool = False
    level: Level
    severity: Severity
    filter_stage: str = Field(min_length=1)
    data_source: str = Field(min_length=1)
    data_as_of_utc: UtcDateTime
    pc_demo: float | None = None
    pc_basis: str | None = None
    threshold_km: float = Field(gt=0)

    @field_validator("miss_distance_km", "relative_speed_km_s", "pc_demo", mode="before")
    @classmethod
    def _finite_num(cls, v):
        return _finite_or_none(v)


class ConjunctionDetail(ConjunctionEvent):
    primary_altitude_km: float | None = None
    secondary_altitude_km: float | None = None
    relative_position_teme_km: list[float] = Field(default_factory=list, max_length=3)
    pc_disclaimer: str = Field(min_length=1)
    briefing_markdown: str | None = None
    disclaimer: str = Field(min_length=1)


class ConjunctionList(ListEnvelope[ConjunctionEvent]):
    window: TimeWindow
    demo_mode: bool
    threshold_km: float = Field(gt=0)
    stale: bool = False
    stats: ScreeningStats | None = None
    sources: list[SourceRef] = Field(default_factory=list)
    notes: str | None = None


# --------------------------------------------------------------------------
# 衰减分析（FR-C2 / FR-C3）
# --------------------------------------------------------------------------

class ManeuverFlag(BaseModel):
    day_utc: UtcDateTime
    maneuver_da_km: float | None = None
    decay_rate_km_per_day: float | None = None


class DecayTargetStat(BaseModel):
    norad_id: int
    name: str
    altitude_km: float | None = None
    n_days: int = 0
    n_valid_days: int = 0
    n_maneuver_days: int = 0
    mean_decay_rate_km_per_day: float | None = None
    median_decay_rate_km_per_day: float | None = None
    max_decay_rate_km_per_day: float | None = None
    min_decay_rate_km_per_day: float | None = None
    bstar_latest: float | None = None
    bstar_mean: float | None = None
    first_day_utc: UtcDateTime | None = None
    last_day_utc: UtcDateTime | None = None
    source: str | None = None
    maneuvers: list[ManeuverFlag] = Field(default_factory=list, max_length=30)


class IntervalTargetStat(BaseModel):
    norad_id: int
    name: str
    snapshots_count: int = 0
    intervals_count: int = 0
    valid_intervals: int = 0
    mean_decay_rate_km_per_day: float | None = None


class CorrelationStats(BaseModel):
    n: int = 0
    pearson_r: float | None = None
    pearson_p: float | None = None
    spearman_rho: float | None = None
    spearman_p: float | None = None


class DailyCorrelationBlock(BaseModel):
    n_days_used: int = 0
    vs_f107_adj: CorrelationStats | None = None
    vs_f107_81d: CorrelationStats | None = None
    vs_Ap: CorrelationStats | None = None
    vs_kp_max: CorrelationStats | None = None
    vs_SN: CorrelationStats | None = None


class LagPoint(CorrelationStats):
    lag_days: int = 0


class SuperposedPoint(BaseModel):
    offset_days: int
    n: int = 0
    mean_decay_rate_km_per_day: float | None = None
    median_decay_rate_km_per_day: float | None = None


class AltitudeGroupStat(BaseModel):
    name: str
    targets: list[str] = Field(default_factory=list)
    n_days: int = 0
    mean_decay_rate_km_per_day: float | None = None
    median_decay_rate_km_per_day: float | None = None


class StormDailyTarget(BaseModel):
    storm_mean_decay_km_per_day: float | None = None
    quiet_median_decay_km_per_day: float | None = None
    ratio_to_quiet: float | None = None
    n_storm_days: int = 0
    n_quiet_days: int = 0


class DailyStormCase(BaseModel):
    start_utc: UtcDateTime
    end_utc: UtcDateTime
    peak_kp: float
    scale: str
    per_target: dict[str, StormDailyTarget] = Field(default_factory=dict)


class IntervalStormTarget(BaseModel):
    decay_rate_km_per_day: float | None = None
    maneuver_suspected: bool = False
    valid_decay_interval: bool = False
    quiet_median_decay_km_per_day: float | None = None
    ratio_to_quiet: float | None = None


class IntervalStormCase(BaseModel):
    start_utc: UtcDateTime
    end_utc: UtcDateTime
    peak_kp: float
    scale: str
    per_target: dict[str, IntervalStormTarget] = Field(default_factory=dict)


class StormEventRef(BaseModel):
    start_utc: UtcDateTime
    end_utc: UtcDateTime
    peak_kp: float
    scale: str


class DecayAnalysisResponse(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    demo_mode: bool
    stale: bool = False
    available: bool = False
    history_window_start_utc: UtcDateTime | None = None
    history_window_end_utc: UtcDateTime | None = None
    daily_rate_chart: ChartSpec | None = None
    targets: list[DecayTargetStat] = Field(default_factory=list)
    interval_targets: list[IntervalTargetStat] = Field(default_factory=list)
    pooled: DailyCorrelationBlock | None = None
    per_target: dict[str, DailyCorrelationBlock] = Field(default_factory=dict)
    lag_scan: dict[str, list[LagPoint]] = Field(default_factory=dict)
    lag_best: dict[str, LagPoint] = Field(default_factory=dict)
    superposed_epoch: list[SuperposedPoint] = Field(default_factory=list)
    storm_events_used: list[StormEventRef] = Field(default_factory=list)
    daily_storm_cases: list[DailyStormCase] = Field(default_factory=list)
    interval_storm_cases: list[IntervalStormCase] = Field(default_factory=list)
    altitude_groups: list[AltitudeGroupStat] = Field(default_factory=list)
    method: dict[str, str] = Field(default_factory=dict)
    caveats: list[str] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    notes: str | None = None


# --------------------------------------------------------------------------
# 3D 空间态势（ECEF，km）
# --------------------------------------------------------------------------

class Vec3(BaseModel):
    x_km: float
    y_km: float
    z_km: float


class GlobeTarget(BaseModel):
    id: str = Field(min_length=1)
    role: Literal["primary", "secondary"]
    name: str = Field(min_length=1)
    norad_id: int
    object_type: str | None = None
    severity: Severity = "info"
    level: str | None = None
    event_id: str | None = None
    tca_utc: UtcDateTime | None = None
    miss_distance_km: float | None = None
    relative_speed_km_s: float | None = None
    position_teme: Vec3
    lat_deg: float
    lon_deg: float
    alt_km: float
    track_teme: list[Vec3] = Field(default_factory=list, max_length=400)


class GlobeEvent(BaseModel):
    event_id: str = Field(min_length=1)
    severity: Severity
    level: Level
    tca_utc: UtcDateTime
    miss_distance_km: float
    relative_speed_km_s: float
    primary_position_teme: Vec3
    secondary_position_teme: Vec3
    secondary_target_id: str
    secondary_name: str
    secondary_norad_id: int
    secondary_object_type: str | None = None
    fast_approach: bool = False


class GlobeResponse(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    window: TimeWindow
    demo_mode: bool
    stale: bool = False
    earth_radius_km: float = 6378.137
    frame: Literal["TEME"] = "TEME"
    earth_gmst_rad: float = 0.0
    primary: GlobeTarget
    secondaries: list[GlobeTarget] = Field(default_factory=list, max_length=60)
    events: list[GlobeEvent] = Field(default_factory=list, max_length=60)
    notes: str | None = None


# --------------------------------------------------------------------------
# 空间天气预警播报（NOAA SWPC / NASA DONKI / D-RAP / OVATION 极区活动）
# --------------------------------------------------------------------------

AdvisoryCategory = Literal[
    "geomagnetic", "radiation", "radio_blackout", "radiation_belt", "polar",
    "solar_flare", "solar_radio", "cme", "high_speed_stream", "other",
]


class AdvisoryItem(BaseModel):
    id: str = Field(min_length=1)
    source_key: str = Field(min_length=1)
    source_name: str = Field(min_length=1)
    category: AdvisoryCategory
    category_label: str = Field(min_length=1)
    action_label: str | None = None
    title: str = Field(min_length=1)
    title_cn: str | None = None
    summary: str | None = None
    summary_cn: str | None = None
    severity: Severity = "info"
    issued_at_utc: UtcDateTime
    valid_to_utc: UtcDateTime | None = None
    noaa_scale: str | None = None
    orbit_impact: str | None = None
    source_url: str | None = None
    is_active: bool = False
    priority_score: float = 0.0
    priority_label: str | None = None


class ScaleDay(BaseModel):
    day_utc: UtcDateTime
    kind: Literal["observed", "current", "forecast"]
    r_scale: int | None = None
    r_text: str | None = None
    r_severity: Severity = "info"
    s_scale: int | None = None
    s_text: str | None = None
    s_severity: Severity = "info"
    g_scale: int | None = None
    g_text: str | None = None
    g_severity: Severity = "info"
    r_minor_prob_pct: int | None = None
    r_major_prob_pct: int | None = None
    s_prob_pct: int | None = None


class PolarActivity(BaseModel):
    aurora_observed_at_utc: UtcDateTime | None = None
    aurora_forecast_at_utc: UtcDateTime | None = None
    north_max_prob_pct: int | None = None
    south_max_prob_pct: int | None = None
    north_equatorward_lat_deg: float | None = None
    south_equatorward_lat_deg: float | None = None
    polar_ge10_cell_pct: float | None = None
    drap_valid_at_utc: UtcDateTime | None = None
    drap_xray_message: str | None = None
    drap_proton_message: str | None = None
    drap_recovery_time: str | None = None
    drap_max_haf_mhz: float | None = None
    drap_north_polar_max_haf_mhz: float | None = None
    drap_south_polar_max_haf_mhz: float | None = None


class KpForecastPoint(BaseModel):
    time_utc: UtcDateTime
    kp: float
    status: Literal["observed", "estimated", "predicted"]


class AdvisorySourceStatus(BaseModel):
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    status: Literal["ok", "cache", "stale_cache", "failed"]
    fetched_at_utc: UtcDateTime | None = None
    note: str | None = None


class AdvisoriesResponse(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    demo_mode: bool
    stale: bool = False
    degraded: bool = False
    scales: list[ScaleDay] = Field(default_factory=list)
    items: list[AdvisoryItem] = Field(default_factory=list, max_length=120)
    polar: PolarActivity | None = None
    kp_forecast: list[KpForecastPoint] = Field(default_factory=list, max_length=120)
    kp_forecast_chart: ChartSpec | None = None
    forecast_text: str | None = None
    forecast_issued_at_utc: UtcDateTime | None = None
    sources: list[SourceRef] = Field(default_factory=list)
    source_statuses: list[AdvisorySourceStatus] = Field(default_factory=list)
    notes: str | None = None
