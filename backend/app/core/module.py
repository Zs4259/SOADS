"""模块元数据 Module 与 PlatformContext。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from fastapi import APIRouter

from app.contracts.alert import Alert
from app.contracts.summary import SituationSummary
from app.core.config import PlatformConfig
from app.core.timeutil import now_utc


@dataclass(frozen=True)
class PlatformContext:
    now_utc: datetime  # 平台时钟（演示模式 = demo_as_of_utc）
    demo_mode: bool
    config: PlatformConfig  # 平台配置（只读）


@dataclass(frozen=True)
class Module:
    id: str  # 必须等于目录名
    title: str  # 中文显示名
    owner: str  # "A" / "B" / "C"
    version: str  # 模块版本，如 "0.1.0"
    router: APIRouter  # 挂载到 /api/v1/<id>
    summary: Callable[[PlatformContext], SituationSummary] | None = None
    alerts: Callable[[PlatformContext], list[Alert]] | None = None
    health: Callable[[], dict[str, Any]] | None = None


def build_context(config: PlatformConfig) -> PlatformContext:
    return PlatformContext(now_utc=now_utc(), demo_mode=config.demo_mode, config=config)
