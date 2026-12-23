"""平台自有路由：/api/v1/platform/*。"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.contracts.assistant import (
    AssistantCapabilities,
    BriefResponse,
    ChatRequest,
    ChatResponse,
)
from app.contracts.catalog import Catalog
from app.contracts.common import ProblemDetails, Severity
from app.contracts.platform import (
    AlertsResponse,
    EndpointInfo,
    EndpointsResponse,
    LogEntry,
    LogsResponse,
    OverviewResponse,
    PlatformStatus,
    PublicConfig,
)
from app.core import assistant as assistant_service
from app.core.errors import AppError
from app.core.logging import get_trace_id, recent_logs
from app.core.timeutil import now_utc

logger = logging.getLogger("soads.platform")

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


@router.get("/logs", response_model=LogsResponse, summary="后端运行日志（内存缓冲最近 500 条）")
def platform_logs(
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] | None = Query(
        default=None, description="最低日志级别过滤"
    ),
    limit: int = Query(default=200, ge=1, le=500),
) -> LogsResponse:
    now = now_utc()
    raw = recent_logs(limit=limit, min_level=level)
    items = [
        LogEntry(
            time_utc=entry["time_utc"],
            level=str(entry["level"]),
            logger=str(entry["logger"]),
            message=str(entry["message"]),
        )
        for entry in raw
    ]
    return LogsResponse(
        items=items, total=len(items), generated_at_utc=now, as_of_utc=now
    )


_METHOD_ORDER = {"GET": 0, "POST": 1, "PUT": 2, "PATCH": 3, "DELETE": 4}


@router.get("/endpoints", response_model=EndpointsResponse, summary="后端接口清单（接口与日志页展示）")
def platform_endpoints(request: Request) -> EndpointsResponse:
    spec = request.app.openapi()
    items: list[EndpointInfo] = []
    for path, ops in sorted(spec.get("paths", {}).items()):
        if not isinstance(ops, dict):
            continue
        for method, op in ops.items():
            key = str(method).upper()
            if key not in _METHOD_ORDER or not isinstance(op, dict):
                continue
            items.append(
                EndpointInfo(
                    method=key,
                    path=str(path),
                    summary=str(op.get("summary") or ""),
                    tags=[str(t) for t in (op.get("tags") or [])],
                )
            )
    items.sort(key=lambda i: (i.path, _METHOD_ORDER.get(i.method, 9)))
    now = now_utc()
    return EndpointsResponse(
        items=items, total=len(items), generated_at_utc=now, as_of_utc=now
    )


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


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _sse_response(request: Request, events: Iterator[tuple[str, dict[str, Any]]]) -> StreamingResponse:
    trace = get_trace_id(request)

    def generate() -> Iterator[str]:
        try:
            for event, payload in events:
                yield _sse(event, payload)
        except AppError as exc:
            problem = ProblemDetails(
                code=exc.code,
                title=exc.title,
                status=exc.status,
                detail=exc.detail,
                trace_id=trace,
                retryable=exc.retryable,
                field_errors=[],
            )
            yield _sse("error", problem.model_dump(mode="json"))
        except Exception:  # noqa: BLE001 - 流式响应中异常转为 error 事件
            logger.error("助手流式响应异常 trace_id=%s", trace, exc_info=True)
            problem = ProblemDetails(
                code="INTERNAL_ERROR",
                title="服务器内部错误",
                status=500,
                detail="生成过程发生未预期错误，请稍后重试或使用规则版简报",
                trace_id=trace,
                retryable=False,
            )
            yield _sse("error", problem.model_dump(mode="json"))

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/assistant/chat/stream", summary="LLM 上下文问答（SSE 流式，只读）")
def assistant_chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    state = request.app.state
    if not state.config.llm_configured:
        raise AppError(
            "LLM_NOT_CONFIGURED",
            503,
            "未配置大模型",
            "未配置 LLM_BASE_URL 或 LLM_MODEL，可使用规则版态势简报",
            retryable=False,
        )
    snapshot = state.service.overview()
    events = assistant_service.chat_stream_events(
        question=payload.question,
        snapshot=snapshot,
        config=state.config,
        artifacts=state.artifacts,
        now=now_utc(),
    )
    return _sse_response(request, events)


@router.post("/assistant/brief/stream", summary="中文态势简报（SSE 流式：模板 + AI 短文）")
def assistant_brief_stream(request: Request) -> StreamingResponse:
    state = request.app.state
    snapshot = state.service.overview()
    events = assistant_service.brief_stream_events(
        snapshot=snapshot,
        config=state.config,
        artifacts=state.artifacts,
        now=now_utc(),
    )
    return _sse_response(request, events)
