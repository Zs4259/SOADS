"""模块摘要契约 SituationSummary。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.core.timeutil import UtcDateTime, parse_utc

from .common import EntityRef, KpiItem, Severity, SourceRef, TimeWindow


class Finding(BaseModel):
    text: str = Field(min_length=1)
    severity: Severity = "info"
    refs: list[EntityRef] = Field(default_factory=list)


class Recommendation(BaseModel):
    text: str = Field(min_length=1)
    priority: Literal["high", "medium", "low"] = "medium"
    refs: list[EntityRef] = Field(default_factory=list)


class SituationSummary(BaseModel):
    module_id: str
    module_title: str
    status: Literal["ok", "degraded", "unavailable"]
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    window: TimeWindow | None = None
    headline: str = Field(min_length=1, max_length=80)
    headline_severity: Severity = "info"
    kpis: list[KpiItem] = Field(default_factory=list, max_length=6)
    findings: list[Finding] = Field(default_factory=list, max_length=5)
    recommendations: list[Recommendation] = Field(default_factory=list, max_length=5)
    sources: list[SourceRef] = Field(default_factory=list)
    notes: str | None = None

    @model_validator(mode="after")
    def _window_required_when_ok(self) -> "SituationSummary":
        if self.status == "ok" and self.window is None:
            raise ValueError("status=ok 时 window 必填")
        return self

    @classmethod
    def unavailable(
        cls,
        module_id: str,
        module_title: str,
        as_of_utc: object,
        reason: str,
    ) -> "SituationSummary":
        """底座与模块共用的不可用兜底摘要。"""
        as_of = parse_utc(as_of_utc)
        text = f"模块暂不可用：{reason or '未知原因'}"
        if len(text) > 80:
            text = text[:79] + "…"
        return cls(
            module_id=module_id,
            module_title=module_title,
            status="unavailable",
            generated_at_utc=as_of,
            as_of_utc=as_of,
            window=None,
            headline=text,
            headline_severity="info",
            kpis=[],
            findings=[],
            recommendations=[],
            sources=[],
            notes=reason or None,
        )
