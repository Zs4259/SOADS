"""对外单位定义。API 文档和 /meta 同时暴露这份表。"""
from __future__ import annotations

UNITS: dict[str, str] = {
    # 时间
    "observed_at": "UTC ISO-8601",
    "fetched_at": "UTC ISO-8601",
    "valid_at": "UTC ISO-8601",
    "issued_at": "UTC ISO-8601",
    # 位置与气象
    "lat": "deg",
    "lon": "deg",
    "precip_rate_mm_h": "mm/h",
    "precip_probability_pct": "%",
    "wind_speed_ms": "m/s",
    "wind_gust_ms": "m/s",
    "wind_dir_deg": "deg (meteorological, from)",
    "temperature_c": "degC",
    "humidity_pct": "%",
    "pressure_hpa": "hPa",
    "freezing_level_m_asl": "m above sea level",
    "cloud_cover_pct": "%",
    "visibility_m": "m",
    # 空间天气
    "proton_flux_gt10mev_pfu": "pfu (particles/cm2/s/sr)",
    "proton_flux_gt100mev_pfu": "pfu (particles/cm2/s/sr)",
    "electron_flux_gt2mev_pfu": "pfu (particles/cm2/s/sr)",
    "kp": "Kp index (0-9)",
    "dst_nt": "nT",
    "xray_flux_wm2": "W/m2 (0.1-0.8 nm)",
    "solar_wind_speed_kms": "km/s",
    "bz_nt": "nT",
}
