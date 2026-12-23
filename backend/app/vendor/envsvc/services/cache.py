"""缓存键与 TTL/stale 判定。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..domain.models import GeoPoint
from ..domain.types import now_utc
from ..infra.db import Database


@dataclass
class CacheEntry:
    payload: dict[str, Any]
    source: str
    product: str
    created_at: datetime
    expires_at: datetime

    def age_s(self, now: datetime | None = None) -> float:
        current = now or now_utc()
        return max(0.0, (current - self.created_at).total_seconds())

    def is_fresh(self, now: datetime | None = None) -> bool:
        current = now or now_utc()
        return current < self.expires_at

    def is_stale_ok(self, max_stale_s: float, now: datetime | None = None) -> bool:
        return self.age_s(now) <= float(max_stale_s)


class CacheService:
    def __init__(self, db: Database, config: dict[str, Any]) -> None:
        self.db = db
        cache_cfg = config.get("cache") or {}
        self.precision = int(cache_cfg.get("latlon_precision", 3))
        self.negative_ttl_s = float(cache_cfg.get("negative_ttl_s", 30))

    def make_key(
        self,
        product: str,
        point: GeoPoint,
        sources: list[str] | None,
        params: dict[str, Any] | None = None,
    ) -> str:
        payload = {
            "product": product,
            "lat": round(float(point.lat), self.precision),
            "lon": round(float(point.lon), self.precision),
            "sources": list(sources) if sources else "auto",
            "params": params or {},
        }
        blob = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        digest = hashlib.sha1(blob.encode("utf-8")).hexdigest()
        return f"{product}:{digest}"

    def get(self, key: str) -> CacheEntry | None:
        row = self.db.get_cache(key)
        if row is None:
            return None
        created_at = row.get("created_at")
        expires_at = row.get("expires_at")
        if created_at is None or expires_at is None:
            return None
        return CacheEntry(
            payload=row["payload"],
            source=row["source"],
            product=row["product"],
            created_at=created_at,
            expires_at=expires_at,
        )

    def set(
        self,
        key: str,
        payload: dict[str, Any],
        *,
        source: str,
        product: str,
        ttl_s: float,
    ) -> None:
        self.db.set_cache(
            key,
            payload,
            source=source,
            product=product,
            ttl_s=ttl_s,
        )

    def cleanup(self) -> int:
        return self.db.delete_expired_cache()
