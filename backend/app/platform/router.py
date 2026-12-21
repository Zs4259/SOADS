"""平台自有路由：/api/v1/platform/*。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from app.contracts.assistant import (
    AssistantCapabilities,
    BriefResponse,
    ChatRequest,
    ChatResponse,
)
from app.contracts.catalog import Catalog
from app.contracts.common import Severity
from app.contracts.platform import (
    AlertsResponse,
    OverviewResponse,
    PlatformStatus,
    PublicConfig,
)
from app.core import assistant as assistant_service
from app.core.timeutil import now_utc

router = APIRouter()


@router.get("/config", response_model=PublicConfig, summary="前端启动公开配置（无密钥）")
def platform_config(request: Request) -> PublicConfig:
    return request.app.state.service.public_config()


@router.get("/status", response_model=PlatformStatus, summary="健康检查与模块清单")
def platform_status(request: Request) -> PlatformStatus:
    return request.app.state.service.status()


@router.get("/catalog", response_model=Catalog, summary="站点/天线/卫星主数据")
def platform_catalog(request: Request) -> Catalog:
    return request.app.state.service.catalog()


@router.get("/overview", response_model=OverviewResponse, summary="首页概览快照")
def platform_overview(request: Request) -> OverviewResponse:
    return request.app.state.service.overview()


@router.get("/alerts", response_model=AlertsResponse, summary="有效告警列表与筛选")
def platform_alerts(
    request: Request,
    module_id: str | None = Query(default=None),
    severity: Severity | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> AlertsResponse:
    return request.app.state.service.alerts(
        module_id=module_id, severity=severity, limit=limit, offset=offset
    )


@router.get("/artifacts/{module_id}/{name}", summary="读取结构化产物")
def platform_artifact(module_id: str, name: str, request: Request) -> dict[str, Any]:
    return request.app.state.artifacts.read(module_id, name)


@router.get(
    "/assistant/capabilities",
    response_model=AssistantCapabilities,
    summary="助手能力与推荐问题",
)
def assistant_capabilities(request: Request) -> AssistantCapabilities:
    return assistant_service.capabilities(request.app.state.config)


@router.post("/assistant/brief", response_model=BriefResponse, summary="规则版中文态势简报")
def assistant_brief(request: Request) -> BriefResponse:
    state = request.app.state
    snapshot = state.service.overview()
    return assistant_service.build_brief(snapshot, state.config, now_utc())


@router.post("/assistant/chat", response_model=ChatResponse, summary="LLM 上下文问答（只读）")
def assistant_chat(payload: ChatRequest, request: Request) -> ChatResponse:
    state = request.app.state
    snapshot = state.service.overview()
    return assistant_service.chat(
        question=payload.question,
        snapshot=snapshot,
        config=state.config,
        artifacts=state.artifacts,
        now=now_utc(),
    )
