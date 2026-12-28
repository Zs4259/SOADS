"""Daily link-coverage optimiser (coverage model v2).

The original scheduler answers "which task windows can be served".  This
module treats each satellite as the scheduling object: every minute is a
potential ``2 Ka + 1 S`` service slice, and the optimiser decides how much of
the satellite's visible time to keep on air, with what antennas and through
which stations.

Daily plans use fixed intervals or a make-before-break interval graph.
All formulations use the same precomputed 60-second link samples.
"""
from __future__ import annotations

import math
import os
from time import monotonic
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ortools.sat.python import cp_model

from . import epsilon_grid
from .coverage_intervals import DailyIntervals
from .replan_intervals import ReplanIntervals
from .relay_intervals import RelayIntervals
from .coverage_seed import interval_seed
from .link_quality import (
    elevation_quality,
    ka_quality,
    margin_quality,
    rate_quality,
    s_quality,
)
from .orbit_api import (
    _azimuth_allowed,
    _geodetic_to_ecef,
    _horizon_elevation_deg,
    _local_angles_deg,
)
from .weather_physics import ka_link, wind_blocks
from .weather_sources import format_utc, parse_utc

BEIJING = ZoneInfo("Asia/Shanghai")
STEP_S = 60
MIN_DAILY_CONTACT_S = 4 * 3600
MAX_SOLVER_SECONDS = 20.0
OBJECTIVE_SCALE = 1_000_000_000


@dataclass(frozen=True)
class LinkOption:
    satellite_id: str
    antenna_id: str
    station_id: str
    band: str
    minute: int
    elevation_deg: float
    quality: float
    optimization_quality: float
    rate_mbps: float
    loss_db: float | None
    margin_db: float | None
    data_gb_per_minute: float


@dataclass
class PreparedLinks:
    options: dict[tuple[str, str, str, int], LinkOption]
    satellites: list[Any]
    days: list[str]
    day_minutes: dict[str, int]
    mode_opportunity: dict[tuple[str, str], int]
    geometry_opportunity: dict[tuple[str, str], int]
    mode_max_run: dict[tuple[str, str], int]
    minute_day: list[str]
    satellite_by_id: dict[str, Any]
    station_by_id: dict[str, Any]
    antenna_by_id: dict[str, Any]
    angles: dict[tuple[str, str], list[tuple[float, float, float]]]


def link_priority_values(satellite: Any) -> tuple[int, int, int]:
    """(Ka1, Ka2, S) priorities; all three links remain mandatory."""
    priority = getattr(satellite, "link_priority", None)
    if priority is None:
        return 2, 2, 1
    return int(priority.ka1), int(priority.ka2), int(priority.s)


def link_priority_band_weights(satellite: Any) -> tuple[float, float]:
    """Average-ka and S weights used by the linear quality objective."""
    ka1, ka2, s = link_priority_values(satellite)
    ka_average = (ka1 + ka2) / 2.0
    total = 2.0 * ka_average + float(s)
    if total <= 0:
        return 0.4, 0.2
    return ka_average / total, float(s) / total


def _ceil_int(value: float) -> int:
    return int(math.ceil(value - 1e-9))


def scaled_objective_coefficient(weight: float, maximum: float) -> int:
    """Convert a weight to a non-zero integer coefficient after normalisation."""
    if weight <= 0:
        return 0
    return max(1, int(round(weight * OBJECTIVE_SCALE / max(1.0, maximum))))


def _overlaps(a: float, b: float, left: float, right: float) -> bool:
    return a < right and b > left


def _iso(value: datetime) -> str:
    return format_utc(value)


def _minute_label(start: datetime, minute: int) -> dict[str, str]:
    a = start + timedelta(seconds=minute * STEP_S)
    b = a + timedelta(seconds=STEP_S)
    return {"start_utc": _iso(a), "end_utc": _iso(b)}


def _rain_at(rows: list[tuple[datetime, datetime, dict]], moment: datetime) -> dict | None:
    for left, right, row in rows:
        if left <= moment < right:
            return row
    return None


def _blocked(intervals: list[tuple[int, int]], a: int, b: int) -> bool:
    return any(_overlaps(a, b, left, right) for left, right in intervals)


def _recovery_blocks(
    intervals: list[tuple[int, int]],
    recovery_s: float,
) -> list[tuple[int, int]]:
    if recovery_s <= 0:
        return list(intervals)
    return [(left, right + int(math.ceil(recovery_s))) for left, right in intervals]


def _satisfies(count_ka: int, count_s: int) -> bool:
    return count_ka >= 2 and count_s >= 1


def prepare_links(
    scene: dict,
    *,
    planning_state: Any,
    resource_state: Any,
    weather_enabled: bool,
    weather_snapshot: dict | None,
    high_elevation_enabled: bool = True,
    initial_state: dict | None = None,
) -> PreparedLinks:
    """Build the minute-level radio-link state from orbit, device and weather."""
    start = parse_utc(scene["start_utc"])
    end = parse_utc(scene["end_utc"])
    count = max(0, int(round((end - start).total_seconds() / STEP_S)))
    satellites = [satellite for satellite in planning_state.satellites if satellite.enabled]
    satellite_by_id = {satellite.id: satellite for satellite in satellites}
    station_by_id = {
        station.id: station for station in resource_state.stations if station.enabled
    }
    antenna_by_id = {
        antenna.id: antenna
        for antenna in resource_state.antennas
        if antenna.enabled and antenna.station_id in station_by_id
    }
    tracks = {
        item["satellite_id"]: item["points"] for item in scene.get("tracks", [])
    }
    rows = (weather_snapshot or {}).get("hours", {}) if weather_enabled else {}
    station_weather: dict[str, list[tuple[datetime, datetime, dict]]] = {}
    for station_id, records in rows.items():
        station_weather[station_id] = [
            (
                parse_utc(record["start_utc"]),
                parse_utc(record["end_utc"]),
                record,
            )
            for record in records
        ]

    try:
        rain_height_km = float(os.getenv("SATMODB_RAIN_HEIGHT_KM", "5"))
    except ValueError:
        rain_height_km = 5.0

    station_geometry = {}
    for station_id, station in station_by_id.items():
        ecef, geo = _geodetic_to_ecef(
            station.lat_deg, station.lon_deg, station.altitude_m
        )
        outages = [
            (
                int((parse_utc(item.start_utc) - start).total_seconds()),
                int((parse_utc(item.end_utc) - start).total_seconds()),
            )
            for item in station.outage_intervals
        ]
        station_geometry[station_id] = {
            "ecef": ecef,
            "geo": geo,
            "outages": outages,
            "horizon": station.horizon_mask,
        }

    # Per-minute wind blocks for every antenna.  This mirrors WeatherPlanner:
    # missing weather is protection, not permission.
    wind_blocked: dict[str, list[tuple[int, int]]] = {}
    antenna_buffer_s: dict[str, float] = {
        antenna_id: float(antenna.prep_time_s) + float(antenna.settle_time_s)
        for antenna_id, antenna in antenna_by_id.items()
    }
    for antenna_id, antenna in antenna_by_id.items():
        station_rows = rows.get(antenna.station_id, [])
        if weather_enabled:
            if station_rows:
                blocks = wind_blocks(antenna, station_rows, start)
            else:
                buffer_s = math.ceil(antenna_buffer_s[antenna_id])
                blocks = [(-buffer_s, count * STEP_S, "wind_missing")]
            wind_blocked[antenna_id] = _recovery_blocks(
                [(left, right) for left, right, _ in blocks],
                antenna_buffer_s[antenna_id],
            )
        else:
            wind_blocked[antenna_id] = []

    mode_ka: dict[tuple[str, int], set[str]] = defaultdict(set)
    mode_s: dict[tuple[str, int], set[str]] = defaultdict(set)
    geom_ka: dict[tuple[str, int], set[str]] = defaultdict(set)
    geom_s: dict[tuple[str, int], set[str]] = defaultdict(set)
    options: dict[tuple[str, str, str, int], LinkOption] = {}

    # Cache station elevation/azimuth per satellite/station/minute.
    sample_angles: dict[tuple[str, str], list[tuple[float, float, float]]] = {}
    for satellite in satellites:
        points = tracks.get(satellite.id, [])
        for station_id, station in station_by_id.items():
            geometry = station_geometry[station_id]
            rows_angles = []
            for point in points[:count + 1]:
                elevation, azimuth = _local_angles_deg(
                    (point[0], point[1], point[2]),
                    geometry["ecef"],
                    geometry["geo"],
                )
                horizon = _horizon_elevation_deg(azimuth, geometry["horizon"])
                rows_angles.append((elevation, azimuth, horizon,))
            sample_angles[(satellite.id, station_id)] = rows_angles

    outage_by_antenna = {
        antenna.id: _recovery_blocks(
            [
                (
                    int((parse_utc(item.start_utc) - start).total_seconds()),
                    int((parse_utc(item.end_utc) - start).total_seconds()),
                )
                for item in antenna.unavailable_intervals
            ],
            antenna_buffer_s[antenna.id],
        )
        for antenna in antenna_by_id.values()
    }
    station_outages_by_antenna = {
        antenna.id: _recovery_blocks(
            station_geometry[antenna.station_id]["outages"],
            antenna_buffer_s[antenna.id],
        )
        for antenna in antenna_by_id.values()
    }

    # Station rain and equipment availability do not depend on the satellite.
    # Evaluate them once per site/dish per minute, even for a large constellation.
    blocked = {aid: wind_blocked[aid] + station_outages_by_antenna[aid] + outage_by_antenna[aid]
               for aid in antenna_by_id}
    for minute in range(count):
        moment = start + timedelta(seconds=minute * STEP_S)
        weather_at = {sid: _rain_at(rows, moment) for sid, rows in station_weather.items()}
        unavailable = {aid for aid, intervals in blocked.items()
                       if intervals and _blocked(intervals, minute * STEP_S, (minute + 1) * STEP_S)}
        for satellite in satellites:
            for antenna in antenna_by_id.values():
                station_id = antenna.station_id
                allowed = antenna.allowed_satellite_ids
                if allowed and satellite.id not in allowed and satellite.code not in allowed:
                    continue
                elevation, azimuth, horizon = sample_angles[(satellite.id, station_id)][minute]
                station = station_by_id[station_id]
                weather_row = weather_at.get(station_id)
                mode_blocked = antenna.id in unavailable

                for band in ("Ka", "S"):
                    config = antenna.ka if band == "Ka" else antenna.s
                    if config is None:
                        continue
                    band_ok = (
                        elevation >= max(config.min_elevation_deg, horizon)
                        and elevation <= antenna.max_elevation_deg
                        and _azimuth_allowed(
                            azimuth, antenna.azimuth_min_deg, antenna.azimuth_max_deg
                        )
                    )
                    if not band_ok:
                        continue

                    if band == "Ka":
                        geom_ka[(satellite.id, minute)].add(antenna.id)
                    else:
                        geom_s[(satellite.id, minute)].add(antenna.id)

                    if mode_blocked:
                        continue

                    if band == "Ka":
                        if weather_enabled:
                            if weather_row is None or weather_row.get("rain") is None:
                                continue
                            rate, loss, margin = ka_link(
                                config,
                                weather_row.get("rain"),
                                elevation,
                                station.altitude_m,
                                rain_height_km,
                            )
                            if rate <= 0:
                                continue
                        else:
                            rate = float(config.max_data_rate_mbps)
                            loss, margin = 0.0, float(config.clear_sky_margin_db)
                        quality = ka_quality(
                            elevation,
                            config.min_elevation_deg,
                            margin,
                            config.clear_sky_margin_db,
                            config.min_remaining_margin_db,
                            rate,
                            config.max_data_rate_mbps,
                        )
                        optimization_quality = (
                            quality
                            if high_elevation_enabled
                            else ka_quality(
                                elevation,
                                config.min_elevation_deg,
                                margin,
                                config.clear_sky_margin_db,
                                config.min_remaining_margin_db,
                                rate,
                                config.max_data_rate_mbps,
                                elevation_weight=0.0,
                                margin_weight=0.35,
                                rate_weight=0.25,
                            )
                        )
                        mode_ka[(satellite.id, minute)].add(antenna.id)
                        data_gb = rate * STEP_S / 8000.0
                    else:
                        rate = 0.0
                        loss, margin = None, None
                        quality = s_quality(elevation, config.min_elevation_deg)
                        optimization_quality = quality if high_elevation_enabled else 0.5
                        mode_s[(satellite.id, minute)].add(antenna.id)
                        data_gb = 0.0

                    options[(satellite.id, antenna.id, band, minute)] = LinkOption(
                        satellite_id=satellite.id,
                        antenna_id=antenna.id,
                        station_id=station_id,
                        band=band,
                        minute=minute,
                        elevation_deg=round(elevation, 3),
                        quality=quality,
                        optimization_quality=optimization_quality,
                        rate_mbps=round(rate, 3),
                        loss_db=None if loss is None else round(loss, 3),
                        margin_db=None if margin is None else round(margin, 3),
                        data_gb_per_minute=round(data_gb, 6),
                    )

    # Acquisition and release occupy the antenna outside payload time. A
    # contact must fit in the available RF window, including at day edges.
    # Keep minutes across midnight in the same window.
    if any(s.link_setup_s or s.link_teardown_s for s in satellites):
        initial = (initial_state or {}).get("antennas", {})
        for key in list(options):
            sid, aid, band, t = key
            satellite = satellite_by_id[sid]
            setup = _ceil_int(satellite.link_setup_s / STEP_S)
            release = _ceil_int(satellite.link_teardown_s / STEP_S)
            state = initial.get(aid, {})
            contacts = (initial_state or {}).get("contacts", {})
            prior = contacts.get(sid, {}).get(aid, {}).get(band)
            continuing = (prior is not None and prior["idle_minutes"] == 0) if contacts else (
                state.get("satellite_id") == sid and state.get("idle_s") == 0
            )
            # Check the raw RF candidates; pruning one edge must not cascade.
            if all((sid, aid, band, j) in options
                   for j in range(max(0, t - setup) if continuing else t - setup,
                                  t + release + 1)):
                continue
            (mode_ka if band == "Ka" else mode_s)[sid, t].discard(aid)
        options = {key: option for key, option in options.items()
                   if key[1] in (mode_ka if key[2] == "Ka" else mode_s)[key[0], key[3]]}

    # A satellite-minute is a coverage opportunity only if the 2 Ka + 1 S
    # requirement can be met.  This is resource-capability availability, not a
    # claim that competing satellites can all be served at once.
    mode_opportunity: dict[tuple[str, str], int] = defaultdict(int)
    geometry_opportunity: dict[tuple[str, str], int] = defaultdict(int)
    minute_day = [
        (start + timedelta(seconds=minute * STEP_S)).astimezone(BEIJING).date().isoformat()
        for minute in range(count)
    ]
    days = sorted(set(minute_day))
    day_minutes = {day: minute_day.count(day) for day in days}
    for satellite in satellites:
        for minute in range(count):
            day = minute_day[minute]
            if _satisfies(
                len(mode_ka.get((satellite.id, minute), set())),
                len(mode_s.get((satellite.id, minute), set())),
            ):
                mode_opportunity[(satellite.id, day)] += 1
            if _satisfies(
                len(geom_ka.get((satellite.id, minute), set())),
                len(geom_s.get((satellite.id, minute), set())),
            ):
                geometry_opportunity[(satellite.id, day)] += 1

    # Drop link options for minutes at which the satellite cannot complete the
    # 2Ka+1S bundle.  This is the main variable-count reduction.
    valid_minutes = {
        (satellite.id, minute)
        for satellite in satellites
        for minute in range(count)
        if _satisfies(
            len(mode_ka.get((satellite.id, minute), set())),
            len(mode_s.get((satellite.id, minute), set())),
        )
    }
    mode_max_run: dict[tuple[str, str], int] = defaultdict(int)
    for satellite in satellites:
        current_day: str | None = None
        run = 0
        for minute in range(count):
            day = minute_day[minute]
            if day != current_day:
                current_day = day
                run = 0
            if (satellite.id, minute) in valid_minutes:
                run += 1
                mode_max_run[(satellite.id, day)] = max(
                    mode_max_run[(satellite.id, day)], run
                )
            else:
                run = 0
    options = {
        key: option
        for key, option in options.items()
        if (key[0], key[3]) in valid_minutes
    }
    return PreparedLinks(
        options=options,
        satellites=satellites,
        days=days,
        day_minutes=day_minutes,
        mode_opportunity=dict(mode_opportunity),
        geometry_opportunity=dict(geometry_opportunity),
        mode_max_run=dict(mode_max_run),
        minute_day=minute_day,
        satellite_by_id=satellite_by_id,
        station_by_id=station_by_id,
        antenna_by_id=antenna_by_id,
        angles=sample_angles,
    )


