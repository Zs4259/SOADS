"""对外展示/CSV 的数值精度统一。

适配器内部保留原始浮点；CSV 和页面只展示有意义的精度，避免单位换算后的
2.5944444444444446 这类尾差。
"""
from __future__ import annotations

from typing import Any

FIELD_DIGITS = {
    "lat": 4,
    "lon": 4,
    "latency_ms": 1,
    "precip_rate_mm_h": 2,
    "precip_probability_pct": 0,
    "wind_speed_ms": 2,
    "wind_gust_ms": 2,
    "wind_dir_deg": 1,
    "temperature_c": 2,
    "humidity_pct": 1,
    "pressure_hpa": 2,
    "freezing_level_m_asl": 0,
    "cloud_cover_pct": 1,
    "visibility_m": 0,
    "weather_code": 0,
    "kp": 2,
    "dst_nt": 1,
    "proton_flux_gt10mev_pfu": 3,
    "electron_flux_gt2mev_pfu": 1,
    "solar_wind_speed_kms": 1,
    "bz_nt": 2,
    "distance_km": 3,
}


def round_field(key: str, value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        digits = FIELD_DIGITS.get(key, 3)
        try:
            return round(float(value), digits)
        except (TypeError, ValueError):
            return value
    return value


def round_payload(value: Any, key: str | None = None) -> Any:
    """递归清理 payload_json，字段名决定精度；未知浮点统一 3 位。"""
    if isinstance(value, dict):
        return {
            str(item_key): round_payload(item, str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, list):
        return [round_payload(item, key) for item in value]
    if isinstance(value, float):
        return round(value, FIELD_DIGITS.get(key or "", 3))
    return value


def round_mapping(mapping: dict[str, Any]) -> dict[str, Any]:
    return {key: round_field(key, value) for key, value in mapping.items()}
