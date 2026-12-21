"""request_id 上下文、访问日志中间件与日志初始化。"""

from __future__ import annotations

import contextvars
import logging
import re
import sys
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("soads_request_id", default="-")


def configure_logging(level: int = logging.INFO) -> None:
    """初始化 soads 日志（不覆盖 uvicorn 日志配置）。"""
    logger = logging.getLogger("soads")
    if any(isinstance(h, logging.StreamHandler) for h in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False


def get_trace_id(request: Request | None = None) -> str:
    """优先取 request.state.request_id（异常处理器中也可靠），否则取上下文。"""
    if request is not None:
        rid = getattr(request.state, "request_id", None)
        if isinstance(rid, str) and rid:
            return rid
    return request_id_var.get()


class RequestContextMiddleware(BaseHTTPMiddleware):
    """为每个请求生成/透传 request_id，记录访问日志并写回 X-Request-ID 响应头。"""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[override]
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if _REQUEST_ID_RE.fullmatch(incoming) else uuid.uuid4().hex[:12]
        token = request_id_var.set(rid)
        request.state.request_id = rid
        start = time.perf_counter()
        status_code = 500
        access_log = logging.getLogger("soads.access")
        try:
            response = await call_next(request)
            status_code = response.status_code
        except Exception:
            access_log.error(
                "request_id=%s method=%s path=%s status=500 unhandled exception",
                rid,
                request.method,
                request.url.path,
            )
            raise
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 1)
            access_log.info(
                "request_id=%s method=%s path=%s status=%s duration_ms=%s",
                rid,
                request.method,
                request.url.path,
                status_code,
                duration_ms,
            )
            request_id_var.reset(token)
        response.headers[REQUEST_ID_HEADER] = rid
        return response
