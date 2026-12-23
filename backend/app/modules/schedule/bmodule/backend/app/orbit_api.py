from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sgp4.api import Satrec, jday

from .models import normalize_utc
from .orbit_engine import (
    OrbitEngineError,
    orbit_source_description,
    propagate_tracks,
)
from .planning_api import get_planning_store, get_resource_store
from .planning_store import PlanningStore
from .store import ResourceStore

router = APIRouter(prefix="/orbit", tags=["三维态势"])
logger = logging.getLogger(__name__)

EARTH_RADIUS_KM = 6378.137
EARTH_F = 1 / 298.257223563
EARTH_E2 = EARTH_F * (2 - EARTH_F)


def _jd_utc(moment: datetime) -> tuple[float, float]:
    return jday(
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second + moment.microsecond / 1_000_000,
    )


def _gmst_radians(jd_ut1: float) -> float:
    t = (jd_ut1 - 2451545.0) / 36525.0
    degrees = (
        280.46061837
        + 360.98564736629 * (jd_ut1 - 2451545.0)
        + 0.000387933 * t * t
        - t * t * t / 38710000.0
    )
    return math.radians(degrees % 360.0)


def _teme_to_ecef(position_km: tuple[float, float, float], jd_utc: float):
    x, y, z = position_km
    theta = _gmst_radians(jd_utc)
    c = math.cos(theta)
    s = math.sin(theta)
    return (c * x + s * y, -s * x + c * y, z)


def _geodetic_to_ecef(lat_deg: float, lon_deg: float, altitude_m: float):
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    altitude_km = altitude_m / 1000.0
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    n = EARTH_RADIUS_KM / math.sqrt(1 - EARTH_E2 * sin_lat * sin_lat)
    x = (n + altitude_km) * cos_lat * math.cos(lon)
    y = (n + altitude_km) * cos_lat * math.sin(lon)
    z = (n * (1 - EARTH_E2) + altitude_km) * sin_lat
    return (x, y, z), (lat, lon, sin_lat, cos_lat)


def _local_angles_deg(
    sat_ecef: tuple[float, float, float],
    station_ecef: tuple[float, float, float],
    geo: tuple[float, float, float, float],
) -> tuple[float, float]:
    lat, lon, sin_lat, cos_lat = geo
    dx = sat_ecef[0] - station_ecef[0]
    dy = sat_ecef[1] - station_ecef[1]
    dz = sat_ecef[2] - station_ecef[2]
    distance = math.sqrt(dx * dx + dy * dy + dz * dz)
    if distance == 0:
        return -90.0, 0.0
    east = -math.sin(lon) * dx + math.cos(lon) * dy
    north = (
        -sin_lat * math.cos(lon) * dx
        - sin_lat * math.sin(lon) * dy
        + cos_lat * dz
    )
    up = (
        cos_lat * math.cos(lon) * dx
        + cos_lat * math.sin(lon) * dy
        + sin_lat * dz
    )
    elevation = math.degrees(math.asin(max(-1.0, min(1.0, up / distance))))
    azimuth = math.degrees(math.atan2(east, north)) % 360.0
    return elevation, azimuth


def _horizon_elevation_deg(azimuth_deg: float, horizon_mask) -> float:
    if not horizon_mask:
        return 0.0
    points = sorted(
        ((float(point.azimuth_deg) % 360.0, float(point.min_elevation_deg)) for point in horizon_mask),
        key=lambda item: item[0],
    )
    if len(points) == 1:
        return points[0][1]
    az = azimuth_deg % 360.0
    for index, (start_az, start_el) in enumerate(points):
        end_az, end_el = points[(index + 1) % len(points)]
        if index == len(points) - 1:
            end_az += 360.0
        if index == len(points) - 1 and az < points[0][0]:
            az += 360.0
        if start_az <= az <= end_az:
            if end_az == start_az:
                return max(start_el, end_el)
            return start_el + (end_el - start_el) * (az - start_az) / (end_az - start_az)
    return points[-1][1]


