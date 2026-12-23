"""Ka 频段雨衰估算（简化 ITU-R P.838/P.618）。

这不是业务认证模型：用当前降水率瞬时替代 P.618 的 R0.01，雨顶高度
默认取数值模式的 0°C 层。目的是把“降水率”转成可比较的 dB 量级，
真值标定后仍需替换为本地雨强统计和实测雨顶。
"""
from __future__ import annotations

import math
from typing import Any

from ..domain.models import RainAttenuation, RainBandAttenuation

# ITU-R P.838-3 Table 5: frequency -> (k_H, alpha_H, k_V, alpha_V)
BAND_COEFFICIENTS: dict[float, tuple[float, float, float, float]] = {
    20.0: (0.09164, 1.0568, 0.09611, 0.9847),
    30.0: (0.2403, 0.9485, 0.2291, 0.9129),
}

MODEL_NAME = "ITU-R P.838/P.618 simplified (instantaneous R)"
DEFAULT_RAIN_HEIGHT_M = 5000.0


def supported_frequencies() -> list[float]:
    return sorted(BAND_COEFFICIENTS)


def _coefficients(
    frequency_ghz: float,
    polarization: str,
) -> tuple[float, float]:
    try:
        k_h, alpha_h, k_v, alpha_v = BAND_COEFFICIENTS[float(frequency_ghz)]
    except KeyError as exc:
        raise ValueError(
            f"暂只支持 {supported_frequencies()} GHz，收到 {frequency_ghz}"
        ) from exc
    if polarization == "horizontal":
        return k_h, alpha_h
    if polarization == "vertical":
        return k_v, alpha_v
    # 圆极化：P.838 的线性极化公式在 tau=45° 时 cos(2τ)=0
    k = (k_h + k_v) / 2.0
    alpha = (k_h * alpha_h + k_v * alpha_v) / (2.0 * k)
    return k, alpha


def _band_attenuation(
    *,
    rain_rate_mm_h: float,
    frequency_ghz: float,
    elevation_deg: float,
    polarization: str,
    station_altitude_m_asl: float,
    rain_height_m_asl: float,
    latitude: float,
) -> RainBandAttenuation:
    k, alpha = _coefficients(frequency_ghz, polarization)
    gamma = k * (max(0.0, rain_rate_mm_h) ** alpha)
    if gamma <= 0.0:
        return RainBandAttenuation(
            frequency_ghz=frequency_ghz,
            specific_attenuation_db_km=0.0,
            path_length_km=0.0,
            effective_path_km=0.0,
            attenuation_db=0.0,
        )

    theta = math.radians(max(5.0, min(90.0, elevation_deg)))
    h_r = rain_height_m_asl / 1000.0
    h_s = station_altitude_m_asl / 1000.0
    if h_r <= h_s:
        return RainBandAttenuation(
            frequency_ghz=frequency_ghz,
            specific_attenuation_db_km=round(gamma, 4),
            path_length_km=0.0,
            effective_path_km=0.0,
            attenuation_db=0.0,
        )

    # P.618: 斜路径及其水平投影（θ >= 5°）
    slant_km = (h_r - h_s) / math.sin(theta)
    horizontal_km = slant_km * math.cos(theta)

    # 用当前雨强瞬时替代 R0.01，保持公式形式；这是工程近似。
    denominator = (
        1.0
        + 0.78 * math.sqrt(max(0.0, horizontal_km * gamma / frequency_ghz))
        - 0.38 * (1.0 - math.exp(-2.0 * horizontal_km))
    )
    r = 1.0 / max(0.05, denominator)
    r = max(0.02, min(1.0, r))

    zeta = math.degrees(
        math.atan2(h_r - h_s, max(1e-9, horizontal_km * r))
    )
    if zeta > elevation_deg:
        path_km = horizontal_km * r / max(0.05, math.cos(theta))
    else:
        path_km = slant_km

    chi = 36.0 - abs(latitude) if abs(latitude) < 36.0 else 0.0
    vertical_term = (
        31.0
        * (1.0 - math.exp(-elevation_deg / (1.0 + chi)))
        * math.sqrt(max(0.0, path_km * gamma))
        / (frequency_ghz**2)
        - 0.45
    )
    v = 1.0 / max(0.05, 1.0 + math.sqrt(math.sin(theta)) * vertical_term)
    v = max(0.02, min(1.0, v))
    effective_km = path_km * v
    attenuation_db = gamma * effective_km

    return RainBandAttenuation(
        frequency_ghz=frequency_ghz,
        specific_attenuation_db_km=round(gamma, 4),
        path_length_km=round(path_km, 3),
        effective_path_km=round(effective_km, 3),
        attenuation_db=round(attenuation_db, 3),
    )


def estimate_rain_attenuation(
    *,
    rain_rate_mm_h: float | None,
    rain_height_m_asl: float | None,
    station_altitude_m_asl: float = 0.0,
    elevation_deg: float = 30.0,
    frequencies_ghz: list[float] | None = None,
    polarization: str = "circular",
    latitude: float = 0.0,
) -> RainAttenuation | None:
    if rain_rate_mm_h is None:
        return None
    warnings: list[str] = []
    rain_height = rain_height_m_asl
    if rain_height is None:
        rain_height = DEFAULT_RAIN_HEIGHT_M
        warnings.append("缺少 0°C 层/雨顶高度，暂用 5 km 默认值")
    if rain_height <= station_altitude_m_asl:
        warnings.append("雨顶/0°C 层不高于站址，雨衰按 0 处理")
    if polarization not in {"circular", "horizontal", "vertical"}:
        warnings.append(f"未知极化方式 {polarization}，按圆极化处理")
        polarization = "circular"
    frequencies = frequencies_ghz or supported_frequencies()
    bands = [
        _band_attenuation(
            rain_rate_mm_h=float(rain_rate_mm_h),
            frequency_ghz=float(frequency),
            elevation_deg=elevation_deg,
            polarization=polarization,
            station_altitude_m_asl=station_altitude_m_asl,
            rain_height_m_asl=rain_height,
            latitude=latitude,
        )
        for frequency in frequencies
    ]
    return RainAttenuation(
        model=MODEL_NAME,
        rain_rate_mm_h=rain_rate_mm_h,
        rain_height_m_asl=rain_height,
        station_altitude_m_asl=station_altitude_m_asl,
        elevation_deg=elevation_deg,
        polarization=polarization,
        bands=bands,
        warnings=warnings,
    )
