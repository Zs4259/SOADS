"""weather 模块确定性演示数据（仅 demo_mode 使用，标注“示例数据”）。

数值均为示例，非真实观测或预报；时间相对 ctx.now_utc（演示基准 2026-12-21T01:00:00Z）按小时生成。
"""

from __future__ import annotations

from datetime import datetime, timedelta

FORECAST_HOURS = 24
RAIN_FADE_HOURS = 6

# station_id -> 示例实况 + 24h 预报峰值/出现小时 + 雨衰峰值 dB
STATION_DEMO: dict[str, dict] = {
    "ST-KSH": {
        "rain": 0.0, "gust": 5.8, "wind": 3.1, "temp": -2.4, "type": None,
        "fc_rain_peak": 0.6, "fc_rain_hour": 8, "fc_gust_peak": 7.4, "fc_gust_hour": 9, "fade_peak": 0.4,
    },
    "ST-HS": {
        "rain": 1.6, "gust": 8.4, "wind": 4.6, "temp": 7.8, "type": "rain",
        "fc_rain_peak": 2.2, "fc_rain_hour": 5, "fc_gust_peak": 9.8, "fc_gust_hour": 5, "fade_peak": 1.8,
    },
    "ST-JMS": {
        "rain": 3.8, "gust": 12.6, "wind": 7.2, "temp": -6.1, "type": "snow",
        "fc_rain_peak": 6.4, "fc_rain_hour": 6, "fc_gust_peak": 14.2, "fc_gust_hour": 7, "fade_peak": 3.6,
    },
    "ST-HN": {
        "rain": 26.0, "gust": 18.6, "wind": 11.4, "temp": 21.0, "type": "rain",
        "fc_rain_peak": 31.5, "fc_rain_hour": 3, "fc_gust_peak": 21.4, "fc_gust_hour": 3, "fade_peak": 8.9,
    },
}
DEFAULT_DEMO = {
    "rain": 0.8, "gust": 6.5, "wind": 3.5, "temp": 15.0, "type": None,
    "fc_rain_peak": 1.2, "fc_rain_hour": 6, "fc_gust_peak": 8.0, "fc_gust_hour": 8, "fade_peak": 1.1,
}

# 模块 B（schedule）的站点 ID 与底座示例站点 ID 的映射。
STATION_ALIASES = {
    "st-ksh": "ST-KSH",
    "st-hs": "ST-HS",
    "st-jms": "ST-JMS",
    "st-hn": "ST-HN",
}


def station_profile(station_id: str) -> dict:
    key = STATION_ALIASES.get(station_id, station_id)
    return STATION_DEMO.get(key, DEFAULT_DEMO)


def _curve(base: float, peak: float, peak_hour: int, hour: int, span: int = 6) -> float:
    if hour == peak_hour:
        return round(peak, 2)
    factor = max(0.0, 1.0 - abs(hour - peak_hour) / span)
    return round(max(0.0, base + (peak - base) * factor), 2)


def demo_current(station_id: str, t0: datetime) -> dict:
    p = station_profile(station_id)
    return {
        "observed_at": t0,
        "fetched_at": t0,
        "precip_rate_mm_h": p["rain"],
        "precip_type": p["type"],
        "wind_speed_ms": p["wind"],
        "wind_gust_ms": p["gust"],
        "wind_dir_deg": 120.0,
        "temperature_c": p["temp"],
        "humidity_pct": 78.0,
        "pressure_hpa": 1008.0,
        "freezing_level_m_asl": 4200.0,
        "cloud_cover_pct": 70.0,
        "visibility_m": None,
        "source": "示例数据",
        "field_sources": {},
    }


def demo_forecast(station_id: str, t0: datetime, hours: int = FORECAST_HOURS) -> dict:
    p = station_profile(station_id)
    points = []
    for h in range(1, hours + 1):
        points.append(
            {
                "valid_at": t0 + timedelta(hours=h),
                "precip_rate_mm_h": _curve(p["rain"], p["fc_rain_peak"], p["fc_rain_hour"], h),
                "precip_probability_pct": min(100.0, 20.0 + 12.0 * h) if p["fc_rain_peak"] >= 2.5 else 8.0,
                "wind_speed_ms": round(p["wind"] * 1.1, 2),
                "wind_gust_ms": _curve(p["gust"], p["fc_gust_peak"], p["fc_gust_hour"], h),
                "temperature_c": p["temp"],
                "freezing_level_m_asl": 4200.0,
            }
        )
    return {
        "issued_at": t0,
        "fetched_at": t0,
        "step_minutes": 60,
        "source": "示例数据",
        "points": points,
    }


def demo_rain_fade(station_id: str, t0: datetime, hours: int = RAIN_FADE_HOURS) -> list[dict]:
    """短临 Ka 雨衰示例序列（30 GHz，dB）；第 3 小时达峰。"""
    p = station_profile(station_id)
    out = []
    for h in range(1, hours + 1):
        out.append(
            {
                "valid_at": t0 + timedelta(hours=h - 1),
                "attenuation_db_30ghz": _curve(p["fade_peak"] * 0.2, p["fade_peak"], 3, h, span=4),
            }
        )
    return out
