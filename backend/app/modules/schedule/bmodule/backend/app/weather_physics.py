"""Antenna wind interlocks."""
from __future__ import annotations

import math

from .weather_sources import parse_utc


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
