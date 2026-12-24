"""Ka 频段雨衰趋势计算（承接前期 ITU-R P.838/P.618 简化模型与 B 模块天线参数）。

- 天线频率/极化/晴空余量/最低剩余余量/速率档均来自模块 B 的运行时天线配置（只读）；
  模块 B 不可用时回退到 weather.yaml 的默认 30 GHz 圆极化/链路余量。
- 雨强、0°C 层（雨顶）来自 Open-Meteo 逐小时预报（最长 72h）。
- 仰角可由调用方指定（默认取配置 ``rain_fade_elevation_deg``，工程假设，非实时指向）。
- 可指定站点下的一根 Ka / Ka+S 天线重新计算，极化按该天线的配置参与 ITU-R 模型。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.timeutil import parse_utc
from app.vendor.envsvc.services.rain_attenuation import BAND_COEFFICIENTS, DEFAULT_RAIN_HEIGHT_M

from .station_source import WeatherAntenna, WeatherStation


@dataclass(frozen=True)
class KaLink:
    antenna_id: str
    antenna_code: str
    antenna_name: str
    band_mode: str
    antenna_enabled: bool
    frequency_ghz: float
    polarization: str
    clear_sky_margin_db: float
    min_remaining_margin_db: float
    max_data_rate_mbps: float | None
    rate_profile: tuple[tuple[float, float], ...]
    elevation_deg: float
    latitude_deg: float
    station_altitude_m: float


@dataclass(frozen=True)
class RainFadePoint:
    valid_at: datetime
    attenuation_db: float | None
    remaining_margin_db: float | None
    rate_mbps: float | None


@dataclass(frozen=True)
class StationRainFade:
    link: KaLink
    points: tuple[RainFadePoint, ...]


def normalize_polarization(value: str | None) -> str:
    key = (value or "").strip().lower()
    if key in {"h", "horizontal", "hor"}:
        return "horizontal"
    if key in {"v", "vertical", "ver"}:
        return "vertical"
    return "circular"


def is_ka_antenna(antenna: WeatherAntenna) -> bool:
    """是否允许用于 Ka 雨衰：仅 Ka / Ka+S 频段天线。"""
    return antenna.band_mode.upper() in {"KA", "KAS"}


def _coefficients(frequency_ghz: float, polarization: str) -> tuple[float, float] | None:
    try:
        k_h, alpha_h, k_v, alpha_v = BAND_COEFFICIENTS[float(frequency_ghz)]
    except KeyError:
        return None
    if polarization == "horizontal":
        return k_h, alpha_h
    if polarization == "vertical":
        return k_v, alpha_v
    k = (k_h + k_v) / 2.0
    alpha = (k_h * alpha_h + k_v * alpha_v) / (2.0 * k)
    return k, alpha


def attenuation_db(
    *,
    rain_rate_mm_h: float | None,
    frequency_ghz: float,
    elevation_deg: float,
    polarization: str,
    station_altitude_m_asl: float,
    rain_height_m_asl: float | None,
    latitude: float,
) -> float | None:
    """与内嵌 envsvc ``rain_attenuation`` 一致的简化 P.838/P.618 单程斜路径雨衰。"""
    if rain_rate_mm_h is None:
        return None
    coefficients = _coefficients(frequency_ghz, polarization)
    if coefficients is None:
        return None
    k, alpha = coefficients
    gamma = k * (max(0.0, float(rain_rate_mm_h)) ** alpha)
    if gamma <= 0.0:
        return 0.0

    theta = math.radians(max(5.0, min(90.0, elevation_deg)))

    h_r = (rain_height_m_asl if rain_height_m_asl is not None else DEFAULT_RAIN_HEIGHT_M) / 1000.0
    h_s = station_altitude_m_asl / 1000.0
    if h_r <= h_s:
        return 0.0

    slant_km = (h_r - h_s) / math.sin(theta)
    horizontal_km = slant_km * math.cos(theta)
    denominator = (
        1.0
        + 0.78 * math.sqrt(max(0.0, horizontal_km * gamma / frequency_ghz))
        - 0.38 * (1.0 - math.exp(-2.0 * horizontal_km))
    )
    r = max(0.02, min(1.0, 1.0 / max(0.05, denominator)))
    zeta = math.degrees(math.atan2(h_r - h_s, max(1e-9, horizontal_km * r)))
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
    return gamma * path_km * v


def rate_for_margin(link: KaLink, remaining_margin_db: float | None) -> float | None:
    if remaining_margin_db is None:
        return None
    if remaining_margin_db < link.min_remaining_margin_db:
        return 0.0
    if not link.rate_profile:
        return link.max_data_rate_mbps
    eligible = [rate for margin_db, rate in link.rate_profile if remaining_margin_db >= margin_db]
    rate = max(eligible, default=0.0)
    if link.max_data_rate_mbps is not None:
        rate = min(rate, link.max_data_rate_mbps)
    return rate


def fade_severity(link: KaLink, attenuation: float | None) -> str:
    """按 B 模块速率档给出分级：不降速 info / 降一档 watch / 降两档及以上 warning / 不可用 critical。"""
    if attenuation is None:
        return "info"
    remaining = link.clear_sky_margin_db - attenuation
    rate = rate_for_margin(link, remaining)
    if rate is None:
        return "info"
    if remaining < link.min_remaining_margin_db or rate <= 0:
        return "critical"
    if not link.rate_profile:
        return "info"
    max_rate = max(rate_point for _, rate_point in link.rate_profile)
    if link.max_data_rate_mbps is not None:
        max_rate = min(max_rate, link.max_data_rate_mbps)
    if rate >= max_rate:
        return "info"
    tiers = sorted({rate_point for _, rate_point in link.rate_profile}, reverse=True)
    if rate in tiers and tiers.index(rate) == 1:
        return "watch"
    return "warning"


def rain_fade_thresholds(link: KaLink) -> list[tuple[float, str, str]]:
    """图表阈值：各速率档对应的雨衰阈值 + 余量耗尽线。"""
    out: list[tuple[float, str, str]] = []
    if link.rate_profile:
        tiers = sorted({rate_point for _, rate_point in link.rate_profile}, reverse=True)
        for index, rate in enumerate(tiers):
            required = max(margin_db for margin_db, value in link.rate_profile if value == rate)
            attenuation = link.clear_sky_margin_db - required
            if attenuation <= 0:
                continue
            severity = "watch" if index == 0 else "critical" if index == len(tiers) - 1 else "warning"
            label = f"{rate:g} Mbps 门槛"
            out.append((round(attenuation, 3), label, severity))
    critical = link.clear_sky_margin_db - link.min_remaining_margin_db
    if critical > 0 and not any(abs(item[0] - critical) < 1e-6 for item in out):
        out.append((round(critical, 3), "Ka 余量耗尽", "critical"))
    deduped: list[tuple[float, str, str]] = []
    seen: set[float] = set()
    for item in sorted(out, key=lambda entry: entry[0]):
        if item[0] in seen:
            continue
        seen.add(item[0])
        deduped.append(item)
    return deduped


def analyze_station_rain_fade(
    station: WeatherStation,
    forecast_points: list[dict[str, Any]],
    *,
    elevation_deg: float,
    default_frequency_ghz: float,
    default_polarization: str,
    default_clear_sky_margin_db: float,
    default_min_remaining_margin_db: float = 0.0,
    antenna_id: str | None = None,
) -> StationRainFade | None:
    """计算逐小时雨衰/余量/可用速率。

    未指定 ``antenna_id`` 时在启用 Ka/KAS 天线中取最坏情况；指定时按该天线
    （仅 KA/KAS）重算，并采用其极化/频率/余量/速率档。
    """
    parsed: list[tuple[datetime, float | None, float | None]] = []
    for point in forecast_points:
        if not isinstance(point, dict):
            continue
        try:
            valid_at = parse_utc(point.get("valid_at"))
        except Exception:  # noqa: BLE001
            valid_at = None
        if valid_at is None:
            continue
        rate = point.get("precip_rate_mm_h")
        rain_rate = float(rate) if isinstance(rate, (int, float)) and not isinstance(rate, bool) else None
        height = point.get("freezing_level_m_asl")
        rain_height = (
            float(height) if isinstance(height, (int, float)) and not isinstance(height, bool) else None
        )
        parsed.append((valid_at, rain_rate, rain_height))
    if not parsed:
        return None

    if antenna_id is None:
        candidates = [antenna for antenna in station.antennas if antenna.enabled]
    else:
        candidates = [antenna for antenna in station.antennas if antenna.id == antenna_id]

    best: StationRainFade | None = None
    best_peak = -1.0
    for antenna in candidates:
        if not is_ka_antenna(antenna):
            continue
        frequency = antenna.ka_frequency_ghz or default_frequency_ghz
        polarization = normalize_polarization(antenna.ka_polarization or default_polarization)
        link = KaLink(
            antenna_id=antenna.id,
            antenna_code=antenna.code,
            antenna_name=antenna.name,
            band_mode=antenna.band_mode.upper(),
            antenna_enabled=antenna.enabled,
            frequency_ghz=float(frequency),
            polarization=polarization,
            clear_sky_margin_db=(
                antenna.ka_clear_sky_margin_db
                if antenna.ka_clear_sky_margin_db is not None
                else float(default_clear_sky_margin_db)
            ),
            min_remaining_margin_db=(
                antenna.ka_min_remaining_margin_db
                if antenna.ka_min_remaining_margin_db is not None
                else float(default_min_remaining_margin_db)
            ),
            max_data_rate_mbps=antenna.ka_max_data_rate_mbps,
            rate_profile=antenna.ka_rate_profile,
            elevation_deg=float(elevation_deg),
            latitude_deg=station.lat_deg,
            station_altitude_m=float(station.alt_m or 0.0),
        )
        points: list[RainFadePoint] = []
        peak = 0.0
        for valid_at, rain_rate, rain_height in parsed:
            attenuation = attenuation_db(
                rain_rate_mm_h=rain_rate,
                frequency_ghz=link.frequency_ghz,
                elevation_deg=link.elevation_deg,
                polarization=link.polarization,
                station_altitude_m_asl=link.station_altitude_m,
                rain_height_m_asl=rain_height,
                latitude=link.latitude_deg,
            )
            remaining = link.clear_sky_margin_db - attenuation if attenuation is not None else None
            rate_mbps = rate_for_margin(link, remaining)
            if attenuation is not None and attenuation > peak:
                peak = attenuation
            points.append(
                RainFadePoint(
                    valid_at=valid_at,
                    attenuation_db=round(attenuation, 3) if attenuation is not None else None,
                    remaining_margin_db=round(remaining, 3) if remaining is not None else None,
                    rate_mbps=round(rate_mbps, 3) if rate_mbps is not None else None,
                )
            )
        if best is None or peak > best_peak:
            best_peak = peak
            best = StationRainFade(link=link, points=tuple(points))
    return best
