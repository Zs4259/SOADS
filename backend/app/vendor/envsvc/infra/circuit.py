"""简单的按源熔断器。"""
from __future__ import annotations

import threading
import time


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, cooldown_s: float = 60.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self._state: dict[str, dict[str, float]] = {}
        self._lock = threading.Lock()

    def allow(self, source: str) -> bool:
        with self._lock:
            state = self._state.get(source)
            if not state:
                return True
            open_until = state.get("open_until", 0.0)
            return time.monotonic() >= open_until

    def record_success(self, source: str) -> None:
        with self._lock:
            self._state.pop(source, None)

    def record_failure(self, source: str) -> None:
        with self._lock:
            state = self._state.setdefault(source, {"failures": 0.0, "open_until": 0.0})
            state["failures"] += 1.0
            if state["failures"] >= self.failure_threshold:
                state["open_until"] = time.monotonic() + self.cooldown_s

    def state(self, source: str) -> str:
        with self._lock:
            state = self._state.get(source)
            if not state:
                return "closed"
            open_until = state.get("open_until", 0.0)
            if open_until <= 0.0:
                return "closed"
            return "open" if time.monotonic() < open_until else "half_open"
