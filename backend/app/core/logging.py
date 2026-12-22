"""request_id 上下文、访问日志中间件与日志初始化。"""

from __future__ import annotations

import contextvars
import logging
import re
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("soads_request_id", default="-")

_LOG_BUFFER_MAX = 500
_log_buffer: deque[dict[str, Any]] = deque(maxlen=_LOG_BUFFER_MAX)
_log_buffer_lock = threading.Lock()
_LEVEL_ORDER = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


class _BufferHandler(logging.Handler):
    """把最近日志保存在内存环形缓冲，供 /api/v1/platform/logs 查看。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                message = f"{message} [{type(record.exc_info[1]).__name__}]"
            entry = {
                "time_utc": datetime.fromtimestamp(record.created, tz=timezone.utc).replace(microsecond=0),
                "level": record.levelname,
                "logger": record.name,
                "message": message[:2000],
            }
            with _log_buffer_lock:
                _log_buffer.append(entry)
        except Exception:  # noqa: BLE001 - 日志记录失败不能影响业务
            self.handleError(record)


def recent_logs(limit: int = 200, min_level: str | None = None) -> list[dict[str, Any]]:
    """返回最近日志（时间升序）；min_level 为最低级别名（如 WARNING）。"""
    threshold = _LEVEL_ORDER.get((min_level or "").upper())
    with _log_buffer_lock:
        items = list(_log_buffer)
    if threshold is not None:
        items = [e for e in items if _LEVEL_ORDER.get(str(e.get("level", "")), 0) >= threshold]
    return items[-max(1, limit):]


def configure_logging(level: int = logging.INFO) -> None:
    """初始化 soads 日志（不覆盖 uvicorn 日志配置）。"""
    logger = logging.getLogger("soads")
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, _BufferHandler) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
    if not any(isinstance(h, _BufferHandler) for h in logger.handlers):
        logger.addHandler(_BufferHandler())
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
