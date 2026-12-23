"""NASA DONKI 适配器：CME、通知、地磁暴事件。

DONKI 不是实时通量源，主要补充 SWPC 之外的 CME/事件信息；`/space-weather/events`
会把它和 SWPC 的告警合并。API Key 只通过请求参数传给 NASA，不写入日志/URL 详情。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from ..domain.errors import UpstreamBadData
from ..domain.models import SourceInfo, SpaceWeatherAlert, SpaceWeatherNow
from ..domain.types import now_utc, parse_utc
from .http import JsonHttpClient
from .util import safe_float, severity_from_message


@dataclass
class DonkiEvents:
    alerts: list[SpaceWeatherAlert] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    latency_ms: float | None = None
    fetched_at: Any = None


class DonkiAdapter:
    id = "donki"
    capabilities = {"space_current", "alerts", "cme", "notifications", "gst"}
    ENDPOINTS = {
        "CME": "/CME",
        "notifications": "/notifications",
        "GST": "/GST",
    }

    def __init__(
        self,
        http: JsonHttpClient,
        *,
        base_url: str,
        api_key: str,
        lookback_days: int = 7,
    ) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.lookback_days = max(1, int(lookback_days))

    async def _fetch_one(
        self,
        name: str,
        path: str,
        params: dict[str, Any],
    ) -> tuple[str, Any, Exception | None]:
        try:
            data = await self.http.get_json(
                f"{self.base_url}{path}",
                params=params,
            )
            return name, data, None
        except Exception as exc:
            return name, None, exc

    async def fetch_events(self) -> DonkiEvents:
        now = now_utc()
        end = now.date()
        start = end - timedelta(days=self.lookback_days)
        params = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "api_key": self.api_key,
        }
        started = time.perf_counter()
        results = await asyncio.gather(
            *(self._fetch_one(name, path, params) for name, path in self.ENDPOINTS.items())
        )
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)

        payloads: dict[str, Any] = {}
        warnings: list[str] = []
        for name, data, exc in results:
            if exc is not None:
                warnings.append(f"{name}: {type(exc).__name__}: {exc}")
            else:
                payloads[name] = data
        if not payloads:
            raise UpstreamBadData(
                "DONKI 所有上游端点均失败",
                source=self.id,
                details={"warnings": warnings},
            )

        alerts: list[SpaceWeatherAlert] = []
        alerts.extend(self._parse_cme(payloads.get("CME") or []))
        alerts.extend(self._parse_notifications(payloads.get("notifications") or []))
        alerts.extend(self._parse_gst(payloads.get("GST") or []))

        deduped: dict[tuple[Any, ...], SpaceWeatherAlert] = {}
        for alert in alerts:
            key = (
                alert.product_id,
                alert.issued_at,
                alert.summary,
            )
            deduped[key] = alert
        ordered = sorted(
            deduped.values(),
            key=lambda alert: alert.issued_at or now,
            reverse=True,
        )
        return DonkiEvents(
            alerts=ordered[:20],
            warnings=warnings,
            latency_ms=latency_ms,
            fetched_at=now,
        )

    async def fetch_current(self) -> SpaceWeatherNow:
        events = await self.fetch_events()
        observed_at = max(
            (alert.issued_at for alert in events.alerts if alert.issued_at is not None),
            default=events.fetched_at or now_utc(),
        )
        return SpaceWeatherNow(
            observed_at=observed_at,
            fetched_at=events.fetched_at or now_utc(),
            alerts=events.alerts,
            source=SourceInfo(
                id=self.id,
                model_name="nasa_donki",
                status="ok",
                latency_ms=events.latency_ms,
                fetched_at=events.fetched_at,
            ),
            warnings=events.warnings,
        )

    @staticmethod
    def _parse_cme(rows: Any) -> list[SpaceWeatherAlert]:
        if not isinstance(rows, list):
            return []
        alerts = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            analyses = row.get("cmeAnalyses") or []
            speed = None
            if isinstance(analyses, list):
                most_accurate = next(
                    (
                        item for item in analyses
                        if isinstance(item, dict) and item.get("isMostAccurate")
                    ),
                    None,
                )
                candidates = [most_accurate] if most_accurate else [
                    item for item in analyses if isinstance(item, dict)
                ]
                speeds = [
                    safe_float(item.get("speed"))
                    for item in candidates
                    if safe_float(item.get("speed")) is not None
                ]
                if speeds:
                    speed = max(speeds)
            start = parse_utc(row.get("startTime"))
            source_location = row.get("sourceLocation")
            activity = row.get("activityID") or f"CME-{start or 'unknown'}"
            linked = row.get("linkedEvents") or []
            summary = f"CME {activity}"
            if source_location:
                summary += f" 源区 {source_location}"
            if speed is not None:
                summary += f" 速度 {speed:.0f} km/s"
            if isinstance(linked, list) and linked:
                summary += f"，关联事件 {len(linked)}"
            note = row.get("note")
            alerts.append(
                SpaceWeatherAlert(
                    product_id=str(activity),
                    issued_at=start,
                    severity="info",
                    summary=summary[:300],
                    message=str(note)[:4000] if note else None,
                )
            )
        return alerts

    @staticmethod
    def _parse_notifications(rows: Any) -> list[SpaceWeatherAlert]:
        if not isinstance(rows, list):
            return []
        alerts = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            body = str(row.get("messageBody") or "")
            lines = [line.strip() for line in body.splitlines() if line.strip()]
            summary = (lines[0] if lines else row.get("messageType")) or "DONKI 通知"
            alerts.append(
                SpaceWeatherAlert(
                    product_id=str(row.get("messageID") or "DONKI-notification"),
                    issued_at=parse_utc(row.get("messageIssueTime")),
                    severity=severity_from_message(body),
                    summary=str(summary)[:300],
                    message=body[:4000] if body else None,
                )
            )
        return alerts

    @staticmethod
    def _parse_gst(rows: Any) -> list[SpaceWeatherAlert]:
        if not isinstance(rows, list):
            return []
        alerts = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            kp_values = []
            for item in row.get("allKpIndex") or []:
                if not isinstance(item, dict):
                    continue
                value = safe_float(item.get("kpIndex"))
                if value is not None:
                    kp_values.append(value)
            max_kp = max(kp_values) if kp_values else None
            if max_kp is None:
                severity = "info"
            elif max_kp >= 7:
                severity = "severe"
            elif max_kp >= 5:
                severity = "warning"
            elif max_kp >= 4:
                severity = "watch"
            else:
                severity = "info"
            summary = f"GST {row.get('gstID') or '地磁暴事件'}"
            if max_kp is not None:
                summary += f" 最大 Kp {max_kp:g}"
            alerts.append(
                SpaceWeatherAlert(
                    product_id=str(row.get("gstID") or "DONKI-GST"),
                    issued_at=parse_utc(row.get("startTime")),
                    severity=severity,
                    summary=summary[:300],
                    message=None,
                )
            )
        return alerts

    async def aclose(self) -> None:
        await self.http.aclose()
