"""按源每日调用预算，避免把彩云/和风免费额度打满。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .db import Database

_CHINA_TZ = timezone(timedelta(hours=8))


def quota_day() -> str:
    """彩云/和风按中国本地日期重置额度。"""
    return datetime.now(_CHINA_TZ).strftime("%Y-%m-%d")


class BudgetGuard:
    def __init__(self, db: Database, budgets: dict[str, Any] | None) -> None:
        self.db = db
        self.budgets = budgets or {}

    def _config(self, source: str) -> dict[str, Any]:
        return self.budgets.get(source) or {}

    def daily_limit(self, source: str) -> int | None:
        value = self._config(source).get("daily_limit")
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def reserve(self, source: str) -> int:
        try:
            return int(self._config(source).get("reserve", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def allow(self, source: str, *, count: bool = True) -> bool:
        """返回 True 表示可以调用；count=True 时先占用一次配额。"""
        limit = self.daily_limit(source)
        if limit is None or limit <= 0:
            return True
        usable = max(0, limit - self.reserve(source))
        day = quota_day()
        used = self.db.get_upstream_calls(source, day)
        if used >= usable:
            return False
        if count:
            used = self.db.increment_upstream_call(source, day)
            if used > usable:
                return False
        return True

    def status(self, source: str) -> dict[str, Any] | None:
        limit = self.daily_limit(source)
        if limit is None:
            return None
        day = quota_day()
        used = self.db.get_upstream_calls(source, day)
        reserve = self.reserve(source)
        usable = max(0, limit - reserve)
        return {
            "day": day,
            "calls_today": used,
            "daily_limit": limit,
            "reserve": reserve,
            "remaining_today": max(0, usable - used),
        }
