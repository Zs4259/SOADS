from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BandMode = Literal["KA", "S", "KAS"]
Polarization = Literal["H", "V", "RHCP", "LHCP"]
OutageKind = Literal[
    "planned_maintenance",
    "fault",
    "calibration",
    "station_outage",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_utc(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("时间不能为空")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"无法解析 UTC 时间：{value}") from exc
    if parsed.tzinfo is None:
        raise ValueError("时间必须带时区")
    return parsed.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_code(value: str) -> str:
    text = value.strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{2,24}", text):
        raise ValueError("编号只能包含大写字母、数字、短横线和下划线，长度 2-24")
    return text


def _clean_list(values: list[str]) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = raw.strip()
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output


class HorizonMaskPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    azimuth_deg: float = Field(ge=0, le=360)
    min_elevation_deg: float = Field(ge=0, le=90)


class OutageInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    kind: OutageKind = "planned_maintenance"
    start_utc: str
    end_utc: str
    reason: str = Field(default="", max_length=300)

    @field_validator("start_utc", "end_utc")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return normalize_utc(value)

    @model_validator(mode="after")
    def validate_order(self) -> "OutageInterval":
        start = datetime.fromisoformat(self.start_utc.replace("Z", "+00:00"))
        end = datetime.fromisoformat(self.end_utc.replace("Z", "+00:00"))
        if end <= start:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class MaintenanceReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: Literal["station", "antenna"]
    target_id: str = Field(min_length=1, max_length=80)
    kind: OutageKind = "planned_maintenance"
    start_utc: str
    end_utc: str
    reason: str = Field(default="", max_length=300)

    @field_validator("start_utc", "end_utc")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return normalize_utc(value)

    @model_validator(mode="after")
    def validate_report(self) -> "MaintenanceReport":
        start = datetime.fromisoformat(self.start_utc.replace("Z", "+00:00"))
        end = datetime.fromisoformat(self.end_utc.replace("Z", "+00:00"))
        if end <= start:
            raise ValueError("结束时间必须晚于开始时间")
        if self.target_type == "antenna" and self.kind == "station_outage":
            raise ValueError("天线级维护不能使用站级故障类型")
        return self


class RatePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    margin_db: float = Field(ge=-50, le=100)
    rate_mbps: float = Field(ge=0)


def default_rate_profile() -> list[RatePoint]:
    return [
        RatePoint(margin_db=5, rate_mbps=100),
        RatePoint(margin_db=2, rate_mbps=70),
        RatePoint(margin_db=0, rate_mbps=40),
    ]


class KaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    min_elevation_deg: float = Field(default=10, ge=0, le=90)
    max_data_rate_mbps: float = Field(default=100, ge=0)
    frequency_ghz: float = Field(default=20, ge=1, le=100)
    polarization: Polarization = "H"
    clear_sky_margin_db: float = Field(default=8, ge=-50, le=50)
    min_remaining_margin_db: float = Field(default=0, ge=-50, le=50)
    rate_profile: list[RatePoint] = Field(default_factory=default_rate_profile)

    @field_validator("rate_profile")
    @classmethod
    def sort_rate_profile(cls, value: list[RatePoint]) -> list[RatePoint]:
        return sorted(value, key=lambda point: point.margin_db, reverse=True)


class SConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    min_elevation_deg: float = Field(default=5, ge=0, le=90)
    max_data_rate_mbps: float = Field(default=0, ge=0)


class StationFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str = Field(min_length=2, max_length=24)
    name: str = Field(min_length=1, max_length=80)
    lat_deg: float = Field(ge=-90, le=90)
    lon_deg: float = Field(ge=-180, le=180)
    altitude_m: float = Field(ge=-500, le=9000)
    enabled: bool = True
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    tags: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=3000)
    horizon_mask: list[HorizonMaskPoint] = Field(default_factory=list)
    outage_intervals: list[OutageInterval] = Field(default_factory=list)

    @field_validator("code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        return _clean_code(value)

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, value: list[str]) -> list[str]:
        return _clean_list(value)


class AntennaFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=1, max_length=80)
    enabled: bool = True
    band_mode: BandMode
    ka: KaConfig | None = None
    s: SConfig | None = None

    # Tracking / physical limits
    prep_time_s: float = Field(default=120, ge=0)
    settle_time_s: float = Field(default=5, ge=0)
    # Only used for repositioning between different satellites.
    az_slew_deg_s: float = Field(default=0.8, gt=0, allow_inf_nan=False)
    el_slew_deg_s: float = Field(default=0.5, gt=0, allow_inf_nan=False)
    azimuth_min_deg: float = Field(default=0, ge=0, le=360)
    azimuth_max_deg: float = Field(default=360, ge=0, le=360)
    max_elevation_deg: float = Field(default=90, ge=0, le=90)

    # Antenna wind protection policy
    gust_stow_ms: float = Field(default=17.2, ge=0, le=100)
    gust_restore_ms: float = Field(default=14, ge=0, le=100)
    stow_lead_s: float = Field(default=60, ge=0)
    restore_delay_s: float = Field(default=300, ge=0)
    safe_wind_window_s: float = Field(default=300, ge=0)

    # Reference data / administration
    allowed_satellite_ids: list[str] = Field(default_factory=list)
    unavailable_intervals: list[OutageInterval] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def drop_removed_fields(cls, data):
        """Accept legacy resource snapshots while no longer exposing dead fields."""
        if not isinstance(data, dict):
            return data
        cleaned = dict(data)
        for key in (
            "max_simultaneous_targets",
            "antenna_diameter_m",
            "hardware_model",
            "tags",
            "notes",
        ):
            cleaned.pop(key, None)
        for band in ("ka", "s"):
            config = cleaned.get(band)
            if not isinstance(config, dict):
                continue
            config = dict(config)
            config.pop("role", None)
            if band == "s":
                config.pop("frequency_ghz", None)
                config.pop("polarization", None)
            cleaned[band] = config
        return cleaned

    @field_validator("code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        return _clean_code(value)

    @field_validator("allowed_satellite_ids")
    @classmethod
    def clean_lists(cls, value: list[str]) -> list[str]:
        return _clean_list(value)

    @model_validator(mode="after")
    def validate_capabilities(self) -> "AntennaFields":
        if self.band_mode == "KA":
            if self.ka is None:
                raise ValueError("Ka 天线必须填写 Ka 频段参数")
            if self.s is not None:
                raise ValueError("纯 Ka 天线不能填写 S 频段参数")
        elif self.band_mode == "S":
            if self.s is None:
                raise ValueError("S 天线必须填写 S 频段参数")
            if self.ka is not None:
                raise ValueError("纯 S 天线不能填写 Ka 频段参数")
        else:
            if self.ka is None or self.s is None:
                raise ValueError("Ka+S 复合天线必须同时填写 Ka 和 S 参数")
        if self.azimuth_max_deg <= self.azimuth_min_deg:
            raise ValueError("方位角上限必须大于下限")
        if self.gust_restore_ms > self.gust_stow_ms:
            raise ValueError("阵风恢复门限不能高于收藏门限")
        return self


class StationCreate(StationFields):
    seed_default_antennas: bool = True


class StationUpdate(StationFields):
    pass


class StationOut(StationFields):
    id: str
    created_at: str
    updated_at: str


class AntennaCreate(AntennaFields):
    station_id: str


class AntennaUpdate(AntennaFields):
    pass


class AntennaOut(AntennaFields):
    id: str
    station_id: str
    created_at: str
    updated_at: str


class ResourceSummary(BaseModel):
    station_count: int
    enabled_station_count: int
    antenna_count: int
    enabled_antenna_count: int
    ka_capable_count: int
    enabled_ka_capable_count: int
    s_capable_count: int
    enabled_s_capable_count: int
    dual_band_count: int
    enabled_dual_band_count: int


class StateResponse(BaseModel):
    stations: list[StationOut]
    antennas: list[AntennaOut]
    summary: ResourceSummary
    updated_at: str


class PersistedData(BaseModel):
    version: int = 1
    stations: list[StationOut]
    antennas: list[AntennaOut]
    updated_at: str


class HealthResponse(BaseModel):
    status: str
    service: str
    time: str