def _day_demand_s(daily_min_link_s: int, day_minutes: int) -> int:
    if daily_min_link_s <= 0:
        return 0
    if day_minutes >= 1440:
        return int(daily_min_link_s)
    return int(math.ceil(daily_min_link_s * day_minutes / 1440))


def _plan_objective_vector(plan: dict) -> tuple[float, ...]:
    """Use the scan's four optimization units, otherwise the legacy plan metrics."""
    metrics = plan.get("metrics") or {}
    if "coverage_weighted_quality" in metrics:
        return (metrics["total_coverage_s"],
                metrics["coverage_weighted_quality"] if plan.get("quality_enabled", True) else 0,
                metrics["opportunity_permille"], metrics["optimization_data_mb"])
    return (
        float(metrics.get("total_coverage_s") or 0),
        float(metrics.get("average_quality") or 0),
        float(metrics.get("fairness") or 0),
        float(metrics.get("worst_satisfaction_ratio") or 0),
        float(metrics.get("data_volume_gb") or 0),
        -float(metrics.get("total_gap_s") or 0),
        -float((metrics.get("total_switch_count") or 0) + len(plan.get("antenna_segments") or [])),
    )


def _dominates(left: dict, right: dict) -> bool:
    a = _plan_objective_vector(left)
    b = _plan_objective_vector(right)
    return all(x >= y for x, y in zip(a, b)) and any(x > y for x, y in zip(a, b))


def _recommended_plan_key(plan: dict) -> tuple[float, float, float, float, float, float]:
    """Choose the displayed plan by demand guarantee first, then coverage."""
    metrics = plan.get("metrics") or {}
    return (
        float(metrics.get("worst_satisfaction_ratio") or 0),
        -float(metrics.get("total_gap_s") or 0),
        float(metrics.get("satisfied_satellite_days") or 0),
        float(metrics.get("total_coverage_s") or 0),
        -float((metrics.get("total_switch_count") or 0) + len(plan.get("antenna_segments") or [])),
        float(metrics.get("average_quality") or 0),
    )


def _recommended_front_plan(plans: list[dict]) -> dict:
    """Pick a display plan from a front by normalized distance to the ideal.

    This is a recommendation, not a Pareto ordering: every returned point is
    still kept in the frontier. Constant dimensions are ignored so they cannot
    distort the knee point.
    """
    if not plans:
        raise ValueError("empty frontier")
    vectors = [_plan_objective_vector(plan) for plan in plans]
    width = len(vectors[0])
    lows = [min(row[i] for row in vectors) for i in range(width)]
    highs = [max(row[i] for row in vectors) for i in range(width)]
    spans = [highs[i] - lows[i] for i in range(width)]
    best = None
    best_score = None
    for plan, row in zip(plans, vectors):
        squared = 0.0
        for value, low, span in zip(row, lows, spans):
            if span > 0:
                squared += (1.0 - (value - low) / span) ** 2
        if best_score is None or squared < best_score:
            best, best_score = plan, squared
    best["recommendation"] = {
        "method": "normalized_distance_to_ideal",
        "objective": "knee_of_returned_front",
        "frontier_size": len(plans),
        "weights": "equal_on_nonconstant_objectives",
    }
    return best


def _max_guard(antenna) -> int:
    """Conservative search radius, in minutes, for a single change of target."""
    span = antenna.azimuth_max_deg - antenna.azimuth_min_deg
    az_range = 180 if span == 360 else span
    return _ceil_int((max(antenna.prep_time_s, az_range / antenna.az_slew_deg_s,
                          90 / antenna.el_slew_deg_s) + antenna.settle_time_s) / STEP_S)


def _switch_seconds(antenna, source, target) -> int:
    # Both axes move concurrently. Only full-circle mounts may cross north.
    delta = abs(source[1] - target[1])
    if antenna.azimuth_min_deg == 0 and antenna.azimuth_max_deg == 360:
        delta = min(delta, 360 - delta)
    return _ceil_int(max(antenna.prep_time_s, delta / antenna.az_slew_deg_s,
                         abs(source[0] - target[0]) / antenna.el_slew_deg_s)
                     + antenna.settle_time_s)


def station_signature(links):
    """Compare band assignments, retaining multiplicity but ignoring antenna order."""
    return tuple(sorted((link["band"], link["station_id"]) for link in links))


def _handover_validation(
    selected_x: dict[tuple[str, str, str, int], bool],
    prepared: PreparedLinks,
) -> dict[str, Any]:
    """Check exact-second preparation margins against the minute assignments."""
    per_antenna: dict[str, dict[int, set[str]]] = defaultdict(lambda: defaultdict(set))
    for (satellite_id, antenna_id, _band, minute), selected in selected_x.items():
        if selected:
            per_antenna[antenna_id][minute].add(satellite_id)
    violations = []
    minimum_gap = None
    handovers = 0
    for antenna_id, by_minute in per_antenna.items():
        minute_rows = sorted(
            (minute, next(iter(satellites)))
            for minute, satellites in by_minute.items()
            if satellites
        )
        runs: list[tuple[str, int, int]] = []
        for minute, satellite_id in minute_rows:
            if runs and runs[-1][0] == satellite_id and runs[-1][2] == minute:
                runs[-1] = (satellite_id, runs[-1][1], minute + 1)
            else:
                runs.append((satellite_id, minute, minute + 1))
        antenna = prepared.antenna_by_id[antenna_id]
        for previous, current in zip(runs, runs[1:]):
            if previous[0] == current[0]:
                continue
            required_s = _switch_seconds(
                antenna, prepared.angles[previous[0], antenna.station_id][previous[2]],
                prepared.angles[current[0], antenna.station_id][current[1]],
            )
            required_s += (prepared.satellite_by_id[previous[0]].link_teardown_s
                           + prepared.satellite_by_id[current[0]].link_setup_s)
            gap_s = (current[1] - previous[2]) * STEP_S
            handovers += 1
            minimum_gap = gap_s if minimum_gap is None else min(minimum_gap, gap_s)
            if gap_s < required_s:
                violations.append(
                    {
                        "antenna_id": antenna_id,
                        "from_satellite_id": previous[0],
                        "to_satellite_id": current[0],
                        "gap_s": gap_s,
                        "required_s": required_s,
                    }
                )
    return {
        "handover_count": handovers,
        "min_handover_gap_s": minimum_gap,
        "violations": violations,
        "basis": "teardown + max(prep, azimuth slew, elevation slew) + settle + setup",
    }


