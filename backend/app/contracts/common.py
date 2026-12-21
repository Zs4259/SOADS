"""公共基础类型：时间、级别、来源/实体引用、KPI、列表包装、错误响应。"""

from __future__ import annotations

import math
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.timeutil import UtcDateTime

Severity = Literal["info", "watch", "warning", "critical"]
SEVERITIES: tuple[str, ...] = ("info", "watch", "warning", "critical")


class SourceRef(BaseModel):
    name: str = Field(min_length=1)
    updated_at_utc: UtcDateTime
    stale: bool = False


class EntityRef(BaseModel):
    type: Literal["station", "antenna", "satellite", "other"]
    id: str = Field(min_length=1)


class KpiItem(BaseModel):
    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    value: float | int | str | None
    unit: str | None = None
    severity: Severity | None = None
    hint: str | None = None

    @field_validator("value")
    @classmethod
    def _finite(cls, v: float | int | str | None) -> float | int | str | None:
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError("KPI 数值不允许 NaN/Infinity")
        return v


class TimeWindow(BaseModel):
    start_utc: UtcDateTime
    end_utc: UtcDateTime

    @model_validator(mode="after")
    def _ordered(self) -> "TimeWindow":
        if self.end_utc <= self.start_utc:
            raise ValueError("end_utc 必须晚于 start_utc")
        return self


T = TypeVar("T")


class ListEnvelope(BaseModel, Generic[T]):
    items: list[T]
    total: int
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime


class FieldError(BaseModel):
    loc: list[str | int]
    msg: str


class ProblemDetails(BaseModel):
    code: str
    title: str
    status: int
    detail: str
    trace_id: str
    retryable: bool = False
    field_errors: list[FieldError] = Field(default_factory=list)
