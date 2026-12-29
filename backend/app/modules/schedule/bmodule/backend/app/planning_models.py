from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import normalize_utc

Priority = Literal["P1", "P2", "P3"]
ResumeMode = Literal["continuous", "resumable"]


def tle_checksum(line: str) -> int:
    total = 0
    for char in line[:68]:
        if char.isdigit():
            total += int(char)
        elif char == "-":
            total -= 1
    return total % 10


def clean_tle_line(line: str, expected: str) -> str:
    text = line.strip()
    if len(text) != 69:
        raise ValueError(f"TLE 第 {expected} 行必须是 69 个字符，当前为 {len(text)}")
    if not text.startswith(expected + " "):
        raise ValueError(f"TLE 第 {expected} 行开头不正确")
    if not text[68].isdigit() or int(text[68]) != tle_checksum(text):
        raise ValueError(f"TLE 第 {expected} 行校验和错误")
    return text


def parse_tle(tle_line1: str, tle_line2: str) -> dict:
    line1 = clean_tle_line(tle_line1, "1")
    line2 = clean_tle_line(tle_line2, "2")
    norad1 = line1[2:7].strip()
    norad2 = line2[2:7].strip()
    if norad1 != norad2:
        raise ValueError("TLE 两行的 NORAD 编号不一致")

    two_digit_year = int(line1[18:20])
    year = 2000 + two_digit_year if two_digit_year < 57 else 1900 + two_digit_year
    day_of_year = float(line1[20:32])
    epoch = datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(days=day_of_year - 1)

    mean_motion = float(line2[52:63])
    if mean_motion <= 0:
        raise ValueError("TLE 平均运动必须大于 0")

    eccentricity = float("0." + line2[26:33].strip())
    return {
        "norad_id": norad1,
        "epoch_utc": epoch.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "inclination_deg": float(line2[8:16]),
        "raan_deg": float(line2[17:25]),
        "eccentricity": eccentricity,
        "arg_perigee_deg": float(line2[34:42]),
        "mean_anomaly_deg": float(line2[43:51]),
        "mean_motion_rev_day": mean_motion,
        "period_min": round(1440.0 / mean_motion, 2),
    }


def _clean_code(value: str) -> str:
    text = value.strip().upper()
    if not (2 <= len(text) <= 24):
        raise ValueError("编号长度必须为 2-24")
    if not all(character.isalnum() or character in "_-" for character in text):
        raise ValueError("编号只能包含字母、数字、短横线和下划线")
    return text


class LinkPriority(BaseModel):
    """Priority of the three required links; all three remain mandatory."""

    model_config = ConfigDict(extra="forbid")

    ka1: int = Field(default=2, ge=1, le=9)
    ka2: int = Field(default=2, ge=1, le=9)
    s: int = Field(default=1, ge=1, le=9)


class SatelliteDayPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    daily_min_link_s: int = Field(ge=0, le=86400)
    high_elevation_min_deg: float = Field(default=30.0, ge=1.0, le=90.0)
    high_elevation_min_duration_s: int = Field(default=0, ge=0, le=86400)

    @field_validator("date")
    @classmethod
    def validate_date(cls, value: str) -> str:
        date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def validate_high_requirement(self) -> "SatelliteDayPlan":
        if self.high_elevation_min_duration_s > self.daily_min_link_s:
            raise ValueError("高仰角每日最低时长不能超过当日最低建链时长")
        return self


class SatelliteFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str = Field(min_length=2, max_length=24)
    name: str = Field(min_length=1, max_length=120)
    tle_name: str = Field(default="", max_length=120)
    tle_line1: str
    tle_line2: str
    enabled: bool = True
    daily_min_link_s: int = Field(default=14400, ge=0, le=86400)
    link_setup_s: int = Field(default=0, ge=0, le=3600)
    link_teardown_s: int = Field(default=0, ge=0, le=3600)
    high_elevation_min_deg: float = Field(default=30.0, ge=1.0, le=90.0)
    high_elevation_min_duration_s: int = Field(default=0, ge=0, le=86400)
    link_priority: LinkPriority = Field(default_factory=LinkPriority)
    daily_plans: list[SatelliteDayPlan] = Field(default_factory=list)
    notes: str = Field(default="", max_length=3000)

    @field_validator("code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        return _clean_code(value)

    @model_validator(mode="after")
    def validate_high_elevation_requirement(self) -> "SatelliteFields":
        if (
            self.daily_min_link_s is not None
            and self.high_elevation_min_duration_s is not None
            and self.high_elevation_min_duration_s > self.daily_min_link_s
        ):
            raise ValueError("高仰角每日最低时长不能超过每日最低建链时长")
        if self.daily_plans is not None:
            dates = [plan.date for plan in self.daily_plans]
            if len(dates) != len(set(dates)):
                raise ValueError("每日计划中存在重复日期")
            self.daily_plans = sorted(self.daily_plans, key=lambda plan: plan.date)
        return self


class SatelliteUpdate(SatelliteFields):
    daily_min_link_s: int | None = Field(default=None, ge=0, le=86400)
    high_elevation_min_deg: float | None = Field(default=None, ge=1.0, le=90.0)
    high_elevation_min_duration_s: int | None = Field(default=None, ge=0, le=86400)
    link_priority: LinkPriority | None = None
    daily_plans: list[SatelliteDayPlan] | None = None


class SatelliteOut(SatelliteFields):
    id: str
    norad_id: str
    epoch_utc: str
    inclination_deg: float
    raan_deg: float
    eccentricity: float
    arg_perigee_deg: float
    mean_anomaly_deg: float
    mean_motion_rev_day: float
    period_min: float
    created_at: str
    updated_at: str


class TaskFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str = Field(min_length=2, max_length=24)
    name: str = Field(min_length=1, max_length=120)
    satellite_id: str
    enabled: bool = True
    priority: Priority = "P2"
    earliest_start_utc: str
    latest_end_utc: str
    min_service_duration_s: int = Field(default=480, ge=1, le=86400)
    required_ka_count: int = Field(default=2, ge=0, le=8)
    required_s_count: int = Field(default=1, ge=0, le=8)
    @model_validator(mode="before")
    @classmethod
    def drop_retired_fields(cls, values):
        if isinstance(values, dict):
            return {k:v for k,v in values.items() if k != "data_volume_gb"}
        return values
    resume_mode: ResumeMode = "continuous"
    allowed_station_ids: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=3000)

    @field_validator("code")
    @classmethod
    def validate_code(cls, value: str) -> str:
        return _clean_code(value)

    @field_validator("earliest_start_utc", "latest_end_utc")
    @classmethod
    def validate_times(cls, value: str) -> str:
        return normalize_utc(value)

    @field_validator("allowed_station_ids")
    @classmethod
    def clean_stations(cls, value: list[str]) -> list[str]:
        output: list[str] = []
        for item in value:
            text = item.strip()
            if text and text not in output:
                output.append(text)
        return output

    @model_validator(mode="after")
    def validate_window(self) -> "TaskFields":
        start = datetime.fromisoformat(self.earliest_start_utc.replace("Z", "+00:00"))
        end = datetime.fromisoformat(self.latest_end_utc.replace("Z", "+00:00"))
        if end <= start:
            raise ValueError("最晚结束时间必须晚于最早开始时间")
        if self.min_service_duration_s > (end - start).total_seconds():
            raise ValueError("最短服务时长不能超过任务时间窗口")
        if self.required_ka_count + self.required_s_count <= 0:
            raise ValueError("Ka 和 S 天线需求不能同时为 0")
        return self


class TaskCreate(TaskFields):
    pass


class TaskUpdate(TaskFields):
    pass


class TaskOut(TaskFields):
    id: str
    created_at: str
    updated_at: str


class PlanningSummary(BaseModel):
    satellite_count: int
    enabled_satellite_count: int
    task_count: int
    enabled_task_count: int
    p1_task_count: int
    satellites_with_tasks: int
    total_daily_min_link_s: int = 0
    enabled_daily_min_link_s: int = 0
    signal_requirement: str = "2 Ka + 1 S"


class SatelliteDailyRequirement(BaseModel):
    satellite_id: str
    daily_min_link_s: int = Field(ge=0, le=86400)


class SatelliteDailyRequirementBatch(BaseModel):
    satellites: list[SatelliteDailyRequirement]


class PlanningStateResponse(BaseModel):
    satellites: list[SatelliteOut]
    tasks: list[TaskOut]
    summary: PlanningSummary
    updated_at: str


def satellite_day_plan(satellite, day: str) -> SatelliteDayPlan | None:
    for plan in getattr(satellite, "daily_plans", ()) or ():
        if plan.date == day:
            return plan
    return None


class PlanningPersistedData(BaseModel):
    version: int = 1
    satellites: list[SatelliteOut]
    tasks: list[TaskOut]
    updated_at: str
