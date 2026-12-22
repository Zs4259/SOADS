"""平台接口契约：公开配置、状态、概览、告警列表。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.timeutil import UtcDateTime

from .alert import Alert
from .common import KpiItem  # noqa: F401  (保持契约模块聚合导出)
from .summary import SituationSummary


class AppInfo(BaseModel):
    name: str
    version: str


class Features(BaseModel):
    assistant: bool = True


class PublicConfig(BaseModel):
    app: AppInfo
    demo_mode: bool
    demo_as_of_utc: UtcDateTime | None = None
    refresh_seconds: int
    default_module: str
    modules_enabled: list[str]
    features: Features


class ModuleStatusItem(BaseModel):
    module_id: str
    title: str
    owner: str
    version: str
    status: Literal["ok", "error"]
    capabilities: list[str]
    health: dict[str, Any] | None = None


class ModuleFailure(BaseModel):
    name: str
    reason: str


class PlatformStatus(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    api_version: str = "v1"
    generated_at_utc: UtcDateTime
    demo_mode: bool
    modules: list[ModuleStatusItem]
    failures: list[ModuleFailure]


class AlertCounts(BaseModel):
    info: int = 0
    watch: int = 0
    warning: int = 0
    critical: int = 0


class OverviewModule(BaseModel):
    module_id: str
    module_title: str
    status: Literal["ok", "degraded", "unavailable"]
    summary: SituationSummary
    error: str | None = None


class OverviewResponse(BaseModel):
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    modules: list[OverviewModule]
    alerts: list[Alert]
    alert_counts: AlertCounts


class AlertsResponse(BaseModel):
    items: list[Alert]
    total: int
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
    counts: AlertCounts


class LogEntry(BaseModel):
    time_utc: UtcDateTime
    level: str = Field(min_length=1)
    logger: str = Field(min_length=1)
    message: str


class LogsResponse(BaseModel):
    items: list[LogEntry]
    total: int
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime


class EndpointInfo(BaseModel):
    method: str = Field(min_length=1)
    path: str = Field(min_length=1)
    summary: str = ""
    tags: list[str] = Field(default_factory=list)


class EndpointsResponse(BaseModel):
    items: list[EndpointInfo]
    total: int
    generated_at_utc: UtcDateTime
    as_of_utc: UtcDateTime
