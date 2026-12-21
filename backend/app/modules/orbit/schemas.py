"""orbit 模块对外响应模型（时间 _utc…Z、数值带单位后缀、缺失 null、禁止 NaN）。"""
from __future__ import annotations

import math
from typing import Literal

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
    role: Literal["primary", "secondary"] = "secondary"
    satellite_id: str | None = None


class SatelliteOption(BaseModel):
    satellite_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    norad_id: int
    regime: str
    role: Literal["primary", "decay_reference"]
    epoch_utc: UtcDateTime | None = None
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
    indices: list[SpaceWeatherIndex] = Field(default_factory=list, max_length=8)
    events: list[SpaceWeatherEvent] = Field(default_factory=list, max_length=30)
    sources: list[SourceRef] = Field(default_factory=list)
    stale: bool = False
    degraded: bool = False
    demo_mode: bool = False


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
    primary_epoch_age_days: float | None = None
    secondary_epoch_age_days: float | None = None
    relative_position_teme_km: list[float] = Field(default_factory=list, max_length=3)
    pc_disclaimer: str = Field(min_length=1)
    briefing_markdown: str | None = None
    disclaimer: str = Field(min_length=1)


class ConjunctionList(ListEnvelope[ConjunctionEvent]):
    window: TimeWindow
    demo_mode: bool
    threshold_km: float = Field(gt=0)
    notes: str | None = None
