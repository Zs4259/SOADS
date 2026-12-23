"""按源的异步 token bucket。"""
from __future__ import annotations

import asyncio
import time


class TokenBucket:
    def __init__(self, rate_per_s: float = 5.0, capacity: int | None = None) -> None:
        self.rate = max(0.1, float(rate_per_s))
        self.capacity = float(capacity or max(1, int(round(self.rate))))
        self.tokens = self.capacity
        self.updated_at = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                self.tokens = min(
                    self.capacity,
                    self.tokens + (now - self.updated_at) * self.rate,
                )
                self.updated_at = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait_s = (1.0 - self.tokens) / self.rate
            await asyncio.sleep(wait_s)