def _intervals_from_mask(mask: list[bool], elevations: list[float]) -> list[dict]:
    intervals: list[dict] = []
    start_index: int | None = None
    max_elevation = -90.0
    samples: list[float] = []
    for index, visible in enumerate(mask):
        if visible:
            if start_index is None:
                start_index = index
                max_elevation = elevations[index]
                samples = [elevations[index]]
            else:
                max_elevation = max(max_elevation, elevations[index])
                samples.append(elevations[index])
        elif start_index is not None:
            intervals.append(
                {
                    "start_index": start_index,
                    "end_index": index - 1,
                    "max_elevation_deg": round(max_elevation, 2),
                    "min_elevation_deg": round(min(samples), 2),
                    "avg_elevation_deg": round(sum(samples) / len(samples), 2),
                    "elevation_samples": [round(value, 2) for value in samples],
                }
            )
            start_index = None
            max_elevation = -90.0
            samples = []
    if start_index is not None:
        intervals.append(
            {
                "start_index": start_index,
                "end_index": len(mask) - 1,
                "max_elevation_deg": round(max_elevation, 2),
                "min_elevation_deg": round(min(samples), 2),
                "avg_elevation_deg": round(sum(samples) / len(samples), 2),
                "elevation_samples": [round(value, 2) for value in samples],
            }
        )
    return intervals


def _azimuth_allowed(azimuth: float, minimum: float, maximum: float) -> bool:
    if maximum - minimum >= 359.999:
        return True
    azimuth %= 360.0
    if minimum <= maximum:
        return minimum <= azimuth <= maximum
    return azimuth >= minimum or azimuth <= maximum


def _visibility_mask(
    elevations: list[float],
    azimuths: list[float],
    band_min_elevation: float,
    antenna_max_elevation: float,
    azimuth_min: float,
    azimuth_max: float,
    horizon_elevations: list[float],
) -> list[bool]:
    mask: list[bool] = []
    for elevation, azimuth, horizon in zip(elevations, azimuths, horizon_elevations):
        mask.append(
            elevation >= max(band_min_elevation, horizon)
            and elevation <= antenna_max_elevation
            and _azimuth_allowed(azimuth, azimuth_min, azimuth_max)
        )
    return mask


def _start_time(value: str | None) -> datetime:
    if value:
        normalized = normalize_utc(value)
        return datetime.fromisoformat(normalized.replace("Z", "+00:00")).astimezone(UTC)
    now = datetime.now(UTC)
    return now.replace(minute=0, second=0, microsecond=0)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _satellite_station_visibility(
    satellite,
    station_row: dict,
    antennas: list,
    points: list[list[float]],
) -> dict | None:
    """计算一颗星对一个站的逐天线/逐频段可见区间。

    每个可用天线的每个频段都使用自己的最低仰角、天线最高仰角和方位限位；
    站级 horizon_mask 作为方位相关的附加仰角门限。
    """
    if not station_row.get("enabled", True):
        return None
    station_ecef = station_row["_ecef"]
    geo = station_row["_geo"]
    horizon_mask = station_row["horizon_mask"]
    elevations: list[float] = []
    azimuths: list[float] = []
    horizon_elevations: list[float] = []
    for point in points:
        elevation, azimuth = _local_angles_deg(
            (point[0], point[1], point[2]),
            station_ecef,
            geo,
        )
        elevations.append(elevation)
        azimuths.append(azimuth)
        horizon_elevations.append(_horizon_elevation_deg(azimuth, horizon_mask))

    any_mask = [False] * len(points)
    antenna_details: list[dict] = []

    for antenna in antennas:
        if not antenna.enabled:
            continue
        allowed = antenna.allowed_satellite_ids
        if allowed and satellite.id not in allowed and satellite.code not in allowed:
            continue

        bands = []
        if antenna.ka is not None:
            bands.append(("Ka", antenna.ka.min_elevation_deg))
        if antenna.s is not None:
            bands.append(("S", antenna.s.min_elevation_deg))

        band_details: list[dict] = []
        antenna_visible = False
        for band_name, band_min in bands:
            mask = _visibility_mask(
                elevations,
                azimuths,
                band_min,
                antenna.max_elevation_deg,
                antenna.azimuth_min_deg,
                antenna.azimuth_max_deg,
                horizon_elevations,
            )
            intervals = _intervals_from_mask(mask, elevations)
            if not intervals:
                continue
            antenna_visible = True
            for index, visible in enumerate(mask):
                any_mask[index] = any_mask[index] or visible
            band_details.append(
                {
                    "band": band_name,
                    "min_elevation_deg": band_min,
                    "max_elevation_deg": antenna.max_elevation_deg,
                    "intervals": intervals,
                }
            )

        if antenna_visible:
            antenna_details.append(
                {
                    "antenna_id": antenna.id,
                    "antenna_code": antenna.code,
                    "antenna_name": antenna.name,
                    "band_mode": antenna.band_mode,
                    "bands": band_details,
                }
            )

    aggregate_intervals = _intervals_from_mask(any_mask, elevations)
    if not aggregate_intervals:
        return None
    return {
        "satellite_id": satellite.id,
        "station_id": station_row["id"],
        "intervals": aggregate_intervals,
        "antennas": antenna_details,
    }


