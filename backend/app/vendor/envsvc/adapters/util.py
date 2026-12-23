"""适配器共用的小工具。"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Iterable

from ..domain.types import parse_utc


def safe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def nearest_value(
    times: Iterable[str],
    values: Iterable[Any],
    target: datetime,
) -> float | None:
    """在 hourly/minutely 序列里找离 target 最近的非空值。"""
    best: float | None = None
    best_diff: float | None = None
    for raw_time, raw_value in zip(times, values):
        value = safe_float(raw_value)
        if value is None:
            continue
        try:
            dt = parse_utc(raw_time)
        except ValueError:
            continue
        if dt is None:
            continue
        diff = abs((dt - target).total_seconds())
        if best_diff is None or diff < best_diff:
            best = value
            best_diff = diff
    return best


def latest_record(
    rows: Iterable[dict[str, Any]],
    *,
    time_key: str = "time_tag",
    energy: str | None = None,
) -> dict[str, Any] | None:
    candidates: list[tuple[datetime, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if energy is not None and row.get("energy") != energy:
            continue
        try:
            dt = parse_utc(row.get(time_key))
        except ValueError:
            continue
        if dt is not None:
            candidates.append((dt, row))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


def classify_xray(flux: float | None) -> str | None:
    """NOAA GOES X-ray class: A/B/C/M/X。"""
    if flux is None or flux <= 0:
        return None
    if flux >= 1e-4:
        return f"X{flux / 1e-4:.1f}"
    if flux >= 1e-5:
        return f"M{flux / 1e-5:.1f}"
    if flux >= 1e-6:
        return f"C{flux / 1e-6:.1f}"
    if flux >= 1e-7:
        return f"B{flux / 1e-7:.1f}"
    return f"A{flux / 1e-8:.1f}"


def severity_from_message(message: str) -> str:
    text = (message or "").upper()
    if "SEVERE" in text:
        return "severe"
    if "WARNING" in text or "ALERT" in text:
        return "warning"
    if "WATCH" in text:
        return "watch"
    return "info"


def weather_code_type(code: int | None) -> str | None:
    if code is None:
        return None
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code == 85 or code == 86:
        return "snow"
    if 95 <= code <= 99:
        return "thunderstorm"
    if 45 <= code <= 48:
        return "fog"
    return None
