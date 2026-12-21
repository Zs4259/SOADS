"""告警契约 Alert。"""

from __future__ import annotations

import math

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.timeutil import UtcDateTime

from .common import EntityRef, Severity, SourceRef


def deep_link_matches(deep_link: str, module_id: str) -> bool:
    """deep_link 必须以 /m/<module_id> 开头（可带子路径或查询串），且不含空白。"""
    if not isinstance(deep_link, str) or not deep_link or any(ch.isspace() for ch in deep_link):
        return False
    prefix = f"/m/{module_id}"
    if not deep_link.startswith(prefix):
        return False
    rest = deep_link[len(prefix):]
    return rest == "" or rest.startswith("/") or rest.startswith("?")


class Alert(BaseModel):
    id: str = Field(min_length=1)
    module_id: str = Field(min_length=1)
    severity: Severity
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    raised_at_utc: UtcDateTime
    valid_from_utc: UtcDateTime
    valid_to_utc: UtcDateTime
    entities: list[EntityRef] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)
    sources: list[SourceRef] = Field(default_factory=list)
    deep_link: str = Field(min_length=1)

    @field_validator("metrics", mode="before")
    @classmethod
    def _finite_metrics(cls, v: object) -> dict[str, float]:
        if not isinstance(v, dict):
            raise ValueError("metrics 必须是对象")
        out: dict[str, float] = {}
        for key, val in v.items():
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f"metrics.{key} 必须是有限数字")
            out[str(key)] = float(val)
        return out

    @model_validator(mode="after")
    def _validity_and_link(self) -> "Alert":
        if self.valid_to_utc <= self.valid_from_utc:
            raise ValueError("valid_to_utc 必须晚于 valid_from_utc")
        if not deep_link_matches(self.deep_link, self.module_id):
            raise ValueError(f"deep_link 必须以 /m/{self.module_id} 开头")
        return self