class CoverageModel:
    def __init__(
        self,
        prepared: PreparedLinks,
        *,
        start: datetime,
        hours: int,
        weather_enabled: bool,
        weather_snapshot: dict | None,
        scene: dict,
        method: str,
        epsilon: float,
        min_link_duration_s: int,
        max_solver_seconds: float,
        baseline_max_solver_seconds: float | None = None,
        weights: dict[str, float] | None = None,
        daily_requirements: dict[tuple[str, str], int] | None = None,
        high_elevation_requirements: dict[tuple[str, str], int] | None = None,
        high_elevation_thresholds: dict[tuple[str, str], float] | None = None,
        quality_enabled: bool = True,
        fairness_enabled: bool = True,
        high_elevation_enabled: bool = True,
        continuity_enabled: bool = True,
        allow_cross_station: bool = True,
        initial_state: dict | None = None,
        locked_assignments: dict[str, list[dict]] | None = None,
        continuous_daily_requirement: bool = False,
        min_station_dwell_s: int = 300,
        max_station_switches_per_satellite_day: int | None = 4,
        skip_coverage_phase: bool = False,
        relay: dict | None = None,
        relay_context: dict | None = None,
        fixed_reference: bool = False,
        independent: bool = False,
        best_effort: bool = False,
        nsga_population: int | None = None,
        nsga_generations: int | None = None,
        random_seed: int = 13,
    ) -> None:
        self.prepared = prepared
        self.start = start
        self.hours = hours
        self.weather_enabled = weather_enabled
        self.weather_snapshot = weather_snapshot
        self.scene = scene
        self.method = method
        self.epsilon = epsilon
        self.min_link_duration_s = max(60, int(min_link_duration_s))
        self.max_solver_seconds = max(1.0, float(max_solver_seconds))
        self.baseline_max_solver_seconds = max(
            1.0,
            float(
                baseline_max_solver_seconds
                if baseline_max_solver_seconds is not None
                else max_solver_seconds
            ),
        )
        self.weights = dict(weights or {})
        self.daily_requirements = dict(daily_requirements or {})
        self.high_elevation_requirements = dict(high_elevation_requirements or {})
        self.high_elevation_thresholds = dict(high_elevation_thresholds or {})
        self.quality_enabled = quality_enabled
        self.fairness_enabled = fairness_enabled
        self.high_elevation_enabled = high_elevation_enabled
        self.continuity_enabled = continuity_enabled
        self.allow_cross_station = allow_cross_station
        self.initial_state = dict(initial_state or {})
        self.locked_assignments = dict(locked_assignments or {})
        self.min_station_dwell_s = min_station_dwell_s
        self.seed_solver = None
        # Day plans always guarantee a single contact. A replan can have just
        # minutes left and must still enforce the parent plan's daily rule.
        self.single_daily_contact = hours >= 24 or bool(self.initial_state.get("single_daily_contact"))
        self.continuous_daily_requirement = self.single_daily_contact or continuous_daily_requirement
        self.coverage_phase = None
        self.max_station_switches_per_satellite_day = max_station_switches_per_satellite_day
        self.skip_coverage_phase = skip_coverage_phase
        self.fixed_reference = fixed_reference
        self.relay = relay
        self.best_effort = best_effort
        self.service_phases = []
        self.relay_context = relay_context
        self.continuity_required_days: set[tuple[str, str]] = set()
        self.continuity_constrained_days: set[tuple[str, str]] = set()
        self.nsga_cache: dict[tuple[int, ...], dict[str, Any]] = {}
        self.last_weighted_weights: dict[str, float] = {}
        self.last_weighted_coefficients: dict[str, int] = {}
        self.last_weighted_scale = OBJECTIVE_SCALE
        self.random_seed = random_seed
        self.nsga_population = self.nsga_generations = 0
        self.evolution = None
        self.epsilon_slack = 0
        # Frozen suffixes and short, partial-day queries keep their prior scope.
        self.pareto_losses = (epsilon_grid.LOSS_BPS if method == "pareto_scan"
                              and hours in (24, 48, 72) and not (initial_state or locked_assignments
                              or relay_context or skip_coverage_phase) else (0,))
        self.ratio_seed = None
        if method in {"nsga2", "nsga3"}:
            self.nsga_population = nsga_population or 6
            self.nsga_generations = nsga_generations or 3
        self.model = None if independent else cp_model.CpModel()
        self.x: dict[tuple[str, str, str, int], cp_model.IntVar] = {}
        self.x_by_satellite_band_minute: dict[
            tuple[str, str], dict[int, list[cp_model.IntVar]]
        ] = defaultdict(lambda: defaultdict(list))
        self.u: dict[tuple[str, str, int], cp_model.IntVar] = {}
        self.y: dict[tuple[str, int], cp_model.IntVar] = {}
        self.high_y: dict[tuple[str, int], cp_model.IntVar] = {}
        self.start_vars: dict[tuple[str, int], cp_model.IntVar] = {}
        self.coverage: dict[tuple[str, str], cp_model.IntVar] = {}
        self.gap: dict[tuple[str, str], cp_model.IntVar] = {}
        self.demand: dict[tuple[str, str], int] = {}
        self.high_coverage: dict[tuple[str, str], cp_model.IntVar] = {}
        self.high_gap: dict[tuple[str, str], cp_model.IntVar] = {}
        self.high_demand: dict[tuple[str, str], int] = {}
        self.worst: cp_model.IntVar | None = None
        self.fairness: cp_model.IntVar | None = None
        self.quality_expr = 0
        self.data_expr = 0
        self.antenna_assignment_expr = 0
        self.coverage_expr = 0
        self.gap_expr = 0
        self.start_expr = 0
        self.last_status: int | None = None
        self.good_status: int | None = None
        self.frontier_entries: list[dict[str, Any]] = []
        self.intervals = None
        self.duration_cache = None
        self.deadline = None
        self.solve_calls = 0
        if independent:
            self.nsga_population = nsga_population or 66
            self.nsga_generations = nsga_generations or 40
            return
        self._max_rate_units = max((round(v.rate_mbps * STEP_S / 8) for v in prepared.options.values()), default=1)
        full_days = (hours in (24, 48, 72) and len(prepared.minute_day) == hours * 60
                     and len(prepared.days) * 24 == hours
                     and all(prepared.day_minutes[day] == 1440 for day in prepared.days)
                     and not (self.initial_state or self.locked_assignments))
        replan = ReplanIntervals.supports(self, MIN_DAILY_CONTACT_S)
        if self.relay:
            self.max_solver_seconds = self.baseline_max_solver_seconds
            self.intervals = RelayIntervals(self, STEP_S, MIN_DAILY_CONTACT_S, _switch_seconds,
                                            link_priority_band_weights, _max_guard)
        elif ((full_days or replan) and not self.skip_coverage_phase
                and all(s.link_setup_s + s.link_teardown_s > 0 for s in prepared.satellites)
                and all(_max_guard(a) * STEP_S + max(s.link_setup_s for s in prepared.satellites)
                        + max(s.link_teardown_s for s in prepared.satellites) < MIN_DAILY_CONTACT_S
                        for a in prepared.antenna_by_id.values())):
            # The compact solver shares the user budget across the whole
            # horizon. Only the generic minute model needs time scaling.
            self.max_solver_seconds = min(self.max_solver_seconds, self.baseline_max_solver_seconds)
            formulation = ReplanIntervals if replan else DailyIntervals
            self.intervals = formulation(self, STEP_S, MIN_DAILY_CONTACT_S, _switch_seconds,
                                         link_priority_band_weights, _max_guard)
        else:
            self._build()

    def high_elevation_threshold(self, satellite, day: str) -> float:
        return float(
            self.high_elevation_thresholds.get(
                (satellite.id, day),
                getattr(satellite, "high_elevation_min_deg", 30.0) or 0.0,
            )
        )

    def _build(self) -> None:
        prepared = self.prepared
        options = prepared.options
        satellites = prepared.satellites
        days = prepared.days
        day_minutes = prepared.day_minutes
        day_for = prepared.minute_day
        minute_count = len(day_for)

        # Feasible link variables.
        for (satellite_id, antenna_id, band, minute), option in options.items():
            self.x[(satellite_id, antenna_id, band, minute)] = self.model.NewBoolVar(
                f"x_{satellite_id}_{antenna_id}_{band}_{minute}"
            )
            self.x_by_satellite_band_minute[(satellite_id, band)][minute].append(
                self.x[(satellite_id, antenna_id, band, minute)]
            )
            occupancy = satellite_id, antenna_id, minute
            if occupancy in self.u:
                self.u[occupancy] = self.model.new_bool_var("")
            else:
                self.u[occupancy] = self.x[satellite_id, antenna_id, band, minute]
            satellite = self.prepared.satellite_by_id[satellite_id]
            ka_weight, s_weight = link_priority_band_weights(satellite)
            band_weight = ka_weight if band == "Ka" else s_weight
            self.quality_expr += self.x[(satellite_id, antenna_id, band, minute)] * int(
                round(option.optimization_quality * 1000 * band_weight)
            )
            if option.rate_mbps > 0:
                # 0.001 GB units; keeps the weighted sum integral.
                self.data_expr += self.x[
                    (satellite_id, antenna_id, band, minute)
                ] * int(round(option.rate_mbps * STEP_S / 8.0))

        by_antenna_minute = defaultdict(list)
        for (sat, antenna_id, minute), variable in self.u.items():
            links = [self.x[sat, antenna_id, band, minute] for band in ("Ka", "S")
                     if (sat, antenna_id, band, minute) in self.x]
            if len(links) > 1:
                self.model.AddMaxEquality(variable, links)
            by_antenna_minute[antenna_id, minute].append(variable)
        for variables in by_antenna_minute.values():
            if len(variables) > 1:
                self.model.AddAtMostOne(variables)

        # Only a change of target on the same physical antenna needs setup.
        # For the extra slew margin, exclude a pair only if the intervening
        # slots are idle: an intervening track has its own departure pointing.
        initial = self.initial_state.get("antennas", {})
        max_release = max((item.link_teardown_s for item in satellites), default=0)
        for (sat, aid, minute), current in self.u.items():
            antenna = prepared.antenna_by_id[aid]
            station = antenna.station_id
            setup = prepared.satellite_by_id[sat].link_setup_s
            fixed = antenna.prep_time_s + antenna.settle_time_s
            limit = min(minute_count, _max_guard(antenna) + _ceil_int((max_release + setup) / STEP_S))
            target = prepared.angles[sat, station][minute]
            state = initial.get(aid)
            if state and state.get("satellite_id") != sat and minute < limit:
                source = state.get("pointing")
                remaining = state.get("remaining_prep_s", 0)
                if source is not None:
                    remaining = _switch_seconds(antenna, source, target) - state["idle_s"]
                remaining += state.get("teardown_s", 0) + setup
                if minute * STEP_S < remaining:
                    self.model.Add(current == 0)
            elif state and state.get("satellite_id") == sat:
                if 0 < state["idle_s"] + minute * STEP_S < state["teardown_s"] + setup:
                    previous = self.u.get((sat, aid, minute - 1))
                    if previous is None:
                        self.model.add(current == 0)
                    else:
                        self.model.add_implication(current, previous)
            blocked = []
            for prev in range(minute - 1, max(-1, minute - limit - 1), -1):
                for other in satellites:
                    prior = self.u.get((other.id, aid, prev))
                    if prior is None:
                        continue
                    gap = (minute - prev - 1) * STEP_S
                    overhead = other.link_teardown_s + setup
                    if other.id == sat:
                        if 0 < gap < overhead:
                            # Gaps in one antenna's contact need a fresh
                            # release/acquisition. Continuous use pays neither.
                            middle = self.u.get((sat, aid, prev + 1))
                            self.model.add_bool_or([prior.Not(), current.Not(),
                                                    middle if middle is not None else False])
                        continue
                    if gap < fixed + overhead:
                        blocked.append(prior.Not())
                    elif gap < overhead + _switch_seconds(
                        antenna, prepared.angles[other.id, station][prev + 1], target
                    ):
                        self.model.AddBoolOr([prior.Not(), current.Not()] + [
                            v for t in range(prev + 1, minute)
                            for v in by_antenna_minute.get((aid, t), ())
                        ])
            if blocked:
                self.model.AddBoolAnd(blocked).OnlyEnforceIf(current)

        # y covers a satellite only when the exact 2 Ka + 1 S bundle is
        # assigned.  Extra partially served links never count.
        for satellite in satellites:
            for minute in range(minute_count):
                y = self.model.NewBoolVar(f"y_{satellite.id}_{minute}")
                self.y[(satellite.id, minute)] = y
                ka_vars = self.x_by_satellite_band_minute[(satellite.id, "Ka")].get(
                    minute, []
                )
                s_vars = self.x_by_satellite_band_minute[(satellite.id, "S")].get(
                    minute, []
                )
                self.model.Add(sum(ka_vars) == 2 * y if ka_vars else y == 0)
                self.model.Add(sum(s_vars) == y if s_vars else y == 0)

        # High-elevation minutes: only minutes whose selected 2Ka+1S bundle
        # has every required link at or above the satellite's high-angle
        # threshold count toward the daily high-elevation requirement.
        high_satellites = {
            satellite.id
            for satellite in satellites
            if int(getattr(satellite, "high_elevation_min_duration_s", 0) or 0) > 0
        }
        high_satellites.update(
            sid
            for (sid, day), target in self.high_elevation_requirements.items()
            if int(target or 0) > 0
        )
        x_by_satellite_minute: dict[
            tuple[str, int], list[tuple[cp_model.IntVar, LinkOption]]
        ] = defaultdict(list)
        for key, variable in self.x.items():
            x_by_satellite_minute[(key[0], key[3])].append(
                (variable, options[key])
            )
        for satellite in satellites:
            if satellite.id not in high_satellites:
                continue
            for minute in range(minute_count):
                threshold = self.high_elevation_threshold(
                    satellite, day_for[minute]
                )
                y = self.y[(satellite.id, minute)]
                high = self.model.NewBoolVar(
                    f"high_y_{satellite.id}_{minute}"
                )
                self.high_y[(satellite.id, minute)] = high
                low_vars = [
                    variable
                    for variable, option in x_by_satellite_minute[
                        (satellite.id, minute)
                    ]
                    if option.elevation_deg < threshold
                ]
                self.model.Add(high <= y)
                for low in low_vars:
                    self.model.Add(high + low <= 1)
                self.model.Add(high >= y - sum(low_vars))

        # Replan locks: unaffected satellites keep their exact parent assignment
        # for every future minute, including explicit idle minutes.
        for satellite_id, rows in self.locked_assignments.items():
            for minute in range(minute_count):
                assignment = rows[minute] if minute < len(rows) else {}
                y = self.y.get((satellite_id, minute))
                if y is None:
                    continue
                locked_y = bool((assignment or {}).get("y"))
                self.model.Add(y == int(locked_y))
                if not locked_y:
                    continue
                locked_links = {
                    (link[0], link[1])
                    for link in (assignment or {}).get("links", [])
                }
                for variable, option in x_by_satellite_minute[satellite_id, minute]:
                    self.model.Add(variable == int((option.antenna_id, option.band) in locked_links))

        if not self.allow_cross_station:
            links_by_station: dict[
                tuple[str, int, str], list[cp_model.IntVar]
            ] = defaultdict(list)
            for key, variable in self.x.items():
                satellite_id, _antenna_id, _band, minute = key
                station_id = options[key].station_id
                links_by_station[(satellite_id, minute, station_id)].append(variable)
            stations_by_sat_minute: dict[tuple[str, int], list[str]] = defaultdict(list)
            for satellite_id, minute, station_id in links_by_station:
                stations_by_sat_minute[(satellite_id, minute)].append(station_id)
            for (satellite_id, minute), station_ids in stations_by_sat_minute.items():
                y = self.y[(satellite_id, minute)]
                station_vars = []
                for station_id in sorted(set(station_ids)):
                    variable = self.model.NewBoolVar(
                        f"station_{satellite_id}_{station_id}_{minute}"
                    )
                    station_vars.append(variable)
                    for link_variable in links_by_station[
                        (satellite_id, minute, station_id)
                    ]:
                        self.model.Add(link_variable <= variable)
                self.model.Add(sum(station_vars) == y)

        # Minimum continuous effective-link run.  This is intentionally a
        # satellite-level run: seamless station changes keep the same run.
        run_minutes = max(1, _ceil_int(self.min_link_duration_s / STEP_S))
        for satellite in satellites:
            for minute in range(minute_count):
                z = self.model.NewBoolVar(f"start_{satellite.id}_{minute}")
                self.start_vars[(satellite.id, minute)] = z
                y = self.y[(satellite.id, minute)]
                if minute == 0:
                    if satellite.id in set(
                        self.initial_state.get("active_satellites", [])
                    ):
                        # The active run began before the freeze boundary; its
                        # remaining minimum duration is already satisfied by
                        # the frozen prefix.
                        self.model.Add(z == 0)
                    else:
                        self.model.Add(z == y)
                else:
                    previous = self.y[(satellite.id, minute - 1)]
                    self.model.Add(z <= y)
                    self.model.Add(z <= 1 - previous)
                    self.model.Add(z >= y - previous)
                if minute_count - minute < run_minutes:
                    # A new run may not start when the remaining horizon is
                    # too short to demonstrate the minimum duration.
                    self.model.Add(z == 0)
                else:
                    self.model.Add(
                        sum(
                            self.y[(satellite.id, minute + offset)]
                            for offset in range(run_minutes)
                        )
                        >= run_minutes * z
                    )
                self.start_expr += z

        self._limit_antenna_contacts()
        self._limit_station_changes(x_by_satellite_minute)
        # Daily coverage, gap and satisfaction variables.
        for satellite in satellites:
            for day in days:
                indices = [
                    minute
                    for minute in range(minute_count)
                    if day_for[minute] == day
                ]
                cov = self.model.NewIntVar(
                    0, len(indices) * STEP_S, f"cov_{satellite.id}_{day}"
                )
                self.model.Add(
                    cov
                    == sum(self.y[(satellite.id, minute)] * STEP_S for minute in indices)
                )
                self.coverage[(satellite.id, day)] = cov
                nominal = int(satellite.daily_min_link_s)
                if self.single_daily_contact:
                    nominal = max(MIN_DAILY_CONTACT_S, nominal)
                else:
                    nominal = _day_demand_s(nominal, day_minutes[day])
                # Only the unfrozen balance is due when replanning.
                target = self.daily_requirements.get((satellite.id, day), nominal)
                self.demand[(satellite.id, day)] = target
                gap = self.model.NewIntVar(
                    0, max(1, target), f"gap_{satellite.id}_{day}"
                )
                self.model.AddMaxEquality(gap, [0, target - cov])
                self.gap[(satellite.id, day)] = gap
                high_target = self.high_elevation_requirements.get(
                    (satellite.id, day),
                    _day_demand_s(
                        int(
                            getattr(
                                satellite,
                                "high_elevation_min_duration_s",
                                0,
                            )
                            or 0
                        ),
                        day_minutes[day],
                    ),
                )
                self.high_demand[(satellite.id, day)] = max(0, int(high_target))
                if high_target > 0:
                    high_minutes = [
                        self.high_y[(satellite.id, minute)]
                        for minute in indices
                        if (satellite.id, minute) in self.high_y
                    ]
                    high_cov = self.model.NewIntVar(
                        0,
                        len(indices) * STEP_S,
                        f"high_cov_{satellite.id}_{day}",
                    )
                    self.model.Add(
                        high_cov
                        == sum(variable * STEP_S for variable in high_minutes)
                    )
                    self.model.Add(high_cov >= high_target)
                    self.high_coverage[(satellite.id, day)] = high_cov
                    high_gap = self.model.NewIntVar(
                        0,
                        high_target,
                        f"high_gap_{satellite.id}_{day}",
                    )
                    self.model.AddMaxEquality(high_gap, [0, high_target - high_cov])
                    self.high_gap[(satellite.id, day)] = high_gap
                if self.single_daily_contact:
                    key = (satellite.id, day)
                    self.continuity_required_days.add(key)
                    self.continuity_constrained_days.add(key)
                    self.model.add(cov >= target)
                    # In the daily slice, count a contact crossing midnight
                    # once. During a replan the frozen prefix may have used
                    # that one start already, so only continuation is allowed.
                    starts = [self.start_vars[satellite.id, i] for i in indices]
                    if day in self.initial_state.get("started_days", {}).get(satellite.id, []):
                        self.model.add(sum(starts) == 0)
                    else:
                        self.model.add(self.y[satellite.id, indices[0]] + sum(starts[1:]) <= 1)
                elif self.continuous_daily_requirement and target > 0:
                    self.continuity_required_days.add((satellite.id, day))
                    required_minutes = _ceil_int(target / STEP_S)
                    if (
                        required_minutes > 1
                        and required_minutes <= len(indices)
                        and prepared.mode_max_run.get((satellite.id, day), 0)
                        >= required_minutes
                    ):
                        prefix = [0]
                        for position, minute in enumerate(indices):
                            prefix_var = self.model.NewIntVar(
                                0,
                                position + 1,
                                f"cont_prefix_{satellite.id}_{day}_{position}",
                            )
                            self.model.Add(
                                prefix_var
                                == prefix[-1] + self.y[(satellite.id, minute)]
                            )
                            prefix.append(prefix_var)
                        windows = []
                        for start in range(len(indices) - required_minutes + 1):
                            window = self.model.NewIntVar(
                                0,
                                required_minutes,
                                f"cont_window_{satellite.id}_{day}_{start}",
                            )
                            self.model.Add(
                                window
                                == prefix[start + required_minutes] - prefix[start]
                            )
                            windows.append(window)
                        longest = self.model.NewIntVar(
                            0,
                            required_minutes,
                            f"cont_longest_{satellite.id}_{day}",
                        )
                        self.model.AddMaxEquality(longest, windows)
                        self.model.Add(longest >= required_minutes)
                        self.continuity_constrained_days.add((satellite.id, day))
                self.coverage_expr += cov
                self.gap_expr += gap

        eligible_ratios: list[tuple[str, str, int]] = []
        for (satellite_id, day), target in self.demand.items():
            if target <= 0:
                continue
            if prepared.mode_opportunity.get((satellite_id, day), 0) <= 0:
                continue
            eligible_ratios.append((satellite_id, day, target))
        if eligible_ratios:
            self.worst = self.model.NewIntVar(0, 1000, "worst_satisfaction")
            for satellite_id, day, target in eligible_ratios:
                fulfilled = self.model.NewIntVar(
                    0, target, f"fulfilled_{satellite_id}_{day}"
                )
                self.model.AddMinEquality(
                    fulfilled, [self.coverage[(satellite_id, day)], target]
                )
                self.model.Add(self.worst * target <= fulfilled * 1000)
        else:
            self.worst = self.model.NewIntVar(1000, 1000, "worst_satisfaction")

        fairness_pairs = [
            (satellite_id, day, opportunity)
            for (satellite_id, day), opportunity in prepared.mode_opportunity.items()
            if opportunity > 0
        ]
        if self.fairness_enabled and fairness_pairs:
            self.fairness = self.model.NewIntVar(0, 1000, "fairness")
            for satellite_id, day, opportunity in fairness_pairs:
                self.model.Add(
                    self.fairness * opportunity * STEP_S
                    <= self.coverage[(satellite_id, day)] * 1000
                )

    def _limit_antenna_contacts(self):
        """One contact is a continuous run of a particular satellite/antenna/band.

        A continuous satellite-level bundle can hide many short individual runs.
        A rising edge must cover the full dwell and follow a real off interval.
        Never count an antenna already in use at a replan boundary as a new one.
        """
        dwell = _ceil_int(self.min_station_dwell_s / STEP_S)
        history = self.initial_state.get("contacts", {})
        horizon = len(self.prepared.minute_day)
        starts = []
        for (sid, aid, band, t), current in self.x.items():
            if sid in self.locked_assignments:
                continue
            prior = history.get(sid, {}).get(aid, {}).get(band)
            idle = prior["idle_minutes"] if prior else None
            if t == 0 and idle == 0:
                continue
            prev = self.x.get((sid, aid, band, t - 1))
            tail = [self.x.get((sid, aid, band, j)) for j in range(t + 1, min(t + dwell, horizon))]
            if (t + dwell > horizon or any(v is None for v in tail)
                    or (idle is not None and idle + t < dwell)):
                # A short window may finish an existing contact but may not
                # initiate a new one, even at the end of the planning horizon.
                if prev is None:
                    self.model.add(current == 0)
                else:
                    self.model.add_implication(current, prev)
                continue
            sat = self.prepared.satellite_by_id[sid]
            if sat.link_setup_s + sat.link_teardown_s:
                # Break before make. All three legs of a continuous bundle
                # must stay in place until the satellite actually disconnects.
                start = self.start_vars[sid, t]
                if prev is None:
                    self.model.add_implication(current, start)
                else:
                    self.model.add_bool_or([current.Not(), prev, start])
                trigger = [current, start]
            elif prev is None:
                start = current
                starts.append(start)
                trigger = start
            else:
                start = self.model.new_bool_var("")
                self.model.add_bool_or([current.Not(), prev, start])
                tail.extend((current, prev.Not()))
                starts.append(start)
                trigger = start
            for j in range(max(0, t - dwell), t - 1):
                recent = self.x.get((sid, aid, band, j))
                if recent is not None:
                    tail.append(recent.Not())
            if tail:
                self.model.add_bool_and(tail).only_enforce_if(trigger)

        for sat in self.prepared.satellites:
            sid = sat.id
            if sid in self.locked_assignments:
                continue
            # Preserve any outstanding dwell at the freeze boundary, unless
            # a fault has already made that contact unavailable.
            for aid, bands in history.get(sid, {}).items():
                for band, prior in bands.items():
                    if prior["idle_minutes"] == 0:
                        for t in range(min(horizon, dwell - prior["elapsed_minutes"])):
                            link = self.x.get((sid, aid, band, t))
                            if link is None:
                                break
                            self.model.add_implication(self.y[sid, t], link)
            gap = _ceil_int((sat.link_setup_s + sat.link_teardown_s) / STEP_S)
            if not gap:
                continue
            starts.extend(3 * self.start_vars[sid, t] for t in range(horizon))
            # A new complete bundle must leave time for teardown and setup.
            last_idle = self.initial_state.get("satellites", {}).get(sid, {}).get("idle_minutes")
            for t in range(horizon):
                restart = self.start_vars[sid, t]
                if last_idle is not None and last_idle + t < gap:
                    self.model.add(restart == 0)
                elif gap > 1 and t > 1:
                    self.model.add_bool_and([
                        self.y[sid, j].Not() for j in range(max(0, t - gap), t - 1)
                    ]).only_enforce_if(restart)

        self.antenna_assignment_expr = cp_model.LinearExpr.sum(starts)

    def _limit_station_changes(self, links):
        # Each station carries 0..2 Ka and 0..1 S. A base-six digit encodes
        # these counts without labelling the interchangeable Ka links.
        indices = {sid: i for i, sid in enumerate(self.prepared.station_by_id)}
        def digit(station, band):
            block, index = divmod(indices[station], 8)  # bound coefficients
            return block, (6 ** index) * (3 if band == "S" else 1)

        days = self.prepared.minute_day
        for satellite in self.prepared.satellites:
            sid = satellite.id
            prior = self.initial_state.get("stations", {}).get(sid, {})
            previous = defaultdict(int)
            for band, station in prior.get("links", []):
                if station in indices:
                    block, value = digit(station, band)
                    previous[block] += value
            # Retain the previous allocation through idle minutes of the same
            # Beijing day. A one-minute outage cannot reset the switch budget.
            seen = bool(previous)
            changes = defaultdict(list)
            for minute, day in enumerate(days):
                midnight = minute > 0 and days[minute - 1] != day
                if midnight:
                    seen = self.y[sid, minute - 1]
                    previous = defaultdict(int)
                    for var, option in links.get((sid, minute - 1), ()):
                        block, value = digit(option.station_id, option.band)
                        previous[block] += value * var
                current = defaultdict(int)
                for var, option in links.get((sid, minute), ()):
                    block, value = digit(option.station_id, option.band)
                    current[block] += value * var
                if not current:
                    if midnight:
                        previous, seen = {}, False
                    continue
                active = self.y[sid, minute]
                if previous:
                    change = self.model.new_bool_var("")
                    for block in current.keys() | previous.keys():
                        self.model.add(current.get(block, 0) == previous.get(block, 0)).only_enforce_if(
                            [seen, active, change.Not()]
                        )
                    self.model.add_bool_and([seen, active]).only_enforce_if(change)
                    changes[day].append(change)
                if not previous or midnight:
                    previous, seen = current, active
                else:
                    memory = {}
                    for block in current.keys() | previous.keys():
                        digits = min(8, len(indices) - 8 * block)
                        last = self.model.new_int_var(0, 6 ** digits - 1, "")
                        self.model.add(last == current.get(block, 0)).only_enforce_if(active)
                        self.model.add(last == previous.get(block, 0)).only_enforce_if(active.Not())
                        memory[block] = last
                    visited = self.model.new_bool_var("")
                    self.model.add_max_equality(visited, [seen, active])
                    previous, seen = memory, visited
            for day, entries in changes.items():
                if self.max_station_switches_per_satellite_day is not None:
                    used = prior.get("changes", {}).get(day, 0)
                    self.model.add(sum(entries) <= max(0, self.max_station_switches_per_satellite_day - used))
                self.start_expr += sum(entries)

    def _set_hint(self, solver):
        # Reuse a complete feasible assignment, replacing any stale hints.
        self.model.clear_hints()
        hint = self.model.proto.solution_hint
        values = solver.response_proto.solution
        # A disposable repair clone can have extra slew indicators.
        count = min(len(values), len(self.model.proto.variables))
        hint.vars.extend(range(count))
        hint.values.extend(values if count == len(values) else list(values)[:count])

    def _seed(self):
        overhead = max(s.link_setup_s for s in self.prepared.satellites) + max(
            s.link_teardown_s for s in self.prepared.satellites
        )
        guards = {aid: min(max(_max_guard(antenna) + _ceil_int(overhead / STEP_S),
                               _ceil_int(self.min_station_dwell_s / STEP_S)), len(self.prepared.minute_day))
                  for aid, antenna in self.prepared.antenna_by_id.items()}
        selected = interval_seed(self, STEP_S, guards)
        if not selected:
            return None
        for key, var in self.x.items():
            self.model.add_hint(var, int(key in selected))
        # Certify every minute in the full model before using the interval plan.
        check = cp_model.CpSolver()
        check.parameters.num_search_workers = 1
        check.parameters.fix_variables_to_their_hinted_value = True
        check.parameters.max_time_in_seconds = min(8.0, max(3.0, self.max_solver_seconds))
        self.model.maximize(self.worst + (self.fairness if self.fairness is not None else 0)
                            - self.start_expr - self.antenna_assignment_expr)
        status = check.solve(self.model)
        self.model.clear_objective()
        self.model.clear_hints()
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return None
        self._set_hint(check)
        return check

    def _maximize_daily_duration(self):
        """Preserve the best feasible duration across all subsequent objectives."""
        best = self.seed_solver
        duration = best.value(self.coverage_expr) if best is not None else 0
        bound = None
        relaxed = self.pareto_losses[-1] > 0 or (self.method == "epsilon" and self.epsilon > 0)
        if best is not None and not relaxed:
            self.model.add(self.coverage_expr >= duration)
            # For one day with break-before-make terminals, every valid run
            # uses fixed receivers. Dropping all inter-satellite guards is a
            # relaxation. Matching its bound proves the full duration optimum.
            if (len(self.prepared.days) == 1 and not self.initial_state
                    and not self.locked_assignments
                    and all(s.link_setup_s + s.link_teardown_s for s in self.prepared.satellites)):
                bound = interval_seed(self, STEP_S, dict.fromkeys(self.prepared.antenna_by_id, 0),
                                      upper_bound=True)
            if bound == duration:
                self.coverage_phase = {"objective": "coverage", "status": "OPTIMAL",
                                       "value": duration, "upper_bound_s": bound}
                return True
        primary_started = monotonic()
        multi_day = self.intervals is not None and not self.relay and self.hours > 24 and not self.initial_state
        reused = False
        repaired = None
        conservative = None
        seed_info = {}
        if multi_day:
            solver = self.intervals.restore_duration(self)
            reused = solver is not None
        if (not reused and isinstance(self.intervals, DailyIntervals)
                and not self.initial_state and not self.locked_assignments
                and not self.fixed_reference and (multi_day or self.weather_enabled)):
            conservative = self.intervals.conservative_seed(self)
            seed_info["seed_time_s"] = round(monotonic() - primary_started, 3)
            if conservative is not None:
                seed_duration = conservative.value(self.coverage_expr)
                seed_info["seed_coverage_s"] = seed_duration
                # Keep the epsilon trade-off available to the secondary phase.
                if not relaxed:
                    self.model.add(self.coverage_expr >= seed_duration)
        if multi_day and not reused:
            repaired = self.intervals.day_bounds(self, seed=conservative)
        if conservative is not None and (
                repaired is None or repaired.value(self.coverage_expr) < seed_duration):
            repaired = conservative
            self._set_hint(repaired)
        if reused:
            status = cp_model.OPTIMAL
            self._set_hint(solver)
        elif (repaired is not None and len(self.intervals.upper_by_day) == len(self.prepared.days)
              and repaired.value(self.coverage_expr) == sum(self.intervals.upper_by_day.values())):
            # The jointly validated schedule attains every exact daily bound.
            solver, status = repaired, cp_model.OPTIMAL
            self.intervals.remember_duration(self, solver)
        else:
            limit = 7.0 if multi_day else None
            if conservative is not None:
                limit = min(7.0, max(.01, (self.deadline - monotonic()) * .65))
            if self.relay:
                limit = min(self.max_solver_seconds * .65, 3 * len(self.prepared.days))
            if self.best_effort:
                solver, status = self.intervals.recover_service(self)
            elif self.relay and self.relay.get("strategy"):
                solver, status = self.intervals.extend_service(self, limit)
            else:
                solver, status = self._run("coverage", limit=limit)
            # Keep the validated midnight repair available if the unrestricted
            # search spends its short pass exploring invalid turns.
            if repaired is not None and (
                    status == cp_model.UNKNOWN or
                    (status == cp_model.FEASIBLE and
                     solver.value(self.coverage_expr) < repaired.value(self.coverage_expr))):
                solver, status = repaired, cp_model.FEASIBLE
                seed_info["seed_fallback"] = solver is conservative
                self._set_hint(solver)
            if multi_day and self.deadline - monotonic() > 1 and status == cp_model.UNKNOWN:
                solver, status = self._run("coverage")
            if multi_day and status == cp_model.OPTIMAL:
                self.intervals.remember_duration(self, solver)
        self.coverage_phase = {"objective": "coverage", "status": self.status_name(status),
                               "time_s": round(monotonic() - primary_started, 3),
                               "duration_cache_hit": reused, **seed_info}
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            duration = solver.value(self.coverage_expr)
            floor = duration
            if self.method == "epsilon":
                if self.quality_enabled and duration > 0:
                    self.epsilon_slack = int(math.floor(duration / STEP_S * self.epsilon + 1e-9))
                floor -= self.epsilon_slack * STEP_S
                self.coverage_phase.update(coverage_max=duration, epsilon_target=floor,
                                           coverage_floor_only=True)
            if self.pareto_losses[-1]:
                floor = epsilon_grid.duration_layers(duration, self.pareto_losses)[-1][0]
                self.epsilon_slack = (duration - floor) // STEP_S
                self.coverage_phase.update(coverage_max=duration, epsilon_target=floor,
                                           coverage_floor_only=True)
            self.model.add(self.coverage_expr >= floor)
            self.seed_solver = solver
            if self.intervals:
                probe_seconds = .6
                self.intervals.add_scores(self, solver, min(self.deadline, monotonic() + probe_seconds))
            if solver is repaired and len(self.intervals.upper_by_day) == len(self.prepared.days):
                self.coverage_phase["upper_bound_s"] = sum(self.intervals.upper_by_day.values())
            elif self.relay and self.relay.get("strategy"):
                handoffs = solver.value(self.intervals.transitions)
                self.model.add(self.intervals.transitions <= handoffs)
                self.coverage_phase.update(handoffs=handoffs, policy=self.relay["strategy"])
                if self.relay.get("gain_s"):
                    self.coverage_phase["status"] = "FEASIBLE"
            elif solver is not conservative:
                self.coverage_phase["upper_bound_s"] = duration if reused else round(solver.best_objective_bound)
            # The duration solution is a valid fallback if a later objective
            # times out. The later stages must report their own solve status.
            self.good_status = None
        elif status != cp_model.UNKNOWN or best is None:
            return False
        self.coverage_phase["value"] = duration
        return True

    def _optimize(self, solver):
        self.solve_calls += 1
        if self.deadline is not None:
            budget = min(solver.parameters.max_time_in_seconds, max(.001, self.deadline - monotonic()))
            if self.intervals:
                if self.relay or self.fixed_reference:
                    solver.parameters.num_search_workers = 4 if self.fixed_reference else 8
                    solver.parameters.max_presolve_iterations = 1
                return self.intervals.optimize(self, solver, budget)
            solver.parameters.max_time_in_seconds = budget
        return solver.solve(self.model)

    def solve(self) -> dict:
        # One search budget across all days and objective stages.
        if self.single_daily_contact or self.method in {"nsga2", "nsga3"}:
            budget = self.max_solver_seconds
            if self.relay and not self.best_effort:
                budget = min(budget, (8 if self.method in {"nsga2", "nsga3", "pareto_scan"} else 5) * len(self.prepared.days))
            self.deadline = monotonic() + budget - getattr(self, "baseline_elapsed", 0)
        if len(self.x) >= 1000:
            self.seed_solver = self._seed()
        if (self.single_daily_contact and not self.skip_coverage_phase
                and not self._maximize_daily_duration()):
            solver, phases = None, [self.coverage_phase]
        elif self.method == "lexicographic":
            solver, phases = self._solve_lexicographic()
        elif self.method == "weighted_sum":
            solver, phases = self._solve_weighted(self.weights)
        elif self.method == "epsilon":
            solver, phases = self._solve_epsilon()
        elif self.method == "pareto_scan":
            solver, phases = self._solve_pareto()
        elif self.method in {"nsga2", "nsga3"}:
            solver, phases = self._solve_nsga(self.method)
        else:
            solver, phases = self._solve_lexicographic()

        if self.good_status is None and self.seed_solver is not None and self.last_status == cp_model.UNKNOWN:
            return self._build_plan(self.seed_solver, phases + [
                {"objective": "interval_seed", "status": "FEASIBLE", "fallback": True}
            ], status_override="FEASIBLE", complete_override=False)
        if solver is None or self.good_status is None:
            status = self.status_name(self.last_status)
            reason = {
                "INFEASIBLE": "当前的连续建链、高仰角、换站或资源锁定条件无法同时满足",
                "MODEL_INVALID": "调度模型校验失败，请检查设备参数和求解日志",
            }.get(status, "求解时限内未找到可行计划")
            if self.relay and status == "INFEASIBLE":
                reason = "当前接力候选无法满足连续时长、设备占用或冻结要求，请检查可用窗口、重叠时间和换站上限"
            elif self.single_daily_contact and status == "INFEASIBLE":
                reason = "无法满足每星每日仅一段、连续至少 4 小时及已配置的更高要求，请检查可见窗口、天线冲突或冻结时段"
            return {
                "schema_version": 2,
                "model": "link_coverage",
                "method": self.method,
                "start_utc": _iso(self.start),
                "end_utc": _iso(self.start + timedelta(seconds=len(self.prepared.minute_day) * STEP_S)),
                "hours": self.hours,
                "satellites": [],
                "coverage_segments": [],
                "antenna_segments": [],
                "days": [],
                "assigned": [],
                "metrics": {"total_coverage_s": 0},
                "solver": {"status": status, "phases": phases},
                "error": reason,
            }
        if self.method in {"pareto_scan", "nsga2", "nsga3"} and self.frontier_entries:
            plans = []
            seen_assignments = set()
            if self.intervals:
                variables = (
                    self.intervals.signature_variables()
                    if hasattr(self.intervals, "signature_variables")
                    else [
                        *[v for pair in self.intervals.windows.values() for v in pair],
                        *self.intervals.receivers.values(),
                    ]
                )
            for entry in self.frontier_entries:
                if self.intervals:
                    # Avoid expanding identical plans into thousands of samples.
                    signature = tuple(entry["solver"].value(v) for v in variables)
                    if signature in seen_assignments:
                        continue
                    seen_assignments.add(signature)
                plan = self._build_plan(
                    entry["solver"],
                    [entry["phase"]],
                    status_override=entry["status"],
                    complete_override=entry["complete"],
                    weights_override=entry.get("weights"),
                    coefficients_override=entry.get("coefficients"),
                    objective_scale_override=entry.get("objective_scale"),
                )
                phase = entry["phase"]
                if self.method == "pareto_scan" and "quality_ppm" in phase:
                    plan["metrics"].update(coverage_weighted_quality=phase["quality_ppm"]/1_000_000,
                                           opportunity_permille=phase["fairness_permille"],
                                           optimization_data_mb=phase["data_mb"])
                plans.append(plan)
            unique: dict[tuple[float, ...], dict] = {}
            for plan in plans:
                unique.setdefault(_plan_objective_vector(plan), plan)
            plans = list(unique.values())
            nondominated = [
                plan
                for plan in plans
                if not any(
                    _dominates(other, plan)
                    for other in plans
                    if other is not plan
                )
            ]
            if nondominated:
                plans = nondominated
            main = (
                _recommended_front_plan(plans)
                if self.method in {"pareto_scan", "nsga2", "nsga3"}
                else max(plans, key=_recommended_plan_key)
            )
            if self.method == "pareto_scan" and hasattr(self, "pareto_summary"):
                for plan in plans:
                    plan["solver"]["pareto_summary"] = self.pareto_summary
            main["_frontier_plans"] = [main, *[plan for plan in plans if plan is not main]]
            return main
        return self._build_plan(solver, phases)

    def _run(self, objective: str | None, limit=None) -> tuple[cp_model.CpSolver, int]:
        self.model.ClearObjective()
        if objective is not None:
            if objective == "worst":
                self.model.Maximize(self.worst)
            elif objective == "gap":
                self.model.Minimize(self.gap_expr)
            elif objective == "coverage":
                self.model.Maximize(self.coverage_expr)
            elif objective == "fairness":
                self.model.Maximize(self.fairness if self.fairness is not None else 0)
            elif objective == "quality":
                self.model.Maximize(self.quality_expr)
            elif objective == "mean_quality":
                q, seconds = self.quality_reference
                self.model.Maximize(self.quality_expr * seconds - q * self.coverage_expr)
            elif objective == "starts":
                self.model.Minimize(self.start_expr + self.antenna_assignment_expr)
            elif objective == "data":
                self.model.Maximize(self.data_expr)
            elif objective == "weighted":
                self.model.Maximize(self._weighted_objective({}))
            else:
                raise ValueError(f"unknown coverage objective: {objective}")
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = min(self.max_solver_seconds, limit or self.max_solver_seconds)
        solver.parameters.num_search_workers = 2 if self.hours >= 24 else 4
        if self.seed_solver is not None:
            solver.parameters.max_presolve_iterations = 1
        solver.parameters.random_seed = self.random_seed
        status = self._optimize(solver)
        self.last_status = status
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            self.good_status = status
            self._set_hint(solver)
        return solver, status

    def _solve_lexicographic(self) -> tuple[cp_model.CpSolver | None, list[dict]]:
        phases: list[dict] = []
        objectives = [] if self.single_daily_contact else ["worst", "gap", "coverage"]
        if self.continuity_enabled and (self.relay or not self.intervals or self.intervals.continuations):
            objectives.append("starts")
        if self.fairness_enabled and self.fairness is not None:
            objectives.append("fairness")
        if self.quality_enabled:
            objectives.append("quality")
        objectives.append("data")
        last_solver: cp_model.CpSolver | None = None
        for objective in objectives:
            if objective == "fairness" and self.fairness is None:
                continue
            solver, status = self._run(objective)
            phase = {
                "objective": objective,
                "status": solver.StatusName(status),
                "time_s": round(solver.WallTime(), 3),
            }
            phases.append(phase)
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                if last_solver is not None:
                    phases[-1]["fallback_to_previous_solution"] = True
                    return last_solver, phases
                return None, phases
            value = int(round(solver.ObjectiveValue()))
            phase["value"] = value
            expression = {
                "worst": self.worst,
                "gap": self.gap_expr,
                "coverage": self.coverage_expr,
                "fairness": self.fairness,
                "quality": self.quality_expr,
                "starts": self.start_expr + self.antenna_assignment_expr,
                "data": self.data_expr,
            }.get(objective)
            if expression is not None:
                self.model.Add(expression == value)
            last_solver = solver
        return last_solver, phases

    def _weighted_objective(self, weights: dict[str, float]) -> Any:
        w = {
            "demand": 30.0,
            "coverage": 25.0,
            "fairness": 10.0,
            "quality": 10.0,
            "stability": 15.0,
            "data": 10.0,
        }
        w.update(weights)
        w = {key: max(0.0, float(value)) for key, value in w.items()}
        minute_count = len(self.prepared.minute_day)
        satellite_count = max(1, len(self.prepared.satellites))
        max_coverage = max(1, minute_count * satellite_count * STEP_S)
        max_quality = max(1, minute_count * satellite_count * 1000)
        max_starts = max(1, minute_count * satellite_count)
        max_option_data = self._max_rate_units
        max_data = max(
            1,
            minute_count * satellite_count * max_option_data * 3,
        )
        coefficients = {
            "demand_satisfaction": scaled_objective_coefficient(
                w["demand"] * 0.5, 1000
            ),
            "demand_gap": scaled_objective_coefficient(
                w["demand"] * 0.5, max_coverage
            ),
            "coverage": scaled_objective_coefficient(w["coverage"], max_coverage),
            "fairness": scaled_objective_coefficient(w["fairness"], 1000)
            if self.fairness is not None
            else 0,
            "quality": scaled_objective_coefficient(w["quality"], max_quality)
            if self.quality_enabled
            else 0,
            "starts": scaled_objective_coefficient(w["stability"], max_starts)
            if self.continuity_enabled
            else 0,
            "data": scaled_objective_coefficient(w["data"], max_data),
            "antenna_stability": int(
                round(500_000 * w["stability"] / 15.0)
            ) if self.continuity_enabled else 0,
        }
        self.last_weighted_weights = dict(w)
        self.last_weighted_coefficients = dict(coefficients)
        self.last_weighted_scale = OBJECTIVE_SCALE
        expression = 0
        expression += coefficients["demand_satisfaction"] * self.worst
        expression -= coefficients["demand_gap"] * self.gap_expr
        expression += coefficients["coverage"] * self.coverage_expr
        if self.fairness is not None:
            expression += coefficients["fairness"] * self.fairness
        if self.quality_enabled:
            expression += coefficients["quality"] * self.quality_expr
        if self.continuity_enabled:
            expression -= coefficients["starts"] * self.start_expr
        expression -= coefficients["antenna_stability"] * self.antenna_assignment_expr
        expression += coefficients["data"] * self.data_expr
        return expression

    def _solve_weighted(
        self,
        weights: dict[str, float],
        max_time: float | None = None,
    ) -> tuple[cp_model.CpSolver | None, list[dict]]:
        self.model.ClearObjective()
        self.model.Maximize(self._weighted_objective(weights))
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = (
            self.max_solver_seconds if max_time is None else max_time
        )
        solver.parameters.num_search_workers = 2 if self.hours >= 24 else 4
        if self.seed_solver is not None:
            solver.parameters.max_presolve_iterations = 1
        solver.parameters.random_seed = self.random_seed
        status = self._optimize(solver)
        self.last_status = status
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            self.good_status = status
        return solver, [
            {
                "objective": "weighted",
                "status": solver.StatusName(status),
                "time_s": round(solver.WallTime(), 3),
                "weights": dict(self.last_weighted_weights),
                "objective_coefficients": dict(self.last_weighted_coefficients),
                "objective_scale": self.last_weighted_scale,
            }
        ]

    def _maximize_average_quality(self, phases):
        # Dinkelbach iteration with integer products. For a reference Q/T
        # the sign of T*Q_new - Q*T_new tells whether the ratio improves.
        last = self.ratio_seed
        q, seconds = 0, 1
        if last is not None:
            q, seconds = last.value(self.quality_expr), last.value(self.coverage_expr)
            self.model.add(self.quality_expr * seconds >= q * self.coverage_expr)
            self.good_status = cp_model.FEASIBLE
        for _ in range(16):
            self.quality_reference = (q, seconds)
            solver, status = self._run("mean_quality", limit=2)
            step = {"objective": "mean_quality", "status": self.status_name(status),
                    "time_s": round(solver.wall_time, 3)}
            phases.append(step)
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                step["fallback_to_previous_solution"] = True
                return last, False
            new_q = solver.value(self.quality_expr)
            new_seconds = solver.value(self.coverage_expr)
            gain = seconds * new_q - q * new_seconds
            if gain < 0 and last is not None:
                step["fallback_to_previous_solution"] = True
                return last, False
            last = solver
            q, seconds = new_q, new_seconds
            step["mean_quality"] = round(q * STEP_S / (1000 * seconds), 6)
            if gain == 0 or status == cp_model.FEASIBLE:
                break
        else:
            phases[-1]["status"] = "FEASIBLE"
        # Prefer longer contact among plans with equal best mean quality.
        self.model.add(self.quality_expr * seconds >= q * self.coverage_expr)
        return last, True

    def _solve_epsilon(self) -> tuple[cp_model.CpSolver | None, list[dict]]:
        phases: list[dict] = []
        last_solver: cp_model.CpSolver | None = None
        for objective in (() if self.single_daily_contact else ("worst", "gap", "coverage")):
            solver, status = self._run(objective, limit=3 if self.epsilon_slack else None)
            phases.append(
                {
                    "objective": objective,
                    "status": solver.StatusName(status),
                    "time_s": round(solver.WallTime(), 3),
                }
            )
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                if last_solver is not None:
                    phases[-1]["fallback_to_previous_solution"] = True
                    return last_solver, phases
                return None, phases
            last_solver = solver
            value = int(round(solver.ObjectiveValue()))
            expression = {
                "worst": self.worst,
                "gap": self.gap_expr,
                "coverage": self.coverage_expr,
            }[objective]
            if objective == "coverage":
                target = int(math.floor(value * (1.0 - max(0.0, min(0.1, self.epsilon)))))
                self.model.Add(self.coverage_expr >= target)
                phases[-1]["epsilon_target"] = target
                phases[-1]["coverage_max"] = value
                phases[-1]["coverage_floor_only"] = True
            else:
                self.model.Add(expression == value)
        objectives = ("quality", "starts", "fairness", "data")
        if self.epsilon_slack:
            last_solver, finished = self._maximize_average_quality(phases)
            if not finished:
                return last_solver, phases
            objectives = ("coverage", "starts", "fairness", "data")
        for objective in objectives:
            if objective == "fairness" and (not self.fairness_enabled or self.fairness is None):
                continue
            if objective == "quality" and not self.quality_enabled:
                continue
            if objective == "starts" and (not self.continuity_enabled or (self.intervals and not self.relay and not self.intervals.continuations)):
                continue
            solver, status = self._run(objective, limit=3 if self.epsilon_slack else None)
            phases.append(
                {
                    "objective": objective,
                    "status": solver.StatusName(status),
                    "time_s": round(solver.WallTime(), 3),
                }
            )
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                if last_solver is not None:
                    phases[-1]["fallback_to_previous_solution"] = True
                    return last_solver, phases
                return None, phases
            last_solver = solver
            value = int(round(solver.ObjectiveValue()))
            expression = {
                "coverage": self.coverage_expr,
                "fairness": self.fairness,
                "quality": self.quality_expr,
                "starts": self.start_expr + self.antenna_assignment_expr,
                "data": self.data_expr,
            }.get(objective)
            if expression is not None:
                self.model.Add(expression == value)
        return solver, phases

    def _objective_vector_from_solver(self, solver: cp_model.CpSolver) -> list[float]:
        """Six objectives for the NSGA population, all minimised."""
        coverage_s = sum(solver.Value(variable) for variable in self.coverage.values())
        gap_s = sum(solver.Value(variable) for variable in self.gap.values())
        scheduled_minutes = coverage_s // STEP_S
        starts = (solver.value(self.start_expr) if self.intervals else
                  sum(solver.Value(variable) for variable in self.start_vars.values()))
        # The same switch indicators include changes after idle periods.
        switch_count = solver.value(self.start_expr) - starts
        fairness = min((
            solver.value(self.coverage[k]) / (opportunities * STEP_S)
            for k, opportunities in self.prepared.mode_opportunity.items()
            if opportunities and k in self.coverage
        ), default=1.) if self.fairness_enabled else 0.5
        quality = 0.0
        data = 0.0
        selected = (self.intervals.selections(solver) if self.intervals else
                    (key for key, variable in self.x.items() if solver.value(variable)))
        for key in selected:
            option = self.prepared.options[key]
            satellite = self.prepared.satellite_by_id[key[0]]
            ka_weight, s_weight = link_priority_band_weights(satellite)
            quality += option.optimization_quality * (
                ka_weight if option.band == "Ka" else s_weight
            )
            data += option.data_gb_per_minute
        average_quality = quality / scheduled_minutes if scheduled_minutes else 0.0
        return [
            float(gap_s),
            -float(coverage_s),
            -float(average_quality) if self.quality_enabled else 0.0,
            -float(fairness),
            -float(data),
            float(starts + switch_count + solver.value(self.antenna_assignment_expr)) if self.continuity_enabled else 0.0,
        ]

    def _solve_nsga(self, method: str) -> tuple[cp_model.CpSolver | None, list[dict]]:
        """NSGA-II/III over objective weights; CP-SAT is the feasible decoder."""
        # Experimental direct schedule-gene NSGA for the compact 24h fixed
        # single-contact model. Other modes keep the established bilevel path.
        from .nsga_schedule import solve_schedule_nsga
        direct = solve_schedule_nsga(self, method)
        if direct is not None:
            return direct
        import numpy as np
        from pymoo.algorithms.moo.nsga2 import NSGA2
        from pymoo.algorithms.moo.nsga3 import NSGA3
        from pymoo.core.problem import ElementwiseProblem
        from pymoo.optimize import minimize

        pop_size, generations = self.nsga_population, self.nsga_generations
        # Daily demand is hard. Drop constant objectives from selection and
        # place NSGA-III directions in the remaining objective space.
        active = [4]
        if not self.single_daily_contact:
            active.extend([0, 1])
        if self.quality_enabled:
            active.append(2)
        if self.fairness_enabled:
            active.append(3)
        if self.continuity_enabled and (self.relay or not self.intervals or self.intervals.continuations):
            active.append(5)
        if len(active) < 2:
            active.append(1)
        active.sort()
        self.evolution = {
            "population": pop_size, "generations": generations, "completed_generations": 0,
            "evaluations": 0, "feasible_evaluations": 0, "completed": False,
            "reference_directions": pop_size if method == "nsga3" else 0,
            "genotype": "preference_weights", "decoder": "cp_sat",
            "objectives": [["gap", "duration", "quality", "fairness", "data", "starts"][i] for i in active],
            "trace": [],
        }
        evaluation_seconds = min(3.0 if self.intervals else 8.0, self.max_solver_seconds)
        base_seconds = max(.05, self.max_solver_seconds / 4)
        self.nsga_cache = {}
        archive = {}
        evaluated_plans = {}
        class BudgetExpired(Exception):
            pass

        def dominates(left, right):
            return all(a <= b for a, b in zip(left, right)) and any(
                a < b for a, b in zip(left, right))

        # A pure weighted decode can be harder for CP-SAT than the lexicographic
        # path under a long horizon.  Obtain one guaranteed feasible reference
        # first, then use it as a hint/fallback for the evolutionary evaluations.
        base_solver = None
        base_entry = None
        base_weights = (
            dict(self.weights)
            if self.weights and any(float(value) > 0 for value in self.weights.values())
            else {}
        )
        base_solver, base_phase = self._solve_weighted(
            base_weights, max_time=base_seconds
        )
        if self.last_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            base_phase_entry = {
                **base_phase[0],
                "objective": "nsga_base_weighted",
            }
            base_entry = {
                "solver": base_solver,
                "weights": dict(self.last_weighted_weights),
                "coefficients": dict(self.last_weighted_coefficients),
                "objective_scale": self.last_weighted_scale,
                "status_name": self.status_name(self.last_status),
                "status": base_phase[0]["status"],
                "time_s": base_phase[0]["time_s"],
                "phase": base_phase_entry,
            }
            self.frontier_entries.append(
                {
                    "solver": base_entry["solver"],
                    "status": base_entry["status"],
                    "complete": base_entry["status"] == "OPTIMAL",
                    "phase": base_entry["phase"],
                    "weights": base_entry["weights"],
                    "coefficients": base_entry["coefficients"],
                    "objective_scale": base_entry["objective_scale"],
                }
            )
            self._set_hint(base_solver)

        def evaluate(x: Any) -> list[float]:
            if self.deadline and monotonic() >= self.deadline:
                raise BudgetExpired()
            key = tuple(int(round(float(value) * 1000)) for value in x)
            cached = self.nsga_cache.get(key)
            if cached is not None:
                return cached["F"]
            weights = {
                "demand": 0.05 + 1.95 * float(x[0]),
                "coverage": 0.05 + 1.95 * float(x[1]),
                "fairness": 0.05 + 1.95 * float(x[2]),
                "quality": 0.05 + 1.95 * float(x[3]),
                "stability": 0.05 + 1.95 * float(x[4]),
                "data": 0.05 + 1.95 * float(x[5]),
            }
            solver, phase = self._solve_weighted(weights, max_time=evaluation_seconds)
            status = self.last_status
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                F = [1_000_000.0, 1_000_000.0, 1_000_000.0, 1_000_000.0, 1_000_000.0, 1_000_000.0]
                self.nsga_cache[key] = {
                    "F": F,
                    "feasible": False,
                    "weights": weights,
                    "status": self.status_name(status),
                }
                return F
            if self.intervals:
                signature = tuple(solver.value(v) for pair in self.intervals.windows.values() for v in pair)
                signature += tuple(solver.value(v) for v in self.intervals.receivers.values())
                if signature not in evaluated_plans:
                    evaluated_plans[signature] = self._objective_vector_from_solver(solver)
                F = evaluated_plans[signature]
            else:
                F = self._objective_vector_from_solver(solver)
            self.evolution["feasible_evaluations"] += 1
            self.nsga_cache[key] = {"F": F}
            # Retain solvers only for distinct non-dominated results.
            vector = tuple(F)
            if vector not in archive and not any(dominates(v, vector) for v in archive):
                for v in [v for v in archive if dominates(vector, v)]:
                    del archive[v]
                archive[vector] = {
                    "F": F, "solver": solver, "weights": weights,
                    "status": self.status_name(status), "time_s": round(solver.WallTime(), 3),
                    "coefficients": dict(self.last_weighted_coefficients),
                    "objective_scale": self.last_weighted_scale,
                }
            return F

        class WeightProblem(ElementwiseProblem):
            def __init__(self):
                super().__init__(n_var=6, n_obj=len(active), xl=0.0, xu=1.0)

            def _evaluate(self, x, out, *args, **kwargs):
                result = evaluate(x)
                out["F"] = np.asarray([result[i] for i in active], dtype=float)

        if method == "nsga3":
            # Use Das-Dennis reference directions on the active objective
            # dimensions.
            n = len(active)
            from pymoo.util.ref_dirs import get_reference_directions
            partitions = 2
            while math.comb(partitions + n - 1, n - 1) < pop_size:
                partitions += 1
            ref_dirs = get_reference_directions("das-dennis", n, n_partitions=partitions)
            if len(ref_dirs) > pop_size:
                keep = np.linspace(0, len(ref_dirs) - 1, num=pop_size).round().astype(int)
                ref_dirs = ref_dirs[keep]
            elif len(ref_dirs) < pop_size:
                rng = np.random.default_rng(self.random_seed)
                extra = rng.dirichlet(np.ones(n), size=pop_size - len(ref_dirs))
                ref_dirs = np.vstack([ref_dirs, extra])
            self.evolution["reference_directions"] = len(ref_dirs)
            algorithm = NSGA3(pop_size=pop_size, ref_dirs=ref_dirs)
        else:
            algorithm = NSGA2(pop_size=pop_size)

        def completed_generation(algo):
            self.evolution["completed_generations"] = int(algo.n_gen)

        try:
            minimize(WeightProblem(), algorithm, ("n_gen", generations),
                     seed=self.random_seed, callback=completed_generation,
                     verbose=False, save_history=False)
        except BudgetExpired:
            pass
        self.evolution.update(evaluations=len(self.nsga_cache), frontier_size=len(archive),
                              completed=self.evolution["completed_generations"] == generations)
        feasible = list(archive.values())
        if not feasible:
            if base_entry is not None:
                return base_entry["solver"], [
                    {
                        "objective": "nsga_population",
                        "method": method,
                        "population": pop_size,
                        "generations": generations,
                        "evaluations": len(self.nsga_cache),
                        "frontier": 1,
                        "status": "FALLBACK_WEIGHTED",
                        "fallback": True,
                    }
                ]
            return None, [{"objective": "nsga_weighted", "status": "NO_FEASIBLE_PLAN"}]
        frontier = feasible
        # Keep the frontier representative count bounded for API/UI payloads.
        frontier.sort(key=lambda entry: (entry["F"][0], entry["F"][1]))
        frontier = frontier[:24]
        for entry in frontier:
            self.frontier_entries.append(
                {
                    "solver": entry["solver"],
                    "status": entry["status"],
                    "complete": entry["status"] == "OPTIMAL",
                    "phase": {
                        "objective": "nsga_weighted",
                        "weights": entry["weights"],
                        "status": entry["status"],
                        "time_s": entry["time_s"],
                    },
                    "weights": entry["weights"],
                    "coefficients": entry.get("coefficients"),
                    "objective_scale": entry.get("objective_scale"),
                }
            )
        summary = [
            {
                "objective": "nsga_population",
                "method": method,
                "population": pop_size,
                "generations": generations,
                "evaluations": len(self.nsga_cache),
                "frontier": len(frontier),
                "status": "FEASIBLE",
            }
        ]
        return frontier[-1]["solver"], summary

    def _solve_interval_clone(self, expression, *, quality_floor=None,
                              fairness_floor=None, seconds=None, coverage_floor=None,
                              mean_floor_ppm=None):
        """Solve one objective on a disposable interval-model clone.

        The clone keeps all hard constraints but avoids accumulating one
        objective's threshold constraints into the next objective.
        """
        clone = self.model.Clone()
        if coverage_floor is not None:
            clone.add(self.coverage_expr >= coverage_floor)
        if mean_floor_ppm:
            # Q is in thousandths per linked minute. Compare Q / minutes
            # without dividing or rounding the decision variables.
            clone.add(self.quality_expr * (STEP_S * 1000) >= mean_floor_ppm * self.coverage_expr)
        if quality_floor is not None:
            clone.Add(self.quality_expr >= int(quality_floor))
        if fairness_floor is not None and self.fairness is not None:
            clone.Add(self.fairness >= int(fairness_floor))
        clone.ClearObjective()
        clone.Maximize(expression)
        solver = cp_model.CpSolver()
        remaining = max(.001, self.deadline - monotonic()) if self.deadline else None
        budget = remaining if seconds is None else min(remaining or seconds, seconds)
        solver.parameters.max_time_in_seconds = max(.001, float(budget))
        solver.parameters.num_search_workers = 2 if self.hours >= 24 else 4
        solver.parameters.random_seed = self.random_seed
        original_model = self.model
        self.model = clone
        try:
            if coverage_floor is not None:
                # Earlier hints can refer to presolved endpoint/turn variables
                # which are absent from this differently constrained clone.
                clone.clear_hints()
                solver.parameters.max_presolve_iterations = 1
            status = self._optimize(solver)
        finally:
            self.model = original_model
        self.last_status = status
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            self.good_status = status
        return solver, status

    def _attained_fairness(self, solver) -> int:
        # The fairness variable is upper-bounded, not an equality. It can
        # remain at zero in a solution that optimized a different objective.
        if self.fairness is None:
            return 0
        ratios = (1000 * solver.value(self.coverage[k]) // (minutes * STEP_S)
                  for k, minutes in self.prepared.mode_opportunity.items()
                  if minutes > 0 and k in self.coverage)
        return min(1000, min(ratios, default=1000))

    def _solve_pareto(self, method: str = "pareto_scan") -> tuple[cp_model.CpSolver | None, list[dict]]:
        """Use nested coverage floors for new full-horizon plans."""
        if self.pareto_losses[-1] and self.coverage_phase and self.seed_solver is not None:
            from .epsilon_scan import scan
            return scan(self)
        return self._fixed_pareto()

    def _fixed_pareto(self):
        """Generate an epsilon-constraint front over quality, fairness and data.

        Coverage is the primary objective and is fixed at the coverage-phase
        value. Quality and fairness are epsilon-constrained; data is optimized.
        This is an epsilon-constraint sampling of the conditional front, not a
        set of arbitrary weighted-sum points. A coarse grid is reported as an
        epsilon-Pareto approximation.
        """
        coverage_value = int(self.coverage_phase.get("value", 0)) if self.coverage_phase else 0
        if self.coverage_phase and self.coverage_phase.get("value") is not None:
            self.model.Add(self.coverage_expr == coverage_value)
        self.frontier_entries = []
        phases = []
        last_solver = self.seed_solver
        last_status = cp_model.FEASIBLE if last_solver is not None else cp_model.UNKNOWN

        def record(solver, status, phase):
            nonlocal last_solver, last_status
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return
            last_solver, last_status = solver, status
            phase = dict(phase)
            phase["status"] = self.status_name(status)
            phase["time_s"] = round(solver.WallTime(), 3)
            self.frontier_entries.append(
                {
                    "solver": solver,
                    "status": phase["status"],
                    "complete": status == cp_model.OPTIMAL,
                    "phase": phase,
                    "weights": None,
                    "coefficients": None,
                    "objective_scale": None,
                }
            )
            phases.append(phase)

        if last_solver is not None:
            record(last_solver, last_status, {
                "objective": "coverage_anchor",
                "coverage_s": coverage_value,
                "maximize": "coverage",
            })

        steps = epsilon_grid.DEFAULT_STEPS
        anchors = []
        statuses = {}
        attempts = feasible = pruned = 0
        infeasible = []

        def remaining():
            return max(0., self.deadline - monotonic()) if self.deadline else float("inf")

        def search(name, expr, budget, q=0, f=0):
            nonlocal attempts, feasible
            data = name == "data"
            fq = q if data and self.quality_enabled else None
            ff = f if data and self.fairness is not None else None
            solver, status = self._solve_interval_clone(
                expr, quality_floor=fq, fairness_floor=ff, seconds=budget)
            if data:
                attempts += 1
                if status == cp_model.INFEASIBLE:
                    infeasible.append((q, f))
            anchor = not (q or f)
            if anchor:
                statuses[name] = self.status_name(status)
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return
            phase = {"objective": "pareto_epsilon", "maximize": name,
                     "coverage_s": coverage_value}
            if data:
                feasible += 1
                phase.update(quality_threshold=fq, fairness_threshold=ff)
            if anchor:
                point = (int(solver.value(self.quality_expr)) if self.quality_enabled else 0,
                         self._attained_fairness(solver),
                         int(solver.value(self.data_expr)))
                anchors.append(point)
                if not data:
                    phase[name + "_max"] = point[0 if name == "quality" else 1]
            record(solver, status, phase)

        targets = []
        if self.quality_enabled:
            targets.append(("quality", self.quality_expr))
        if self.fairness is not None:
            targets.append(("fairness", self.fairness))
        targets.append(("data", self.data_expr))  # also the open (0,0) grid cell
        for name, expr in targets:
            if not remaining():
                break
            search(name, expr, min(4., max(.05, remaining() * .15)))
        certified = len(statuses) == len(targets) and all(v == "OPTIMAL" for v in statuses.values())
        q_levels, f_levels = epsilon_grid.grid(anchors, steps, certified)
        cells = epsilon_grid.scan_order(q_levels, f_levels)
        for index, (q, f) in enumerate(cells):
            if not remaining():
                break
            # Only a proof of infeasibility rules out stricter thresholds.
            if any(q >= a and f >= b for a, b in infeasible):
                pruned += 1
                continue
            budget = min(5., max(.05, remaining() / (len(cells) - index + 1)))
            search("data", self.data_expr, budget, q, f)

        summary = {
            "method": "epsilon_constraint",
            "coverage_fixed_s": coverage_value,
            "quality_max": max((p[0] for p in anchors), default=0),
            "fairness_max": max((p[1] for p in anchors), default=0),
            "anchor_status": statuses,
            "grid_steps": steps,
            "quality_levels": q_levels,
            "fairness_levels": f_levels,
            "grid_attempted": attempts,
            "grid_feasible": feasible,
            "grid_infeasible": len(infeasible),
            "grid_unknown": attempts - feasible - len(infeasible),
            "grid_pruned": pruned,
            "grid_unvisited": 1 + len(cells) - attempts - pruned,
        }
        phases.append({**summary, "objective": "pareto_summary",
                       "frontier": len(self.frontier_entries),
                       "status": "FEASIBLE" if self.frontier_entries else "UNKNOWN"})
        self.pareto_summary = {
            **summary,
            "entries": len(self.frontier_entries),
            "objective": "quality/fairness constrained, data maximized",
            "scope": "conditional-on-coverage",
        }
        if last_solver is not None and self.good_status is None:
            # The coverage phase can exhaust the shared budget before any anchor.
            self.good_status = last_status
        return last_solver, phases

    def _build_plan(
        self,
        solver: cp_model.CpSolver | None,
        phases: list[dict],
        *,
        contacts: dict | None = None,
        status_override: str | None = None,
        complete_override: bool | None = None,
        weights_override: dict[str, float] | None = None,
        coefficients_override: dict[str, int] | None = None,
        objective_scale_override: float | None = None,
    ) -> dict:
        prepared = self.prepared
        satellites = prepared.satellites
        days = prepared.days
        day_for = prepared.minute_day
        minute_count = len(day_for)
        start = self.start
        complete = (
            complete_override
            if complete_override is not None
            else all(
                phase.get("status") in {"OPTIMAL", "FEASIBLE"}
                and not phase.get("fallback_to_previous_solution")
                for phase in phases
            )
        )
        status = status_override or self.status_name(self.good_status)
        if self.coverage_phase:
            phases = [*self.service_phases, self.coverage_phase, *phases]
            if self.coverage_phase["status"] != "OPTIMAL":
                complete = False
            if self.method == "epsilon" and any(p.get("status") != "OPTIMAL" for p in phases):
                complete = False
        if self.method in {"nsga2", "nsga3"}:
            # CP optimality for a weight vector cannot prove a global front.
            status = "FEASIBLE"
            complete = complete and bool(self.evolution and self.evolution["completed"])
        if not complete:
            status = "FEASIBLE"
        total_gap = 0
        satisfied_days = 0
        governed_days = 0
        satellite_rows: list[dict] = []
        coverage_segments: list[dict] = []
        antenna_segments: list[dict] = []
        day_rows: list[dict] = []

        value = int if contacts is not None else solver.Value
        if contacts is not None:
            selected_x = contacts
            selected_y = dict.fromkeys(((sat.id,t) for sat in satellites for t in range(minute_count)), False)
            for sid, aid, band, t in contacts:
                selected_y[sid,t] = True
        elif self.intervals:
            if not self.intervals.complete_times:
                complete = False
                status = "FEASIBLE"
            selected_x = dict.fromkeys(self.intervals.selections(solver), True)
            selected_y = {}
            for (sid, day), (left, right) in self.intervals.windows.items():
                first, end = solver.value(left), solver.value(right)
                for minute in range(*self.intervals.bounds[day]):
                    selected_y[sid, minute] = first <= minute < end
        else:
            selected_x = {key: bool(solver.value(v)) for key, v in self.x.items()}
            selected_y = {key: bool(solver.value(v)) for key, v in self.y.items()}
        selected_by_satellite_minute: dict[tuple[str, int], list[tuple[str, str]]] = defaultdict(list)
        selected_stations_by_satellite_minute: dict[tuple[str, int], set[str]] = defaultdict(set)
        for (satellite_id, antenna_id, band, minute), selected in selected_x.items():
            if selected:
                selected_by_satellite_minute[(satellite_id, minute)].append(
                    (antenna_id, band)
                )
                selected_stations_by_satellite_minute[(satellite_id, minute)].add(
                    prepared.options[(satellite_id, antenna_id, band, minute)].station_id
                )

        def link_rows(satellite_id: str, minute: int) -> list[dict]:
            rows = []
            for antenna_id, band in selected_by_satellite_minute.get(
                (satellite_id, minute), []
            ):
                option = prepared.options[(satellite_id, antenna_id, band, minute)]
                rows.append(
                    {
                        "antenna_id": antenna_id,
                        "antenna_code": prepared.antenna_by_id[antenna_id].code,
                        "station_id": option.station_id,
                        "station_code": prepared.station_by_id[option.station_id].code,
                        "station_name": prepared.station_by_id[option.station_id].name,
                        "band": band,
                        "elevation_deg": option.elevation_deg,
                        "end_pointing": prepared.angles[satellite_id, option.station_id][
                            min(minute + 1, minute_count - 1)
                        ][:2],
                        "quality": round(option.quality, 4),
                        "rate_mbps": option.rate_mbps,
                        "loss_db": option.loss_db,
                        "margin_db": option.margin_db,
                        "priority": None,
                    }
                )
            ka_rows = sorted(
                [item for item in rows if item["band"] == "Ka"],
                key=lambda item: item["quality"],
                reverse=True,
            )
            ka1, ka2, s_priority = link_priority_values(
                prepared.satellite_by_id[satellite_id]
            )
            ka_priorities = sorted([ka1, ka2], reverse=True)
            for row, priority in zip(ka_rows, ka_priorities):
                row["priority"] = priority
            for row in rows:
                if row["band"] == "S":
                    row["priority"] = s_priority
            rows.sort(
                key=lambda item: (
                    item["band"] != "Ka",
                    -(item["priority"] or 0),
                    item["station_code"],
                    item["antenna_code"],
                )
            )
            return rows

        # Build coverage segments first (run of y), preserving minute samples.
        all_satellite_metrics: list[dict] = []
        for satellite in satellites:
            runs: list[list[int]] = []
            run: list[int] = []
            for minute in range(minute_count):
                if selected_y[(satellite.id, minute)]:
                    run.append(minute)
                elif run:
                    runs.append(run)
                    run = []
            if run:
                runs.append(run)

            station_set_changes = 0
            previous_stations: set[str] = set()
            for minute in range(minute_count):
                if not selected_y[(satellite.id, minute)]:
                    previous_stations = set()
                    continue
                stations = selected_stations_by_satellite_minute.get(
                    (satellite.id, minute), set()
                )
                station_set_changes += int(bool(previous_stations) and stations != previous_stations)
                previous_stations = stations

            sat_data_s = 0.0
            sat_elevation: list[float] = []
            sat_quality: list[float] = []
            sat_switch_count = 0
            sat_chain_count = len(runs)
            previous_station = None
            previous_minute = None
            for run in runs:
                samples = []
                switches = []
                if (previous_minute is not None and run[0] != previous_minute + 1
                        and prepared.minute_day[run[0]] != prepared.minute_day[previous_minute]):
                    previous_station = None
                previous_minute = run[-1]
                min_q, max_q = 1.0, 0.0
                min_el, max_el = 90.0, -90.0
                segment_elevations: list[float] = []
                segment_qualities: list[float] = []
                data_gb = 0.0
                for minute in run:
                    links = link_rows(satellite.id, minute)
                    stations = station_signature(links)
                    if previous_station is not None and stations != previous_station:
                        sat_switch_count += 1
                        switches.append(
                            {
                                "minute": minute,
                                "at_utc": _iso(start + timedelta(seconds=minute * STEP_S)),
                                "from": list(previous_station),
                                "to": list(stations),
                            }
                        )
                    previous_station = stations
                    elevations = [link["elevation_deg"] for link in links]
                    if elevations:
                        min_el = min(min_el, min(elevations))
                        max_el = max(max_el, max(elevations))
                        sat_elevation.extend(elevations)
                        segment_elevations.extend(elevations)
                    quality = 0.0
                    quality_rows = []
                    if len(links) >= 3:
                        priority_total = sum(
                            int(link.get("priority") or 0) for link in links
                        )
                        if priority_total > 0:
                            quality = sum(
                                int(link.get("priority") or 0) * link["quality"]
                                for link in links
                            ) / priority_total
                    if quality:
                        min_q = min(min_q, quality)
                        max_q = max(max_q, quality)
                        sat_quality.append(quality)
                        segment_qualities.append(quality)
                    for link in links:
                        option = prepared.options[
                            (satellite.id, link["antenna_id"], link["band"], minute)
                        ]
                        data_gb += option.data_gb_per_minute
                    samples.append(
                        {
                            "minute": minute,
                            "at_utc": _iso(start + timedelta(seconds=minute * STEP_S)),
                            "quality": round(quality, 4),
                            "elevation_min_deg": round(min(elevations), 3) if elevations else None,
                            "elevation_avg_deg": round(sum(elevations) / len(elevations), 3)
                            if elevations
                            else None,
                            "max_elevation_deg": round(max(elevations), 3) if elevations else None,
                            "links": links,
                        }
                    )
                start_minute, end_minute = run[0], run[-1]
                first = _minute_label(start, start_minute)
                last = _minute_label(start, end_minute)
                coverage_segments.append(
                    {
                        "satellite_id": satellite.id,
                        "satellite_code": satellite.code,
                        "satellite_name": satellite.name,
                        "start_utc": first["start_utc"],
                        "end_utc": last["end_utc"],
                        "duration_s": len(run) * STEP_S,
                        "switch_count": len(switches),
                        "switches": switches,
                        "avg_elevation_deg": round(
                            sum(segment_elevations) / len(segment_elevations), 2
                        )
                        if segment_elevations
                        else None,
                        "min_elevation_deg": round(min_el, 2) if segment_elevations else None,
                        "max_elevation_deg": round(max_el, 2) if segment_elevations else None,
                        "avg_quality": round(sum(segment_qualities) / len(segment_qualities), 4)
                        if segment_qualities
                        else None,
                        "min_quality": round(min_q, 4) if segment_qualities else None,
                        "max_quality": round(max_q, 4) if segment_qualities else None,
                        "data_volume_gb": round(data_gb, 3),
                        "samples": samples,
                    }
                )
                sat_data_s += len(run) * STEP_S

            # Per-day rows for this satellite.
            for day in days:
                target = self.demand[(satellite.id, day)]
                coverage_s = int(value(self.coverage[(satellite.id, day)]))
                gap_s = int(value(self.gap[(satellite.id, day)]))
                high_target = self.high_demand.get((satellite.id, day), 0)
                high_cov = (
                    int(value(self.high_coverage[(satellite.id, day)]))
                    if (satellite.id, day) in self.high_coverage
                    else 0
                )
                if (self.relay or contacts is not None) and high_target:
                    high_cov = STEP_S * sum(
                        min(x["elevation_deg"] for x in sample["links"]) >= self.high_elevation_threshold(satellite, day)
                        for segment in coverage_segments if segment["satellite_id"] == satellite.id
                        for sample in segment["samples"] if day_for[sample["minute"]] == day
                    )
                high_gap = (
                    int(value(self.high_gap[(satellite.id, day)]))
                    if (satellite.id, day) in self.high_gap
                    else max(0, high_target - high_cov)
                )
                if self.relay or contacts is not None:
                    high_gap = max(0, high_target - high_cov)
                opportunity_minutes = prepared.mode_opportunity.get((satellite.id, day), 0)
                geometry_minutes = prepared.geometry_opportunity.get((satellite.id, day), 0)
                status_text = (
                    "未达标"
                    if gap_s > 0 or high_gap > 0
                    else ("无需求" if target == 0 and high_target == 0 else "达标")
                )
                best_run = 0
                current_run = 0
                for minute in range(minute_count):
                    if day_for[minute] != day:
                        continue
                    if selected_y[(satellite.id, minute)]:
                        current_run += 1
                        best_run = max(best_run, current_run)
                    else:
                        current_run = 0
                day_rows.append(
                    {
                        "satellite_id": satellite.id,
                        "satellite_code": satellite.code,
                        "date": day,
                        "required_s": target,
                        "coverage_s": coverage_s,
                        "gap_s": gap_s,
                        "high_elevation_required_s": high_target,
                        "high_elevation_s": high_cov,
                        "high_elevation_gap_s": high_gap,
                        "high_elevation_min_deg": float(
                            self.high_elevation_threshold(satellite, day)
                        ),
                        "opportunity_s": opportunity_minutes * STEP_S,
                        "geometry_opportunity_s": geometry_minutes * STEP_S,
                        "status": status_text,
                        "no_opportunity": geometry_minutes == 0,
                        "continuous_required": (satellite.id, day)
                        in self.continuity_required_days,
                        "continuous_required_s": (
                            _ceil_int(target / STEP_S) * STEP_S
                            if (satellite.id, day) in self.continuity_required_days
                            else 0
                        ),
                        "longest_chain_s": best_run * STEP_S,
                        "reason": (
                            "无可用建链机会"
                            if (
                                (target > 0 or high_target > 0)
                                and geometry_minutes == 0
                            )
                            else None
                        ),
                    }
                )
                total_gap += gap_s
                if target > 0 or high_target > 0:
                    governed_days += 1
                    if gap_s == 0 and high_gap == 0:
                        satisfied_days += 1

            day_summary = [row for row in day_rows if row["satellite_id"] == satellite.id]
            sat_data = {
                "satellite_id": satellite.id,
                "satellite_code": satellite.code,
                "satellite_name": satellite.name,
                "daily_min_link_s": satellite.daily_min_link_s,
                "link_setup_s": satellite.link_setup_s,
                "link_teardown_s": satellite.link_teardown_s,
                "high_elevation_min_deg": float(
                    getattr(satellite, "high_elevation_min_deg", 0.0) or 0.0
                ),
                "high_elevation_min_duration_s": int(
                    getattr(satellite, "high_elevation_min_duration_s", 0) or 0
                ),
                "high_elevation_s": sum(
                    int(row.get("high_elevation_s") or 0) for row in day_summary
                ),
                "high_elevation_required_days": sum(
                    1
                    for row in day_summary
                    if int(row.get("high_elevation_required_s") or 0) > 0
                ),
                "high_elevation_satisfied_days": sum(
                    1
                    for row in day_summary
                    if int(row.get("high_elevation_required_s") or 0) > 0
                    and int(row.get("high_elevation_gap_s") or 0) == 0
                ),
                "coverage_s": sat_data_s,
                "chain_count": sat_chain_count,
                "longest_chain_s": max((len(run) * STEP_S for run in runs), default=0),
                "avg_chain_s": round(sat_data_s / sat_chain_count, 1) if sat_chain_count else 0,
                "switch_count": sat_switch_count,
                "station_set_change_count": station_set_changes,
                "avg_elevation_deg": round(
                    sum(sat_elevation) / len(sat_elevation), 2
                )
                if sat_elevation
                else None,
                "avg_quality": round(sum(sat_quality) / len(sat_quality), 4)
                if sat_quality
                else None,
                "data_volume_gb": round(sum(seg["data_volume_gb"] for seg in coverage_segments if seg["satellite_id"] == satellite.id), 3),
                "days": day_summary,
                "status": "达标" if all(row["status"] != "未达标" for row in day_summary) else "未达标",
            }
            satellite_rows.append(sat_data)
            all_satellite_metrics.append(sat_data)

        # Antenna segments (one record per continuous same-satellite service).
        link_minutes: dict[tuple[str, str, str], list[int]] = defaultdict(list)
        for (satellite_id, antenna_id, band, minute), selected in selected_x.items():
            if not selected:
                continue
            link_minutes[(satellite_id, antenna_id, band)].append(minute)
        for (satellite_id, antenna_id, band), minutes in link_minutes.items():
            options_for_key = [
                prepared.options[(satellite_id, antenna_id, band, minute)]
                for minute in sorted(minutes)
            ]
            first_option = options_for_key[0]
            groups: list[list[LinkOption]] = []
            for option in sorted(options_for_key, key=lambda item: item.minute):
                if groups and groups[-1][-1].minute + 1 == option.minute:
                    groups[-1].append(option)
                else:
                    groups.append([option])
            for group in groups:
                antenna_segments.append(
                    {
                        "satellite_id": satellite_id,
                        "satellite_code": prepared.satellite_by_id[satellite_id].code,
                        "antenna_id": antenna_id,
                        "antenna_code": prepared.antenna_by_id[antenna_id].code,
                        "band": band,
                        "station_id": first_option.station_id,
                        "station_code": prepared.station_by_id[first_option.station_id].code,
                        "station_name": prepared.station_by_id[first_option.station_id].name,
                        "start_utc": _minute_label(start, group[0].minute)["start_utc"],
                        "end_utc": _minute_label(start, group[-1].minute)["end_utc"],
                        "duration_s": len(group) * STEP_S,
                        "avg_quality": round(
                            sum(item.quality for item in group) / len(group), 4
                        ),
                        "avg_rate_mbps": round(
                            sum(item.rate_mbps for item in group) / len(group), 3
                        ),
                    }
                )

        fairness_values = []
        for satellite in satellites:
            for day in days:
                opportunity_s = int(
                    prepared.mode_opportunity.get((satellite.id, day), 0) * STEP_S
                )
                if opportunity_s <= 0:
                    continue
                covered_s = int(value(self.coverage[(satellite.id, day)]))
                fairness_values.append(min(1.0, covered_s / opportunity_s))
        fairness_metric = (
            round(min(fairness_values), 4) if fairness_values else None
        )
        governed_rows = [row for row in day_rows if row["required_s"] > 0]
        satisfaction_ratios = [
            min(1.0, row["coverage_s"] / row["required_s"])
            for row in governed_rows
        ]
        worst_satisfaction_metric = (
            round(min(satisfaction_ratios), 4) if satisfaction_ratios else 1.0
        )
        no_opportunity_days = sum(
            1 for row in governed_rows if row["no_opportunity"]
        )
        total_switch_count = sum(int(row["switch_count"]) for row in satellite_rows)
        total_station_set_change_count = sum(
            int(row.get("station_set_change_count") or 0) for row in satellite_rows
        )
        total_chain_count = sum(int(row["chain_count"]) for row in satellite_rows)
        continuity_required_days = len(self.continuity_required_days)
        continuity_constrained_days = len(self.continuity_constrained_days)
        continuity_satisfied_days = sum(
            1
            for row in day_rows
            if row.get("continuous_required")
            and int(row.get("longest_chain_s") or 0) >= int(row["continuous_required_s"])
        )
        boundary_validation = _handover_validation(selected_x, prepared)
        plan_weights = (
            weights_override
            if weights_override is not None
            else (
                self.last_weighted_weights
                if self.method in {"weighted_sum", "pareto_scan", "nsga2", "nsga3"}
                else {}
            )
        )
        frontier: list[dict] = []
        plan = {
            "schema_version": 2,
            "model": "link_coverage",
            "mode": "weather" if self.weather_enabled else "geometry",
            "method": self.method,
            "optimizer": self.method,
            "optimization_method": self.method,
            "optimization_weights": plan_weights,
            "epsilon": self.epsilon,
            "min_station_dwell_s": self.min_station_dwell_s,
            "single_daily_contact": self.single_daily_contact,
            "continuous_daily_requirement": self.continuous_daily_requirement,
            "max_station_switches_per_satellite_day": (
                self.max_station_switches_per_satellite_day
            ),
            "min_link_duration_s": self.min_link_duration_s,
            "max_solver_seconds": self.baseline_max_solver_seconds,
            "quality_enabled": self.quality_enabled,
            "fairness_enabled": self.fairness_enabled,
            "high_elevation_enabled": self.high_elevation_enabled,
            "continuity_enabled": self.continuity_enabled,
            "allow_cross_station": self.allow_cross_station,
            "initial_state": self.initial_state,
            "locked_satellites": sorted(self.locked_assignments),
            "optimizer_parameters": {
                "method": self.method,
                "weights": plan_weights,
                "epsilon": self.epsilon,
                "min_link_duration_s": self.min_link_duration_s,
                "max_solver_seconds": self.baseline_max_solver_seconds,
                "quality_enabled": self.quality_enabled,
                "fairness_enabled": self.fairness_enabled,
                "high_elevation_enabled": self.high_elevation_enabled,
                "continuity_enabled": self.continuity_enabled,
                "allow_cross_station": self.allow_cross_station,
                "optimizer_mode": "fast",
                "random_seed": self.random_seed,
                "population": self.nsga_population or None,
                "generations": self.nsga_generations or None,
                "min_station_dwell_s": self.min_station_dwell_s,
                "single_daily_contact": self.single_daily_contact,
                "continuous_daily_requirement": self.continuous_daily_requirement,
                "max_station_switches_per_satellite_day": (
                    self.max_station_switches_per_satellite_day
                ),
            },
            "signal_requirement": "2 Ka + 1 S",
            "link_priorities": {
                satellite.id: {
                    "ka1": link_priority_values(satellite)[0],
                    "ka2": link_priority_values(satellite)[1],
                    "s": link_priority_values(satellite)[2],
                }
                for satellite in satellites
            },
            "start_utc": _iso(start),
            "end_utc": _iso(start + timedelta(seconds=minute_count * STEP_S)),
            "hours": self.hours,
            "step_s": STEP_S,
            "weather_enabled": self.weather_enabled,
            "weather_requested": self.weather_enabled,
            "weather_applied": self.weather_enabled,
            "weather_note": (
                "气象感知：阵风、雨衰、速率档和恢复时间已纳入链路状态"
                if self.weather_enabled
                else "纯几何调度：未叠加天气约束"
            ),
            "weather": (
                {**self.weather_snapshot, "blocks": []}
                if self.weather_snapshot is not None
                else None
            ),
            "orbit_source": self.scene.get("orbit_source"),
            "orbit_source_note": self.scene.get("orbit_source_note"),
            "coverage_model": {
                "days": [
                    {
                        "date": day,
                        "minutes": prepared.day_minutes[day],
                        "start_utc": _iso(
                            start
                            + timedelta(
                                seconds=next(
                                    index for index, value in enumerate(day_for) if value == day
                                )
                                * STEP_S
                            )
                        ),
                        "end_utc": _iso(
                            start
                            + timedelta(
                                seconds=(
                                    max(
                                        index
                                        for index, value in enumerate(day_for)
                                        if value == day
                                    )
                                    + 1
                                )
                                * STEP_S
                            )
                        ),
                    }
                    for day in days
                ],
                "code": "link_coverage_v2",
            },
            "daily_requirements": {
                satellite.id: satellite.daily_min_link_s for satellite in satellites
            },
            "days": day_rows,
            "satellites": satellite_rows,
            "coverage_segments": coverage_segments,
            "antenna_segments": antenna_segments,
            "assigned": [],
            "pending": [],
            "errors": [],
            "conflicts": [],
            "metrics": {
                "satellite_count": len(satellites),
                "satisfied_satellite_days": satisfied_days,
                "governed_satellite_days": governed_days,
                "total_coverage_s": int(sum(row["coverage_s"] for row in satellite_rows)),
                "total_gap_s": total_gap,
                "average_quality": round(
                    sum(row["avg_quality"] for row in satellite_rows if row["avg_quality"] is not None)
                    / max(1, sum(1 for row in satellite_rows if row["avg_quality"] is not None)),
                    4,
                ),
                "data_volume_gb": round(sum(row["data_volume_gb"] for row in satellite_rows), 3),
                "worst_satisfaction_ratio": worst_satisfaction_metric,
                "demand_fairness": worst_satisfaction_metric,
                "opportunity_fairness": fairness_metric,
                "no_opportunity_satellite_days": no_opportunity_days,
                "fairness": fairness_metric,
                "total_switch_count": total_switch_count,
                "total_station_set_change_count": total_station_set_change_count,
                "high_elevation_required_days": sum(
                    1
                    for row in day_rows
                    if int(row.get("high_elevation_required_s") or 0) > 0
                ),
                "high_elevation_satisfied_days": sum(
                    1
                    for row in day_rows
                    if int(row.get("high_elevation_required_s") or 0) > 0
                    and int(row.get("high_elevation_gap_s") or 0) == 0
                ),
                "total_high_elevation_s": sum(
                    int(row.get("high_elevation_s") or 0) for row in day_rows
                ),
                "total_chain_count": total_chain_count,
                "average_chain_s": round(
                    sum(row["coverage_s"] for row in satellite_rows)
                    / max(1, total_chain_count),
                    1,
                ),
                "longest_chain_s": max(
                    (row["longest_chain_s"] for row in satellite_rows),
                    default=0,
                ),
                "continuity_required_days": continuity_required_days,
                "continuity_constrained_days": continuity_constrained_days,
                "continuity_satisfied_days": continuity_satisfied_days,
            },
            "boundary_validation": boundary_validation,
            "unmet": [
                row
                for row in day_rows
                if row["gap_s"] > 0 or row["high_elevation_gap_s"] > 0
            ],
            "solver": {
                "status": status,
                "phases": phases,
                "max_time_s": self.max_solver_seconds,
                "formulation": ("relay_interval" if self.relay else
                                "replan_interval" if isinstance(self.intervals, ReplanIntervals)
                                else "daily_interval" if self.intervals else "minute"),
                "variables": len(self.model.proto.variables) if self.model is not None else None,
                "constraints": len(self.model.proto.constraints) if self.model is not None else None,
                "search_calls": self.solve_calls,
                "endpoint_projections": self.intervals.projections if self.intervals else None,
                "endpoint_search_complete": self.intervals.complete_times if self.intervals else None,
                "turn_cuts": self.intervals.cuts if self.intervals else 0,
                "daily_upper_bound_s": self.intervals.upper_by_day if self.intervals else {},
                "objective_scale": (
                    objective_scale_override
                    if objective_scale_override is not None
                    else self.last_weighted_scale
                ),
                "objective_coefficients": (
                    coefficients_override
                    if coefficients_override is not None
                    else self.last_weighted_coefficients
                ),
                "optimizer_mode": "fast",
                "random_seed": self.random_seed,
                "population": self.nsga_population or None,
                "generations": self.nsga_generations or None,
                "evolution": self.evolution,
                "epsilon_loss_s": (max(0, self.coverage_phase.get("value", 0) -
                                       sum(row["coverage_s"] for row in satellite_rows))
                                   if self.method in {"epsilon", "pareto_scan"} and self.coverage_phase else None),
                "fairness_value": (
                    (self._attained_fairness(solver) if self.method == "pareto_scan" or self.best_effort
                     else solver.Value(self.fairness)) / 1000.0
                    if self.fairness is not None
                    else None
                ),
                "complete": complete,
                "proven_optimal": status == "OPTIMAL" and complete and all(
                    phase.get("status") == "OPTIMAL" for phase in phases
                ),
            },
        }
        if self.relay and contacts is None:
            plan["relay"] = self.relay
            plan["relay_events"] = self.intervals.events(self, solver)
            plan["metrics"]["relay_count"] = len(plan["relay_events"])
            plan["solver"]["relay_edges"] = len(self.intervals.edges)
            if boundary_validation["violations"]:
                raise RuntimeError("接力计划未通过天线换星间隔校验")
        plan["solver"]["stage"] = (
            "normal" if total_gap == 0 else "gap_minimized"
        )
        return plan

    def worst_value(self, solver: cp_model.CpSolver) -> int:
        if self.worst is None:
            return 1000
        return int(solver.Value(self.worst))

    @staticmethod
    def status_name(status: int | None) -> str:
        if status is None:
            return "UNKNOWN"
        return {
            cp_model.OPTIMAL: "OPTIMAL",
            cp_model.FEASIBLE: "FEASIBLE",
            cp_model.INFEASIBLE: "INFEASIBLE",
            cp_model.MODEL_INVALID: "MODEL_INVALID",
            cp_model.UNKNOWN: "UNKNOWN",
        }.get(status, str(status))


