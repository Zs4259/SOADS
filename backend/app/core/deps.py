"""FastAPI 依赖：向模块路由注入平台配置与上下文。"""

from __future__ import annotations

from fastapi import Depends, Request

from app.core.config import PlatformConfig
from app.core.module import PlatformContext, build_context


def get_platform_config(request: Request) -> PlatformConfig:
    return request.app.state.config


def get_context(config: PlatformConfig = Depends(get_platform_config)) -> PlatformContext:
    return build_context(config)
