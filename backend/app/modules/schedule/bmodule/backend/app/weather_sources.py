from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from typing import Any

import httpx

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
MET_NORWAY_URL = (
    "https://api.met.no/weatherapi/locationforecast/2.0/complete"
)
DEFAULT_MET_USER_AGENT = (
    "SatOps-weather-collector/0.1 (contact: satops@example.invalid)"
)


class WeatherSourceError(RuntimeError):
    """A weather provider could not be reached or returned invalid data."""


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def format_utc(value: datetime) -> str:
    value = value.astimezone(UTC).replace(microsecond=0)
    return value.isoformat().replace("+00:00", "Z")


def met_user_agent() -> str:
    return os.getenv("SATMODB_MET_USER_AGENT", DEFAULT_MET_USER_AGENT)


def _float_at(values: dict[str, list[Any]], key: str, index: int) -> float | None:
    series = values.get(key)
    if not isinstance(series, list) or index >= len(series):
        return None
    value = series[index]
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coverage(records: list[dict[str, Any]], fields: list[str]) -> dict[str, int]:
    coverage = {"records": len(records)}
    for field in fields:
        coverage[field] = sum(
            1 for record in records if record.get(field) is not None
        )
    return coverage


def _get_json(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, Any],
    headers: dict[str, str] | None = None,
    retries: int = 3,
) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            response = client.get(url, params=params, headers=headers)
            if response.status_code in {429, 500, 502, 503, 504}:
                last_error = WeatherSourceError(
                    f"{url} 返回 HTTP {response.status_code}"
                )
                if attempt + 1 < retries:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise last_error
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(1.0 * (attempt + 1))
                continue
    raise WeatherSourceError(f"天气接口请求失败：{url}：{last_error}") from last_error


def fetch_open_meteo(
    client: httpx.Client,
    latitude: float,
    longitude: float,
    start: datetime,
    end: datetime,
    retries: int = 3,
) -> dict[str, Any]:
    start_date = start.astimezone(UTC).date().isoformat()
    end_date = end.astimezone(UTC).date().isoformat()
    return _get_json(
        client,
        OPEN_METEO_URL,
        retries=retries,
        params={
            "latitude": latitude,
            "longitude": longitude,
            "hourly": "precipitation,rain,showers,wind_speed_10m,wind_gusts_10m",
            "start_date": start_date,
            "end_date": end_date,
            "timezone": "UTC",
            "wind_speed_unit": "ms",
        },
        headers={"User-Agent": "SatOps-weather-collector/0.1"},
    )


def fetch_met_norway(
    client: httpx.Client,
    latitude: float,
    longitude: float,
    retries: int = 3,
) -> dict[str, Any]:
    return _get_json(
        client,
        MET_NORWAY_URL,
        retries=retries,
        params={"lat": latitude, "lon": longitude},
        headers={"User-Agent": met_user_agent(), "Accept": "application/json"},
    )


def normalize_open_meteo(
    payload: dict[str, Any],
    start: datetime,
    end: datetime,
    fetched_at: str | None = None,
) -> dict[str, Any]:
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") if isinstance(hourly, dict) else []
    if not isinstance(times, list):
        times = []
    records: list[dict[str, Any]] = []
    for index, raw_time in enumerate(times):
        timestamp = parse_utc(str(raw_time))
        if not start <= timestamp < end:
            continue
        precipitation = _float_at(hourly, "precipitation", index)
        records.append(
            {
                "time_utc": format_utc(timestamp),
                "period_hours": 1,
                "precipitation_mm": precipitation,
                "precipitation_mm_h": precipitation,
                "rain_mm": _float_at(hourly, "rain", index),
                "showers_mm": _float_at(hourly, "showers", index),
                "wind_speed_ms": _float_at(hourly, "wind_speed_10m", index),
                "wind_gust_ms": _float_at(hourly, "wind_gusts_10m", index),
            }
        )
    return {
        "provider": "open-meteo",
        "fetched_at_utc": fetched_at or format_utc(datetime.now(UTC)),
        "source_updated_at_utc": None,
        "latitude": payload.get("latitude"),
        "longitude": payload.get("longitude"),
        "elevation_m": payload.get("elevation"),
        "records": records,
        "coverage": _coverage(
            records,
            [
                "precipitation_mm",
                "rain_mm",
                "wind_speed_ms",
                "wind_gust_ms",
            ],
        ),
    }


def normalize_met_norway(
    payload: dict[str, Any],
    start: datetime,
    end: datetime,
    fetched_at: str | None = None,
) -> dict[str, Any]:
    properties = payload.get("properties") or {}
    meta = properties.get("meta") or {}
    timeseries = properties.get("timeseries") or []
    records: list[dict[str, Any]] = []
    for item in timeseries:
        if not isinstance(item, dict) or not item.get("time"):
            continue
        timestamp = parse_utc(str(item["time"]))
        if not start <= timestamp < end:
            continue
        data = item.get("data") or {}
        instant = (data.get("instant") or {}).get("details") or {}
        next_one = data.get("next_1_hours") or {}
        next_six = data.get("next_6_hours") or {}
        detail_source = next_one if next_one else next_six
        period_hours = 1 if next_one else (6 if next_six else None)
        details = detail_source.get("details") or {}
        precipitation = details.get("precipitation_amount")
        precipitation_mm = (
            float(precipitation) if precipitation is not None else None
        )
        records.append(
            {
                "time_utc": format_utc(timestamp),
                "period_hours": period_hours,
                "precipitation_mm": precipitation_mm,
                "precipitation_mm_h": (
                    round(precipitation_mm / period_hours, 6)
                    if precipitation_mm is not None and period_hours
                    else None
                ),
                "rain_mm": None,
                "wind_speed_ms": instant.get("wind_speed"),
                "wind_gust_ms": instant.get("wind_speed_of_gust"),
                "wind_direction_deg": instant.get("wind_from_direction"),
                "weather_symbol_code": (
                    (detail_source.get("summary") or {}).get("symbol_code")
                ),
            }
        )
    has_gust = any(record.get("wind_gust_ms") is not None for record in records)
    notes: list[str] = []
    if not has_gust:
        notes.append(
            "MET Norway Locationforecast 仅在北欧区域发布 wind_speed_of_gust；"
            "本次站点返回为 null。"
        )
    coordinates = (
        (payload.get("geometry") or {}).get("coordinates") or []
    )
    latitude = coordinates[1] if len(coordinates) > 1 else None
    longitude = coordinates[0] if len(coordinates) > 0 else None
    elevation = coordinates[2] if len(coordinates) > 2 else None
    return {
        "provider": "met-norway",
        "fetched_at_utc": fetched_at or format_utc(datetime.now(UTC)),
        "source_updated_at_utc": meta.get("updated_at"),
        "latitude": latitude,
        "longitude": longitude,
        "elevation_m": elevation,
        "records": records,
        "coverage": _coverage(
            records,
            ["precipitation_mm", "wind_speed_ms", "wind_gust_ms"],
        ),
        "notes": notes,
    }
