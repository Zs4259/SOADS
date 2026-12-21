"""统一错误类型 AppError 与异常处理器（ProblemDetails）。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.contracts.common import FieldError, ProblemDetails
from app.core.logging import get_trace_id

logger = logging.getLogger("soads.errors")

PROBLEM_MEDIA_TYPE = "application/problem+json"


class AppError(Exception):
    """模块 service 与底座可抛出的业务错误，统一转为 ProblemDetails。"""

    def __init__(
        self,
        code: str,
        status: int,
        title: str,
        detail: str,
        retryable: bool = False,
        field_errors: list[FieldError | dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.status = status
        self.title = title
        self.detail = detail
        self.retryable = retryable
        self.field_errors = field_errors or []


def problem_response(problem: ProblemDetails, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=problem.status,
        content=problem.model_dump(mode="json"),
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


_HTTP_CODE_MAP: dict[int, tuple[str, str, str]] = {
    400: ("BAD_REQUEST", "请求参数不合法", "请求参数不合法"),
    403: ("FORBIDDEN", "无权访问", "没有权限执行该操作"),
    404: ("NOT_FOUND", "资源不存在", "请求的资源或接口不存在"),
    405: ("BAD_REQUEST", "请求方法不被允许", "该路径不支持当前请求方法"),
    503: ("MODULE_UNAVAILABLE", "服务暂不可用", "服务暂不可用，请稍后重试"),
}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        trace = get_trace_id(request)
        try:
            field_errors = [FieldError.model_validate(item) for item in exc.field_errors]
        except Exception:  # noqa: BLE001 - 兜底：错误格式不合法时不阻塞错误响应
            field_errors = []
        problem = ProblemDetails(
            code=exc.code,
            title=exc.title,
            status=exc.status,
            detail=exc.detail,
            trace_id=trace,
            retryable=exc.retryable,
            field_errors=field_errors,
        )
        return problem_response(problem, headers={"X-Request-ID": trace})

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        trace = get_trace_id(request)
        code, title, detail = _HTTP_CODE_MAP.get(
            exc.status_code, ("BAD_REQUEST", "请求失败", "请求未能完成")
        )
        if exc.status_code == 404 and isinstance(exc.detail, str) and exc.detail not in ("Not Found", ""):
            detail = exc.detail
        problem = ProblemDetails(
            code=code, title=title, status=exc.status_code, detail=detail, trace_id=trace
        )
        return problem_response(problem, headers={"X-Request-ID": trace})

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        trace = get_trace_id(request)
        field_errors: list[FieldError] = []
        for err in exc.errors():
            loc = [p if isinstance(p, int) else str(p) for p in err.get("loc", ())]
            field_errors.append(FieldError(loc=loc, msg=str(err.get("msg", "参数不合法"))))
        problem = ProblemDetails(
            code="VALIDATION_ERROR",
            title="请求参数校验失败",
            status=422,
            detail="请求参数或请求体不符合契约",
            trace_id=trace,
            retryable=False,
            field_errors=field_errors,
        )
        return problem_response(problem, headers={"X-Request-ID": trace})

    @app.exception_handler(Exception)
    async def _handle_unhandled(request: Request, exc: Exception) -> JSONResponse:
        trace = get_trace_id(request)
        logger.error(
            "未捕获异常 request_id=%s method=%s path=%s error=%s",
            trace,
            request.method,
            request.url.path,
            type(exc).__name__,
            exc_info=exc,
        )
        problem = ProblemDetails(
            code="INTERNAL_ERROR",
            title="服务器内部错误",
            status=500,
            detail="服务处理请求时发生未预期错误，请根据 trace_id 查询日志",
            trace_id=trace,
            retryable=False,
        )
        return problem_response(problem, headers={"X-Request-ID": trace})
