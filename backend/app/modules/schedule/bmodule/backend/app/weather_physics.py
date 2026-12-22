"""Antenna wind interlocks and ITU-R P.838-3 specific rain attenuation."""
from __future__ import annotations

import math
from functools import lru_cache

from .weather_sources import parse_utc


@lru_cache(maxsize=128)
def coefficients(ghz):
    x = math.log10(ghz)

    def fit(a, b, c, slope, intercept):
        return slope * x + intercept + sum(
            u * math.exp(-((x-v)/w)**2) for u, v, w in zip(a, b, c)
        )

    kh = 10 ** fit(
        [-5.33980, -.35351, -.23789, -.94158], [-.10008, 1.2697, .86036, .64552],
        [1.13098, .454, .15354, .16817], -.18961, .71147)
    kv = 10 ** fit(
        [-3.80595, -3.44965, -.39902, .50167], [.56934, -.22911, .73042, 1.07319],
        [.81061, .51059, .11899, .27195], -.16398, .63297)
    ah = fit(
        [-.14318, .29591, .32177, -5.37610, 16.1721],
        [1.82442, .77564, .63773, -.96230, -3.29980],
        [-.55187, .19822, .13164, 1.47828, 3.43990], .67849, -1.95537)
    av = fit(
        [-.07771, .56727, -.20238, -48.2991, 48.5833],
        [2.33840, .95545, 1.14520, .791669, .791459],
        [-.76284, .54039, .26809, .116226, .116479], -.053739, .83433)
    return kh, kv, ah, av


def ka_link(config, rain, elevation, altitude_m, rain_height_km):
    """Return (Mbps, attenuation dB, remaining dB). Uniform liquid layer."""
    if rain is None or elevation <= 0:
        return 0, None, None
    loss = 0.0
    if rain > 0:
        kh, kv, ah, av = coefficients(config.frequency_ghz)
        angle = math.radians(elevation)
        tilt = {"H": 1, "V": -1}.get(config.polarization, 0)
        x = math.cos(angle)**2 * tilt
        k = (kh * (1+x) + kv * (1-x)) / 2
        alpha = (kh * ah * (1+x) + kv * av * (1-x)) / (2*k)
        path_km = max(0, rain_height_km - altitude_m/1000) / math.sin(angle)
        loss = k * rain**alpha * path_km
    margin = config.clear_sky_margin_db - loss
    eligible = [p.rate_mbps for p in config.rate_profile if margin >= p.margin_db]
    rate = min(config.max_data_rate_mbps, max(eligible, default=0))
    return rate if margin >= config.min_remaining_margin_db else 0, loss, margin


def wind_blocks(antenna, rows, origin):
    """UTC intervals relative to origin. Unknown history starts in protection."""
    result = []
    held = True
    safe_since = None
    recovery_s = math.ceil(antenna.safe_wind_window_s + antenna.restore_delay_s)
    for row in rows:
        a = int((parse_utc(row["start_utc"]) - origin).total_seconds())
        b = int((parse_utc(row["end_utc"]) - origin).total_seconds())
        gust = row["gust"]
        if gust is None or gust >= antenna.gust_stow_ms:
            held, safe_since = True, None
            kind = "wind_missing" if gust is None else "stow"
            if gust is not None:
                a -= math.ceil(antenna.stow_lead_s)
                while result and result[-1][0] >= a:
                    result.pop()
                if result and result[-1][1] > a:
                    result[-1] = (result[-1][0], a, result[-1][2])
        elif held:
            if gust > antenna.gust_restore_ms:
                safe_since = None
                kind = "hold"
            else:
                safe_since = a if safe_since is None else safe_since
                kind = "restore"
                if safe_since + recovery_s <= b:
                    b = safe_since + recovery_s
                    held = False
        else:
            continue
        if a < b:
            if result and result[-1][1:] == (a, kind):
                a = result.pop()[0]
            result.append((a, b, kind))
    return result