@router.get("/scene", summary="三维态势：轨道位置、可见区间与站点")
def orbit_scene(
    start: str | None = Query(default=None, description="UTC ISO-8601 起始时间"),
    hours: int = Query(default=24, ge=1, le=72),
    step_s: int = Query(default=60, ge=10, le=600),
    planning: PlanningStore = Depends(get_planning_store),
    resources: ResourceStore = Depends(get_resource_store),
) -> dict:
    return build_orbit_scene(start, hours, step_s, planning.state(), resources.state())


def build_orbit_scene(start, hours, step_s, planning_state, resource_state, *, visibility_details=True):
    try:
        start_dt = _start_time(start)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    duration = timedelta(hours=hours)
    step = timedelta(seconds=step_s)
    times = []
    current = start_dt
    end_dt = start_dt + duration
    while current <= end_dt:
        times.append(current)
        current += step

    satellites = planning_state.satellites
    stations = resource_state.stations
    antennas_by_station: dict[str, list] = {}
    for antenna in resource_state.antennas:
        antennas_by_station.setdefault(antenna.station_id, []).append(antenna)
    if not satellites or not stations:
        raise HTTPException(status_code=404, detail="缺少卫星或站点数据")

    station_rows = []
    for station in stations:
        ecef, geo = _geodetic_to_ecef(
            station.lat_deg,
            station.lon_deg,
            station.altitude_m,
        )
        station_rows.append(
            {
                "id": station.id,
                "code": station.code,
                "name": station.name,
                "enabled": station.enabled,
                "lat_deg": station.lat_deg,
                "lon_deg": station.lon_deg,
                "altitude_m": station.altitude_m,
                "ecef_km": [round(value, 4) for value in ecef],
                "_ecef": ecef,
                "_geo": geo,
                "horizon_mask": station.horizon_mask,
            }
        )

    tracks: list[list[list[float]]] = []
    orbit_source = "sgp4"
    orbit_source_note = "Python sgp4 库传播"
    try:
        tracks = propagate_tracks(
            [(satellite.tle_line1, satellite.tle_line2) for satellite in satellites],
            start_dt,
            step_s,
            len(times),
            frame="ecef",
        )
        orbit_source = "orekit"
        orbit_source_note = orbit_source_description()
    except OrbitEngineError as exc:
        logger.warning("Orekit 不可用，回退到 SGP4：%s", exc)
        orbit_source_note = f"Orekit 不可用，已回退到 Python sgp4：{exc}"
        for satellite in satellites:
            try:
                satrec = Satrec.twoline2rv(satellite.tle_line1, satellite.tle_line2)
            except Exception as sat_exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"{satellite.code} TLE 解析失败：{sat_exc}",
                ) from sat_exc
            points = []
            for moment in times:
                jd, fr = _jd_utc(moment)
                error, position, _ = satrec.sgp4(jd, fr)
                if error:
                    raise HTTPException(
                        status_code=500,
                        detail=f"{satellite.code} SGP4 传播失败：{error}",
                    )
                ecef = _teme_to_ecef(position, jd + fr)
                points.append([round(value, 4) for value in ecef])
            tracks.append(points)

    visibility = []
    # The link model computes its own radio windows from the tracks.
    for satellite, points in (zip(satellites, tracks) if visibility_details else ()):
        for station_row in station_rows:
            item = _satellite_station_visibility(
                satellite,
                station_row,
                antennas_by_station.get(station_row["id"], []),
                points,
            )
            if item is not None:
                visibility.append(item)

    for station_row in station_rows:
        station_row.pop("_ecef")
        station_row.pop("_geo")
        station_row.pop("horizon_mask")

    return {
        "generated_at_utc": _iso(datetime.now(UTC)),
        "orbit_source": orbit_source,
        "orbit_source_note": orbit_source_note,
        "frame": "ecef",
        "visibility_basis": "per_antenna_band_min_elevation",
        "earth_radius_km": EARTH_RADIUS_KM,
        "start_utc": _iso(times[0]),
        "end_utc": _iso(times[-1]),
        "step_s": step_s,
        "satellites": [
            {
                "id": satellite.id,
                "code": satellite.code,
                "name": satellite.name,
                "norad_id": satellite.norad_id,
                "epoch_utc": satellite.epoch_utc,
                "period_min": satellite.period_min,
            }
            for satellite in satellites
        ],
        "stations": station_rows,
        "tracks": [
            {"satellite_id": satellite.id, "points": points}
            for satellite, points in zip(satellites, tracks)
        ],
        "visibility": visibility,
    }