def solve_link_coverage(
    scene: dict,
    planning_state: Any,
    resource_state: Any,
    *,
    start_utc: str,
    hours: int,
    weather_enabled: bool,
    weather_snapshot: dict | None,
    method: str = "lexicographic",
    epsilon: float = 0.0,
    min_link_duration_s: int = 300,
    max_solver_seconds: float = MAX_SOLVER_SECONDS,
    weights: dict[str, float] | None = None,
    daily_requirements: dict[tuple[str, str], int] | None = None,
    high_elevation_requirements: dict[tuple[str, str], int] | None = None,
    high_elevation_thresholds: dict[tuple[str, str], float] | None = None,
    quality_enabled: bool = True,
    fairness_enabled: bool = True,
    high_elevation_enabled: bool = True,
    continuity_enabled: bool = True,
    allow_cross_station: bool = True,
    initial_state: dict | None = None,
    locked_assignments: dict[str, list[dict]] | None = None,
    continuous_daily_requirement: bool = False,
    min_station_dwell_s: int = 300,
    max_station_switches_per_satellite_day: int | None = 4,
    skip_coverage_phase: bool = False,
    relay: dict | None = None,
    relay_context: dict | None = None,
    link_strategy: str | None = None,
    relay_gain_s: int = 900,
    prepared: PreparedLinks | None = None,
    duration_cache: dict | None = None,
    nsga_population: int | None = None,
    nsga_generations: int | None = None,
    random_seed: int = 13,
) -> dict:
    # The minute-indexed model grows with the horizon.  Keep the caller's
    # setting as a per-24h baseline so 48/72 hour plans do not starve the
    # first lexicographic stage at the same wall-clock limit as a one-day plan.
    horizon_scale = max(1.0, float(hours) / 24.0)
    effective_solver_seconds = min(120.0, float(max_solver_seconds) * horizon_scale)
    prep_started = monotonic()
    prepared = prepared or prepare_links(
        scene,
        planning_state=planning_state,
        resource_state=resource_state,
        weather_enabled=weather_enabled,
        weather_snapshot=weather_snapshot,
        high_elevation_enabled=high_elevation_enabled,
        initial_state=initial_state,
    )
    full_horizon = (hours in (24, 48, 72) and len(prepared.days) * 24 == hours
                    and all(n == 1440 for n in prepared.day_minutes.values())
                    and not (initial_state or locked_assignments or relay_context or skip_coverage_phase))
    if not prepared.satellites or (not prepared.options and not full_horizon and not relay_context):
        return {
            "schema_version": 2,
            "model": "link_coverage",
            "method": method,
            "start_utc": scene.get("start_utc"),
            "end_utc": scene.get("end_utc"),
            "hours": hours,
            "error": "没有可用的卫星链路机会",
            "satellites": [],
            "coverage_segments": [],
            "antenna_segments": [],
            "days": [],
            "assigned": [],
            "metrics": {"total_coverage_s": 0},
            "solver": {"status": "NO_OPPORTUNITY", "phases": []},
        }
    if relay and (hours not in (24, 48, 72) or any(n != 1440 for n in prepared.day_minutes.values())):
        return {"error": "接力调度需要从北京时间零点开始，选择 24、48 或 72 小时", "solver": {"status": "INVALID"}}
    build_started = monotonic()
    settings = dict(
        start=parse_utc(start_utc),
        hours=hours,
        weather_enabled=weather_enabled,
        weather_snapshot=weather_snapshot,
        scene=scene,
        method=method,
        epsilon=epsilon,
        min_link_duration_s=min_link_duration_s,
        max_solver_seconds=effective_solver_seconds,
        baseline_max_solver_seconds=max_solver_seconds,
        nsga_population=nsga_population,
        nsga_generations=nsga_generations,
        random_seed=random_seed,
        weights=weights,
        daily_requirements=daily_requirements,
        high_elevation_requirements=high_elevation_requirements,
        high_elevation_thresholds=high_elevation_thresholds,
        quality_enabled=quality_enabled,
        fairness_enabled=fairness_enabled,
        high_elevation_enabled=high_elevation_enabled,
        continuity_enabled=continuity_enabled,
        allow_cross_station=allow_cross_station,
        initial_state=initial_state,
        locked_assignments=locked_assignments,
        continuous_daily_requirement=continuous_daily_requirement,
        min_station_dwell_s=min_station_dwell_s,
        max_station_switches_per_satellite_day=(
            max_station_switches_per_satellite_day
        ),
        skip_coverage_phase=skip_coverage_phase,
        relay=relay,
        relay_context=relay_context,
    )
    if full_horizon:
        from .daily_policy import solve_daily
        return solve_daily(prepared, settings, duration_cache, link_strategy, relay_gain_s)
    if (method in {"nsga2","nsga3"} and not initial_state and not locked_assignments
            and not relay_context and not skip_coverage_phase and hours in (24, 48, 72)):
        raise RuntimeError("独立 NSGA 需要从北京时间零点开始的完整日计划。")
    result = _solve_intervals(prepared, settings, duration_cache, prep_started, build_started)
    if relay_context and relay and relay.get("strategy"):
        from .daily_policy import describe_shortfalls, check_handoffs
        if result.get("error") and result["solver"]["status"] in ("INFEASIBLE","UNKNOWN"):
            previous = result["solver"]["status"]
            left = max(1, max_solver_seconds - (monotonic()-build_started))
            rescue = dict(settings, best_effort=True, max_solver_seconds=left, baseline_max_solver_seconds=left)
            result = _solve_intervals(prepared, rescue, None, prep_started, build_started)
            result["solver"].update(strict_status=previous, best_effort=True)
        if not result.get("error"):
            result["link_strategy"] = relay["strategy"]
            result["retained_relay_events"] = relay_context.get("pinned_events",[])
            describe_shortfalls(result, prepared)
            check_handoffs(result, prepared)
    return result


