"""Open-Meteo 逐小时预报（支持 24~72 小时及以上）。

底座内嵌的 envsvc Open-Meteo 适配器固定 ``forecast_days=2``，最多只能取约
48 小时；按底座规格，72 小时趋势需要的更长预报由气象模块自己的取数链路补齐。
"""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import httpx

from app.core.timeutil import to_utc_z
from app.vendor.envsvc.adapters.util import safe_float
from app.vendor.envsvc.domain.types import parse_utc

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
UA = "soads-weather/0.1 (satellite operations prototype)"
HOURLY_FIELDS = (
    "precipitation,wind_speed_10m,wind_gusts_10m,"
    "wind_direction_10m,temperature_2m,freezing_level_height,"
    "precipitation_probability"
)


def _fetch_point(point: dict[str, Any], now: datetime, horizon_hours: int, timeout_s: float) -> dict[str, Any]:
    days = min(16, max(2, math.ceil((now.hour + now.minute / 60 + horizon_hours) / 24) + 1))
    params = {
        "latitude": round(float(point["lat"]), 4),
        "longitude": round(float(point["lon"]), 4),
        "timezone": "UTC",
        "wind_speed_unit": "ms",
        "precipitation_unit": "mm",
        "temperature_unit": "celsius",
        "hourly": HOURLY_FIELDS,
        "forecast_days": days,
    }
    last_error: Exception | None = None
    data: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            with httpx.Client(
                timeout=timeout_s,
                follow_redirects=True,
                headers={"User-Agent": UA},
                trust_env=False,
            ) as client:
                response = client.get(OPEN_METEO_URL, params=params)
            if response.status_code != 200:
                raise RuntimeError(f"HTTP {response.status_code}")
            payload = response.json()
            if isinstance(payload, dict):
                data = payload
                break
            raise RuntimeError("响应不是 JSON 对象")
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(0.3)
    if data is None:
        raise RuntimeError(type(last_error).__name__ if last_error else "Open-Meteo 请求失败")

    hourly = data.get("hourly") if isinstance(data, dict) else None
    if not isinstance(hourly, dict) or not hourly.get("time"):
        raise RuntimeError("Open-Meteo 响应缺少 hourly 段")

    times = hourly.get("time") or []
    precip = hourly.get("precipitation") or []
    wind = hourly.get("wind_speed_10m") or []
    gust = hourly.get("wind_gusts_10m") or []
    temp = hourly.get("temperature_2m") or []
    freezing = hourly.get("freezing_level_height") or []
    prob = hourly.get("precipitation_probability") or []

    start = now - timedelta(minutes=1)
    end = now + timedelta(minutes=horizon_hours * 60)
    points: list[dict[str, Any]] = []
    for index, raw_time in enumerate(times):
        valid_at = parse_utc(raw_time)
        if valid_at is None or valid_at < start or valid_at > end:
            continue
        points.append(
            {
                "valid_at": to_utc_z(valid_at),
                "precip_rate_mm_h": safe_float(precip[index]) if index < len(precip) else None,
                "precip_probability_pct": safe_float(prob[index]) if index < len(prob) else None,
                "wind_speed_ms": safe_float(wind[index]) if index < len(wind) else None,
                "wind_gust_ms": safe_float(gust[index]) if index < len(gust) else None,
                "temperature_c": safe_float(temp[index]) if index < len(temp) else None,
                "freezing_level_m_asl": safe_float(freezing[index]) if index < len(freezing) else None,
            }
        )
    if not points:
        raise RuntimeError("Open-Meteo 预报时间窗内没有可用历元")
    return {
        "issued_at": to_utc_z(now),
        "fetched_at": to_utc_z(now),
        "step_minutes": 60,
        "source": {"id": "open_meteo", "model_name": "best_match", "status": "ok"},
        "points": points,
    }


def fetch_hourly_forecasts(
    points: list[dict[str, Any]],
    *,
    now: datetime,
    horizon_hours: int,
    timeout_s: float = 15.0,
) -> tuple[list[dict[str, Any] | None], list[str | None]]:
    """按站点并发抓取预报；返回 (预报列表, 错误列表)，与传入站点顺序对齐。"""
    if not points:
        return [], []
    with ThreadPoolExecutor(max_workers=min(6, len(points)), thread_name_prefix="weather-fc") as pool:
        futures = [
            pool.submit(_fetch_point, point, now, horizon_hours, timeout_s) for point in points
        ]
        forecasts: list[dict[str, Any] | None] = []
        errors: list[str | None] = []
        for future in futures:
            try:
                forecasts.append(future.result())
                errors.append(None)
            except Exception as exc:  # noqa: BLE001 - 单站失败交给调用方记警告
                forecasts.append(None)
                errors.append(type(exc).__name__)
        return forecasts, errors
