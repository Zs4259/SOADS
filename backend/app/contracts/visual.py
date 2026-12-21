"""声明式可视化契约：ChartSpec / GanttSpec / MapSpec（模块不写 ECharts option）。"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.timeutil import UtcDateTime

from .common import Severity, TimeWindow


def _finite_float(v: float) -> float:
    if not math.isfinite(v):
        raise ValueError("数值不允许 NaN/Infinity")
    return v


# ---------- ChartSpec（单 Y 轴，X 轴恒为 UTC 时间） ----------


class ChartPoint(BaseModel):
    time_utc: UtcDateTime
    value: float | None = None

    @field_validator("value")
    @classmethod
    def _finite(cls, v: float | None) -> float | None:
        return None if v is None else _finite_float(v)


class ChartSeries(BaseModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    type: Literal["line", "bar", "area"] = "line"
    points: list[ChartPoint] = Field(default_factory=list, max_length=2000)

    @model_validator(mode="after")
    def _strictly_ascending(self) -> "ChartSeries":
        times = [p.time_utc for p in self.points]
        if any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ValueError(f"系列 {self.id} 的 points 时间必须严格升序")
        return self


class YAxis(BaseModel):
    label: str = Field(min_length=1)
    unit: str = ""


class ChartThreshold(BaseModel):
    value: float
    label: str = Field(min_length=1)
    severity: Severity = "warning"

    @field_validator("value")
    @classmethod
    def _finite(cls, v: float) -> float:
        return _finite_float(v)


class ChartAnnotation(BaseModel):
    time_utc: UtcDateTime
    label: str = Field(min_length=1)
    severity: Severity = "info"


class ChartSpec(BaseModel):
    chart_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    subtitle: str | None = None
    y_axis: YAxis
    series: list[ChartSeries] = Field(default_factory=list, max_length=8)
    thresholds: list[ChartThreshold] = Field(default_factory=list)
    annotations: list[ChartAnnotation] = Field(default_factory=list)


# ---------- GanttSpec ----------


class GanttLane(BaseModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    station_id: str | None = None
    band: Literal["ka", "s", "x", "other"] = "other"
    status: Literal["available", "degraded", "unavailable"] = "available"


class GanttTask(BaseModel):
    id: str = Field(min_length=1)
    lane_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    start_utc: UtcDateTime
    end_utc: UtcDateTime
    satellite_id: str | None = None
    status: Literal["planned", "conflict", "unassigned"] = "planned"
    detail: str | None = None

    @model_validator(mode="after")
    def _ordered(self) -> "GanttTask":
        if self.end_utc <= self.start_utc:
            raise ValueError(f"任务 {self.id} 的 end_utc 必须晚于 start_utc")
        return self


class GanttMarker(BaseModel):
    id: str = Field(min_length=1)
    lane_id: str = Field(min_length=1)
    time_utc: UtcDateTime
    label: str = Field(min_length=1)
    kind: Literal["setup", "maintenance", "event"] = "event"


class GanttSpec(BaseModel):
    gantt_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    subtitle: str | None = None
    window: TimeWindow
    lanes: list[GanttLane] = Field(default_factory=list)
    tasks: list[GanttTask] = Field(default_factory=list)
    markers: list[GanttMarker] = Field(default_factory=list)


# ---------- MapSpec ----------


class MapMarker(BaseModel):
    id: str = Field(min_length=1)
    kind: Literal["station", "satellite", "other"] = "station"
    label: str = Field(min_length=1)
    lat_deg: float = Field(ge=-90, le=90)
    lon_deg: float = Field(ge=-180, le=180)
    severity: Severity = "info"
    status_label: str | None = None
    detail: str | None = None


class MapLegendItem(BaseModel):
    severity: Severity
    label: str = Field(min_length=1)


class MapSpec(BaseModel):
    map_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    subtitle: str | None = None
    markers: list[MapMarker] = Field(default_factory=list)
    legend: list[MapLegendItem] = Field(default_factory=list)