def _solve_intervals(prepared, settings, duration_cache, prep_started, build_started):
    relay, relay_context = settings["relay"], settings["relay_context"]
    initial_state, locked_assignments = settings["initial_state"], settings["locked_assignments"]
    method, epsilon = settings["method"], settings["epsilon"]
    max_solver_seconds = settings["baseline_max_solver_seconds"]
    model = CoverageModel(prepared, **settings)
    model.duration_cache = duration_cache
    solve_started = monotonic()
    baseline = None
    if (relay and not relay_context and not settings.get("best_effort")
            and not initial_state and not locked_assignments and not settings["skip_coverage_phase"]
            and all(s.link_setup_s + s.link_teardown_s > 0 for s in prepared.satellites)
            and all(_max_guard(a) * STEP_S + max(s.link_setup_s for s in prepared.satellites)
                    + max(s.link_teardown_s for s in prepared.satellites) < MIN_DAILY_CONTACT_S
                    for a in prepared.antenna_by_id.values())):
        # Reserve the same conservative turns for the reference and relay
        # searches. Every accepted solution is also checked at actual angles.
        fixed = CoverageModel(prepared, **{**settings, "relay": None, "fixed_reference": True})
        fixed.deadline = monotonic() + min(.25*max_solver_seconds, 1.75*len(prepared.days))
        repaired = fixed.intervals.day_bounds(fixed) if len(prepared.days) > 1 else None
        if repaired is not None:
            witness, status = repaired, cp_model.FEASIBLE
        else:
            witness, status = fixed._run("coverage")
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            baseline = witness.value(fixed.coverage_expr)
            model.intervals.hint_fixed(model, fixed.intervals, witness)
            if relay.get("gain_s"):
                used = model.model.new_bool_var("any_handoff")
                model.model.add(model.intervals.transitions == 0).only_enforce_if(used.Not())
                model.model.add(model.coverage_expr >= baseline + relay["gain_s"] *
                                model.intervals.transitions).only_enforce_if(used)
            elif not model.pareto_losses[-1] and (method != "epsilon" or epsilon == 0):
                model.model.add(model.coverage_expr >= baseline)
        model.baseline_elapsed = monotonic() - solve_started
    plan = model.solve()
    if baseline is not None:
        floor = baseline
        if model.pareto_losses[-1]:
            floor = epsilon_grid.duration_layers(baseline, model.pareto_losses)[-1][0]
        elif method == "epsilon":
            floor -= math.floor(baseline * epsilon / STEP_S) * STEP_S
        if plan.get("error") or plan["metrics"]["total_coverage_s"] < floor:
            plan = fixed._build_plan(witness, [{"objective": "fixed_fallback", "status": "FEASIBLE"}],
                                     status_override="FEASIBLE", complete_override=False)
            plan.update(relay=relay, relay_events=[])
            plan["metrics"]["relay_count"] = 0
            plan["solver"]["relay_fallback"] = True
        plan["solver"]["fixed_reference_s"] = baseline
    if initial_state or relay_context:
        plan["solver"]["replan_timings_s"] = {
            "links": round(build_started - prep_started, 3),
            "model": round(solve_started - build_started, 3),
            "solve_and_extract": round(monotonic() - solve_started, 3),
        }
    return plan
