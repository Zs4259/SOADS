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
