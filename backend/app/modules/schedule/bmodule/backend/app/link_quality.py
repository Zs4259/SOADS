"""Normalised link-quality terms used by the daily-coverage scheduler."""
from __future__ import annotations

import math
from dataclasses import dataclass


def _unit(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def elevation_quality(elevation_deg: float, min_elevation_deg: float) -> float:
    """Sine-normalised elevation score (0 at the mask, 1 at zenith)."""
    minimum = max(0.0, min(89.9999, float(min_elevation_deg)))
    angle = max(minimum, min(90.0, float(elevation_deg)))
    denominator = 1.0 - math.sin(math.radians(minimum))
    if denominator <= 1e-9:
        return 0.0
    return _unit(
        (math.sin(math.radians(angle)) - math.sin(math.radians(minimum)))
        / denominator
    )


def margin_quality(
    remaining_margin_db: float | None,
    clear_sky_margin_db: float,
    min_remaining_margin_db: float,
) -> float:
    if remaining_margin_db is None:
        return 0.0
    denominator = float(clear_sky_margin_db) - float(min_remaining_margin_db)
    if denominator <= 1e-9:
        return 1.0 if remaining_margin_db >= min_remaining_margin_db else 0.0
    return _unit(
        (float(remaining_margin_db) - float(min_remaining_margin_db)) / denominator
    )


def rate_quality(actual_mbps: float, max_mbps: float) -> float:
    if max_mbps <= 1e-9:
        return 0.0
    return _unit(float(actual_mbps) / float(max_mbps))


def ka_quality(
    elevation_deg: float,
    min_elevation_deg: float,
    remaining_margin_db: float | None,
    clear_sky_margin_db: float,
    min_remaining_margin_db: float,
    actual_rate_mbps: float,
    max_rate_mbps: float,
    elevation_weight: float = 0.40,
    margin_weight: float = 0.35,
    rate_weight: float = 0.25,
) -> float:
    total = max(1e-9, elevation_weight + margin_weight + rate_weight)
    return (
        elevation_weight * elevation_quality(elevation_deg, min_elevation_deg)
        + margin_weight
        * margin_quality(
            remaining_margin_db, clear_sky_margin_db, min_remaining_margin_db
        )
        + rate_weight * rate_quality(actual_rate_mbps, max_rate_mbps)
    ) / total


def s_quality(elevation_deg: float, min_elevation_deg: float) -> float:
    return elevation_quality(elevation_deg, min_elevation_deg)


@dataclass(frozen=True)
class SatelliteQuality:
    value: float
    worst: float
    ka1: float
    ka2: float
    s: float


def satellite_quality(
    ka_links: list[float],
    s_link: float,
    ka_weight: float = 0.4,
    s_weight: float = 0.2,
) -> SatelliteQuality:
    """Combine the two required Ka links and one S link.

    ``ka_links`` must contain at least two values.  The satellite score uses
    the two strongest links; the weakest selected link is retained separately
    so a bad link is not hidden by the average.
    """
    ordered = sorted((_unit(value) for value in ka_links), reverse=True)
    if len(ordered) < 2:
        raise ValueError("two Ka links are required")
    first, second = ordered[0], ordered[1]
    s_value = _unit(s_link)
    return SatelliteQuality(
        value=_unit(ka_weight * first + ka_weight * second + s_weight * s_value),
        worst=min(first, second, s_value),
        ka1=first,
        ka2=second,
        s=s_value,
    )
