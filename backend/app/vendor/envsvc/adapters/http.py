"""带超时、重试、限流的 JSON HTTP 客户端。"""
from __future__ import annotations

import asyncio
from typing import Any

import httpx

from ..domain.errors import (
    UpstreamBadData,
    UpstreamHTTPError,
    UpstreamRateLimit,
    UpstreamTimeout,
)
from ..infra.ratelimit import TokenBucket


class JsonHttpClient:
    def __init__(
        self,
        *,
        source_id: str,
        timeout_s: float = 8.0,
        retries: int = 1,
        user_agent: str = "env-gateway/0.1",
        rate_per_s: float = 5.0,
        capacity: int | None = None,
    ) -> None:
        self.source_id = source_id
        self.retries = max(0, int(retries))
        self._bucket = TokenBucket(rate_per_s=rate_per_s, capacity=capacity)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s),
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )

    async def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            await self._bucket.acquire()
            try:
                response = await self._client.get(url, params=params, headers=headers)
            except httpx.TimeoutException as exc:
                last_error = exc
                if attempt < self.retries:
                    await asyncio.sleep(0.3 * (2**attempt))
                    continue
                raise UpstreamTimeout(
                    f"{self.source_id} 上游请求超时",
                    source=self.source_id,
                    details={"url": url},
                ) from exc
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self.retries:
                    await asyncio.sleep(0.3 * (2**attempt))
                    continue
                raise UpstreamHTTPError(
                    f"{self.source_id} 上游连接失败：{exc}",
                    source=self.source_id,
                    details={"url": url},
                ) from exc

            if response.status_code == 429:
                raise UpstreamRateLimit(
                    f"{self.source_id} 上游触发限流",
                    source=self.source_id,
                    details={
                        "url": url,
                        "retry_after": response.headers.get("Retry-After"),
                    },
                )

            if response.status_code >= 500:
                last_error = UpstreamHTTPError(
                    f"{self.source_id} 上游 HTTP {response.status_code}",
                    source=self.source_id,
                    details={"url": url},
                )
                if attempt < self.retries:
                    await asyncio.sleep(0.3 * (2**attempt))
                    continue
                raise last_error

            if response.status_code >= 400:
                raise UpstreamHTTPError(
                    f"{self.source_id} 上游 HTTP {response.status_code}",
                    source=self.source_id,
                    details={"url": url, "status": response.status_code},
                    retryable=False,
                )

            try:
                return response.json()
            except ValueError as exc:
                raise UpstreamBadData(
                    f"{self.source_id} 上游返回的不是合法 JSON",
                    source=self.source_id,
                    details={"url": url},
                ) from exc

        raise UpstreamHTTPError(
            f"{self.source_id} 上游请求失败：{last_error}",
            source=self.source_id,
        )

    async def get_text(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        """获取纯文本端点（如 JMA latest_time.txt）。"""
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            await self._bucket.acquire()
            try:
                response = await self._client.get(url, params=params, headers=headers)
            except httpx.TimeoutException as exc:
                last_error = exc
                if attempt < self.retries:
                    await asyncio.sleep(0.3 * (2**attempt))
                    continue
                raise UpstreamTimeout(
                    f"{self.source_id} 上游请求超时",
                    source=self.source_id,
                    details={"url": url},
                ) from exc
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self.retries:
                    await asyncio.sleep(0.3 * (2**attempt))
                    continue
                raise UpstreamHTTPError(
                    f"{self.source_id} 上游连接失败：{exc}",
                    source=self.source_id,
                    details={"url": url},
                ) from exc

            if response.status_code == 429:
                raise UpstreamRateLimit(
                    f"{self.source_id} 上游触发限流",
                    source=self.source_id,
                    details={
                        "url": url,
                        "retry_after": response.headers.get("Retry-After"),
                    },
                )
            if response.status_code >= 500:
                last_error = UpstreamHTTPError(
                    f"{self.source_id} 上游 HTTP {response.status_code}",
                    source=self.source_id,
                    details={"url": url},
                )
                if attempt < self.retries:
                    await asyncio.sleep(0.3 * (2**attempt))
                    continue
                raise last_error
            if response.status_code >= 400:
                raise UpstreamHTTPError(
                    f"{self.source_id} 上游 HTTP {response.status_code}",
                    source=self.source_id,
                    details={"url": url, "status": response.status_code},
                    retryable=False,
                )
            return response.text

        raise UpstreamHTTPError(
            f"{self.source_id} 上游请求失败：{last_error}",
            source=self.source_id,
        )

    async def aclose(self) -> None:
        await self._client.aclose()
