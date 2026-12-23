"""统一异常与错误码。"""
from __future__ import annotations

from typing import Any


class EnvError(Exception):
    code = "INTERNAL"
    status_code = 500
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        source: str | None = None,
        details: dict[str, Any] | None = None,
        status_code: int | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.source = source
        self.details = details or {}
        if status_code is not None:
            self.status_code = status_code
        if retryable is not None:
            self.retryable = retryable

    def to_body(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "source": self.source,
            "details": self.details or None,
        }


class InvalidParam(EnvError):
    code = "INVALID_PARAM"
    status_code = 400


class SourceNotConfigured(EnvError):
    code = "SOURCE_NOT_CONFIGURED"
    status_code = 503


class NoSourceAvailable(EnvError):
    code = "NO_SOURCE"
    status_code = 503


class UpstreamTimeout(EnvError):
    code = "UPSTREAM_TIMEOUT"
    status_code = 504
    retryable = True


class UpstreamRateLimit(EnvError):
    code = "UPSTREAM_RATE_LIMIT"
    status_code = 503
    retryable = True


class UpstreamBadData(EnvError):
    code = "UPSTREAM_BAD_DATA"
    status_code = 502


class UpstreamHTTPError(EnvError):
    code = "UPSTREAM_HTTP_ERROR"
    status_code = 502
    retryable = True


class NoFreshData(EnvError):
    code = "NO_FRESH_DATA"
    status_code = 503
