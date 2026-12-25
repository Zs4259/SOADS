"""SGP4 propagation helpers (WGS-72, TEME; km, km/s, UTC)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
from sgp4.api import Satrec, SatrecArray, WGS72, jday

MU = 398600.4418      # km^3/s^2
RE = 6378.137         # km, WGS-84 equatorial radius (altitude reference)
DAY = 86400.0


def utc_to_jd(dt: datetime) -> tuple[float, float]:
    dt = dt.astimezone(timezone.utc)
    sec = dt.second + dt.microsecond * 1e-6
    return jday(dt.year, dt.month, dt.day, dt.hour, dt.minute, sec)


def jd_to_utc(jd: float, fr: float = 0.0) -> datetime:
    # JD 2451545.0 = 2000-01-01T12:00:00Z; ~40 us resolution at 2026, enough here
    return datetime(2000, 1, 1, 12, tzinfo=timezone.utc) + timedelta(days=(jd - 2451545.0) + fr)


def parse_epoch(s: str) -> datetime:
    s = str(s).strip().replace("Z", "").replace(" ", "T")
    if "." in s:
        head, frac = s.split(".", 1)
        frac = (frac + "000000")[:6]
        s = f"{head}.{frac}"
    dt = datetime.fromisoformat(s)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def omm_to_satrec(o: dict) -> tuple[Satrec, float]:
    """Build a WGS-72 Satrec from a CelesTrak/Space-Track OMM/GP record.

    Returns (satrec, epoch_jd).  OMM -> SGP4 units follow python-sgp4's
    twoline2rv conversion exactly.
    """
    ep = parse_epoch(o["EPOCH"])
    jd0, fr0 = utc_to_jd(ep)
    epoch_jd = jd0 + fr0
    s = Satrec()
    twopi = 2.0 * np.pi
    s.sgp4init(
        WGS72, "i", int(o["NORAD_CAT_ID"]), epoch_jd - 2433281.5,
        float(o.get("BSTAR") or 0.0),
        float(o.get("MEAN_MOTION_DOT") or 0.0) * twopi / (1440.0 ** 2),
        float(o.get("MEAN_MOTION_DDOT") or 0.0) * twopi / (1440.0 ** 3),
        float(o["ECCENTRICITY"]),
        np.radians(float(o["ARG_OF_PERICENTER"])),
        np.radians(float(o["INCLINATION"])),
        np.radians(float(o["MEAN_ANOMALY"])),
        float(o["MEAN_MOTION"]) * twopi / 1440.0,
        np.radians(float(o["RA_OF_ASC_NODE"])),
    )
    return s, epoch_jd


def mean_elements(o: dict) -> dict:
    """Semi-major axis / apogee / perigee altitudes from GP mean elements."""
    n = float(o["MEAN_MOTION"]) * 2.0 * np.pi / DAY  # rad/s
    e = float(o["ECCENTRICITY"])
    a = (MU / (n * n)) ** (1.0 / 3.0)
    return {"a_km": a, "e": e,
            "perigee_alt_km": a * (1.0 - e) - RE,
            "apogee_alt_km": a * (1.0 + e) - RE}


def make_grid(start: datetime, hours: float, step_s: float) -> tuple[np.ndarray, np.ndarray]:
    jd0, fr0 = utc_to_jd(start)
    n = int(round(hours * 3600.0 / step_s)) + 1
    off = np.arange(n, dtype=float) * (step_s / DAY)
    fr = fr0 + off
    carry = np.floor(fr)
    return jd0 + carry, fr - carry


def propagate_chunks(satrecs: list[Satrec], jd: np.ndarray, fr: np.ndarray, chunk: int = 256):
    """Yield (start_index, err, r, v) with r/v shaped (n_sats, chunk_len, 3)."""
    arr = SatrecArray(satrecs)
    n = len(jd)
    for i in range(0, n, chunk):
        e, r, v = arr.sgp4(jd[i:i + chunk], fr[i:i + chunk])
        yield i, e, r, v


def propagate_one(sat: Satrec, jd: float, fr: float) -> tuple[int, np.ndarray, np.ndarray]:
    err, r, v = sat.sgp4(jd, fr)
    return err, np.asarray(r, dtype=float), np.asarray(v, dtype=float)


def geocentric_alt_km(r: np.ndarray) -> float:
    return float(np.linalg.norm(r) - RE)


def osculating_a_km(r: np.ndarray, v: np.ndarray) -> float:
    """Osculating semi-major axis from TEME position/velocity (km): a = 1/(2/r - v^2/mu)."""
    rn = float(np.linalg.norm(r))
    vn2 = float(np.dot(v, v))
    return 1.0 / (2.0 / rn - vn2 / MU)


# --------------------------------------------------------------------------
# TEME → ITRF-like ECEF（仅用 GMST 绕 Z 旋转；UT1≈UTC、忽略极移与岁差章动残差，
# 位置误差在米级，足够 3D 态势展示；业务定轨请用完整 EOP）
# --------------------------------------------------------------------------

def gmst_rad(jd: float, fr: float = 0.0) -> float:
    """Greenwich Mean Sidereal Time (rad)，IAU 1982 多项式，输入 UTC 儒略日（UT1≈UTC）。"""
    d = (jd - 2451545.0) + fr
    t = d / 36525.0
    deg = 280.46061837 + 360.98564736629 * d + 0.000387933 * t * t - (t * t * t) / 38710000.0
    return float(np.radians(deg % 360.0))


def teme_to_ecef(r: np.ndarray, jd: float, fr: float = 0.0) -> np.ndarray:
    """TEME 位置 → ECEF（R3(GMST) 旋转），km。"""
    theta = gmst_rad(jd, fr)
    c, s = np.cos(theta), np.sin(theta)
    x, y, z = float(r[0]), float(r[1]), float(r[2])
    return np.array([c * x + s * y, -s * x + c * y, z])


_WGS84_F = 1.0 / 298.257223563
_WGS84_E2 = _WGS84_F * (2.0 - _WGS84_F)


def ecef_to_geodetic(r: np.ndarray) -> tuple[float, float, float]:
    """ECEF km → (lat_deg, lon_deg, alt_km)，WGS-84 椭球（迭代法，mm 级收敛）。"""
    x, y, z = float(r[0]), float(r[1]), float(r[2])
    lon = float(np.degrees(np.arctan2(y, x)))
    p = float(np.hypot(x, y))
    if p < 1e-9:
        lat = 90.0 if z >= 0 else -90.0
        return lat, lon, abs(z) - RE * (1.0 - _WGS84_F)
    lat = float(np.arctan2(z, p * (1.0 - _WGS84_E2)))
    for _ in range(8):
        sin_lat = np.sin(lat)
        n = RE / np.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
        alt = p / np.cos(lat) - n
        lat = float(np.arctan2(z, p * (1.0 - _WGS84_E2 * n / (n + alt))))
    sin_lat = np.sin(lat)
    n = RE / np.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
    alt = p / np.cos(lat) - n
    return float(np.degrees(lat)), lon, float(alt)
