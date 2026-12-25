"""NOAA SWPC 适配器：质子/电子/Kp/Dst/X 射线/告警。"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Any

from ..domain.errors import UpstreamBadData
from ..domain.models import SourceInfo, SpaceWeatherAlert, SpaceWeatherNow
from ..domain.types import now_utc, parse_utc
from .http import JsonHttpClient
from .util import classify_xray, latest_record, safe_float, severity_from_message


class SwpcAdapter:
    id = "swpc"
    capabilities = {
        "space_current",
        "proton",
        "electron",
        "kp",
        "dst",
        "xray",
        "alerts",
        "solar_wind",
        "imf",
    }

    ENDPOINTS = {
        "protons": "/json/goes/primary/integral-protons-1-day.json",
        "electrons": "/json/goes/primary/integral-electrons-1-day.json",
        "xrays": "/json/goes/primary/xrays-1-day.json",
        "kp": "/products/noaa-planetary-k-index.json",
        "dst": "/products/kyoto-dst.json",
        "alerts": "/products/alerts.json",
        "rtsw_wind": "/json/rtsw/rtsw_wind_1m.json",
        "rtsw_mag": "/json/rtsw/rtsw_mag_1m.json",
    }

    def __init__(
        self,
        http: JsonHttpClient,
        *,
        base_url: str,
        alert_max_age_s: float = 86400.0,
    ) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.alert_max_age_s = float(alert_max_age_s)

    async def _fetch_one(
        self,
        name: str,
        path: str,
    ) -> tuple[str, Any, Exception | None]:
        try:
            data = await self.http.get_json(f"{self.base_url}{path}")
            return name, data, None
        except Exception as exc:  # 单点失败不影响其它分量
            return name, None, exc

    async def fetch_current(self) -> SpaceWeatherNow:
        now = now_utc()
        started = time.perf_counter()
        results = await asyncio.gather(
            *(
                self._fetch_one(name, path)
                for name, path in self.ENDPOINTS.items()
            )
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
                "SWPC 所有上游端点均失败",
                source=self.id,
                details={"warnings": warnings},
            )

        observed_times = []

        proton = payloads.get("protons") or []
        latest_10 = latest_record(proton, energy=">=10 MeV")
        latest_100 = latest_record(proton, energy=">=100 MeV")
        proton_10 = safe_float(latest_10.get("flux")) if latest_10 else None
        proton_100 = safe_float(latest_100.get("flux")) if latest_100 else None
        for record in (latest_10, latest_100):
            if record:
                observed_times.append(parse_utc(record.get("time_tag")))

        electron = payloads.get("electrons") or []
        latest_e = latest_record(electron, energy=">=2 MeV")
        electron_flux = safe_float(latest_e.get("flux")) if latest_e else None
        if latest_e:
            observed_times.append(parse_utc(latest_e.get("time_tag")))

        xray = payloads.get("xrays") or []
        latest_x = latest_record(xray, energy="0.1-0.8nm")
        xray_flux = safe_float(latest_x.get("flux")) if latest_x else None
        if latest_x:
            observed_times.append(parse_utc(latest_x.get("time_tag")))

        kp_rows = payloads.get("kp") or []
        latest_kp = latest_record(kp_rows) if isinstance(kp_rows, list) else None
        kp_value = safe_float(latest_kp.get("Kp")) if latest_kp else None
        kp_time = parse_utc(latest_kp.get("time_tag")) if latest_kp else None
        if kp_time:
            observed_times.append(kp_time)

        dst_rows = payloads.get("dst") or []
        latest_dst = latest_record(dst_rows) if isinstance(dst_rows, list) else None
        dst_value = safe_float(latest_dst.get("dst")) if latest_dst else None
        dst_time = parse_utc(latest_dst.get("time_tag")) if latest_dst else None
        if dst_time:
            observed_times.append(dst_time)

        alerts = self._parse_alerts(
            payloads.get("alerts") or [],
            max_age_s=self.alert_max_age_s,
        )

        wind_rows = payloads.get("rtsw_wind") or []
        latest_wind = latest_record(wind_rows) if isinstance(wind_rows, list) else None
        solar_wind = (
            safe_float(latest_wind.get("proton_speed")) if latest_wind else None
        )
        solar_wind_density = (
            safe_float(latest_wind.get("proton_density")) if latest_wind else None
        )
        wind_time = (
            parse_utc(latest_wind.get("time_tag")) if latest_wind else None
        )
        if wind_time:
            observed_times.append(wind_time)
            if (now - wind_time).total_seconds() > 3 * 3600:
                warnings.append(
                    f"solar_wind: 最新样本 {wind_time.isoformat()} 已超过 3 h"
                )

        mag_rows = payloads.get("rtsw_mag") or []
        latest_mag = latest_record(mag_rows) if isinstance(mag_rows, list) else None
        bz = safe_float(latest_mag.get("bz_gsm")) if latest_mag else None
        imf_bt = safe_float(latest_mag.get("bt")) if latest_mag else None
        mag_time = parse_utc(latest_mag.get("time_tag")) if latest_mag else None
        if mag_time:
            observed_times.append(mag_time)
            if (now - mag_time).total_seconds() > 3 * 3600:
                warnings.append(
                    f"imf_bz: 最新样本 {mag_time.isoformat()} 已超过 3 h"
                )

        observed_at = max((t for t in observed_times if t is not None), default=now)

        return SpaceWeatherNow(
            observed_at=observed_at,
            fetched_at=now,
            proton_flux_gt10mev_pfu=proton_10,
            proton_flux_gt100mev_pfu=proton_100,
            electron_flux_gt2mev_pfu=electron_flux,
            kp=kp_value,
            kp_observed_at=kp_time,
            dst_nt=dst_value,
            dst_observed_at=dst_time,
            xray_flux_wm2=xray_flux,
            xray_class=classify_xray(xray_flux),
            solar_wind_speed_kms=solar_wind,
            solar_wind_density_pcm3=solar_wind_density,
            bz_nt=bz,
            imf_bt_nt=imf_bt,
            alerts=alerts,
            source=SourceInfo(
                id=self.id,
                model_name="noaa_swpc",
                status="ok",
                latency_ms=latency_ms,
                fetched_at=now,
            ),
            warnings=warnings,
        )

    @staticmethod
    def _parse_alerts(
        rows: Any,
        *,
        max_age_s: float = 86400.0,
    ) -> list[SpaceWeatherAlert]:
        if not isinstance(rows, list):
            return []
        now = now_utc()
        parsed: list[tuple[Any, SpaceWeatherAlert]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            message = str(row.get("message") or "")
            issued = parse_utc(row.get("issue_datetime"))
            valid_until = _parse_valid_until(message)
            # 已经过期的告警不再对外返回，避免拿前一天的通知当实时状态
            if valid_until is not None:
                if valid_until < now:
                    continue
            else:
                # 没有有效期字段的 ALERT/WATCH 是时点通知，只保留最近 max_age_s
                if issued is None:
                    continue
                if (now - issued).total_seconds() > max_age_s:
                    continue
            summary = _alert_summary(message, row.get("product_id"))
            alert = SpaceWeatherAlert(
                product_id=row.get("product_id"),
                issued_at=issued,
                valid_until=valid_until,
                severity=severity_from_message(message),
                summary=summary,
                message=message[:4000] if message else None,
            )
            parsed.append((issued, alert))
        parsed.sort(
            key=lambda item: item[0] or now_utc(),
            reverse=True,
        )
        return [alert for _, alert in parsed[:5]]

    async def aclose(self) -> None:
        await self.http.aclose()


def _alert_summary(message: str, product_id: Any) -> str:
    lines = [
        line.strip()
        for line in (message or "").replace("\r", "").split("\n")
        if line.strip()
    ]
    for line in lines:
        upper = line.upper()
        if any(key in upper for key in ("ALERT", "WARNING", "WATCH", "SUMMARY")):
            return line[:300]
    if lines:
        return lines[0][:300]
    return str(product_id or "SWPC alert")


_MONTHS = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}

_VALID_UNTIL_RE = re.compile(
    r"(?:Now Valid Until|Valid To|Valid Until):\s*"
    r"(\d{4})\s+([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2})(\d{2})\s*UTC",
    re.IGNORECASE,
)


def _parse_valid_until(message: str) -> datetime | None:
    match = _VALID_UNTIL_RE.search(message or "")
    if not match:
        return None
    year, month_name, day, hour, minute = match.groups()
    month = _MONTHS.get(month_name.upper())
    if month is None:
        return None
    try:
        return datetime(
            int(year),
            month,
            int(day),
            int(hour),
            int(minute),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None
