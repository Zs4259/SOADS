"""Dynamic replanning for the satellite daily-link coverage model."""
from __future__ import annotations

import math
from time import monotonic
from collections import defaultdict
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo
from .link_quality import OBJECTIVES, objective_metrics, elevation_quality
from .link_coverage_engine import (
    BEIJING, MIN_DAILY_CONTACT_S, STEP_S, LinkOption, prepare_links, solve_link_coverage, station_signature,
)
from .orbit_api import build_orbit_scene
from .planning_models import PlanningPersistedData, SatelliteOut
from .replan_engine import (
    ReplanError,
    ReplanEvent,
    _apply_event,
    _event_label,
    _load_record,
    _now_utc,
    _parse_utc,
)
from .weather_sources import format_utc


def _iso(moment: datetime) -> str:
    return format_utc(moment)


def _sample_time(sample: dict[str, Any]) -> datetime:
    return _parse_utc(sample["at_utc"])


def _day_of(moment: datetime) -> str:
    return moment.astimezone(BEIJING).date().isoformat()


def _day_bounds(day: str) -> tuple[datetime, datetime]:
    start = datetime.fromisoformat(day).replace(tzinfo=BEIJING)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def _high_elevation_map(
    segments: list[dict[str, Any]],
    satellite_by_id: dict[str, SatelliteOut],
) -> dict[tuple[str, str], int]:
    """Seconds whose selected 2Ka+1S links are all at/above the threshold."""
    result: dict[tuple[str, str], int] = defaultdict(int)
    for segment in segments:
        satellite_id = str(segment.get("satellite_id") or "")
        satellite = satellite_by_id.get(satellite_id)
        if satellite is None:
            continue
        threshold = float(getattr(satellite, "high_elevation_min_deg", 30.0) or 0.0)
        for sample in segment.get("samples") or []:
            links = sample.get("links") or []
            if not links:
                continue
            if all(
                float(link.get("elevation_deg") or 0.0) >= threshold
                for link in links
            ):
                day = _day_of(_parse_utc(sample["at_utc"]))
                result[(satellite_id, day)] += STEP_S
    return result


def _segment_from_samples(
    segment: dict[str, Any],
    samples: list[dict[str, Any]],
    *,
    satellite_code: str = "",
    satellite_name: str = "",
) -> dict[str, Any] | None:
    if not samples:
        return None
    # Re-evaluate legacy snapshots with the same angular scale without
    # changing history records or the identities/times of frozen receivers.
    samples = sorted(deepcopy(samples), key=_sample_time)
    for sample in samples:
        links = sample.get("links", [])
        for link in links:
            for obsolete in ("rate_mbps", "loss_db", "margin_db"):
                link.pop(obsolete, None)
            link["quality"] = round(elevation_quality(link["elevation_deg"]), 4)
        sample["quality"] = round(sum(x["elevation_deg"] for x in links) / 270, 4)
    issues = []
    for sample in samples:
        links = sample.get("links") or []
        if links:
            issues.append([float(link.get("elevation_deg") or 0) for link in links])
    qualities = [
        float(sample["quality"])
        for sample in samples
        if sample.get("quality") is not None
    ]
    switch_count = 0
    switches = []
    previous = None
    for sample in samples:
        stations = station_signature(sample.get("links") or [])
        if previous is not None and stations != previous:
            switch_count += 1
            switches.append(
                {
                    "at_utc": sample["at_utc"],
                    "from": list(previous),
                    "to": list(stations),
                }
            )
        previous = stations
    elevations = [value for values in issues for value in values]
    return {
        "satellite_id": segment.get("satellite_id"),
        "satellite_code": satellite_code or segment.get("satellite_code", ""),
        "satellite_name": satellite_name or segment.get("satellite_name", ""),
        "start_utc": samples[0]["at_utc"],
        "end_utc": _iso(_sample_time(samples[-1]) + timedelta(seconds=STEP_S)),
        "duration_s": len(samples) * STEP_S,
        "switch_count": switch_count,
        "switches": switches,
        "avg_elevation_deg": round(sum(elevations) / len(elevations), 2)
        if elevations
        else None,
        "min_elevation_deg": round(min(elevations), 2) if elevations else None,
        "max_elevation_deg": round(max(elevations), 2) if elevations else None,
        "avg_quality": round(sum(qualities) / len(qualities), 4) if qualities else None,
        "min_quality": round(min(qualities), 4) if qualities else None,
        "max_quality": round(max(qualities), 4) if qualities else None,
        "samples": deepcopy(samples),
    }


def _before(samples: list[dict[str, Any]], cutoff: datetime) -> list[dict[str, Any]]:
    return [
        sample
        for sample in samples
        if _sample_time(sample) + timedelta(seconds=STEP_S) <= cutoff
    ]


def _at_or_before(samples: list[dict[str, Any]], end: datetime) -> list[dict[str, Any]]:
    return [
        sample
        for sample in samples
        if _sample_time(sample) + timedelta(seconds=STEP_S) <= end
    ]


def _coverage_map(
    segments: list[dict[str, Any]],
) -> dict[tuple[str, str], int]:
    coverage: dict[tuple[str, str], int] = defaultdict(int)
    for segment in segments:
        for sample in segment.get("samples") or []:
            day = _day_of(_sample_time(sample))
            coverage[(segment["satellite_id"], day)] += STEP_S
    return dict(coverage)


def _parent_future_assignments(
    parent_plan: dict[str, Any],
    freeze_before: datetime,
    plan_end: datetime,
) -> dict[str, dict[int, dict[str, Any]]]:
    """Parent coverage by satellite and future minute relative to freeze."""
    future: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for segment in parent_plan.get("coverage_segments") or []:
        satellite_id = segment["satellite_id"]
        for sample in segment.get("samples") or []:
            at_utc = _sample_time(sample)
            if at_utc < freeze_before or at_utc >= plan_end:
                continue
            minute = int(round((at_utc - freeze_before).total_seconds() / STEP_S))
            future[satellite_id][minute] = {
                "y": True,
                "links": [
                    [link["antenna_id"], link["band"]]
                    for link in sample.get("links") or []
                ],
            }
    return future


def _build_initial_state(
    parent_plan: dict[str, Any],
    plan_start: datetime,
    freeze_before: datetime,
    resources: Any,
    planning: PlanningPersistedData,
    min_link_duration_s: int,
) -> dict[str, Any]:
    """Execution state at the freeze boundary for run and antenna continuity."""
    y_by_satellite: dict[str, set[int]] = defaultdict(set)
    started_days = defaultdict(set)
    for segment in parent_plan.get("coverage_segments") or []:
        satellite_id = segment["satellite_id"]
        for sample in segment.get("samples") or []:
            at_utc = _sample_time(sample)
            if at_utc >= freeze_before:
                continue
            minute = int(round((at_utc - plan_start).total_seconds() / STEP_S))
            y_by_satellite[satellite_id].add(minute)
            started_days[satellite_id].add(_day_of(at_utc))
    freeze_minute = int(round((freeze_before - plan_start).total_seconds() / STEP_S))
    run_minutes = max(1, int(math.ceil(min_link_duration_s / STEP_S)))
    active_satellites: list[str] = []
    satellite_states: dict[str, dict[str, Any]] = {}
    for satellite in planning.satellites:
        if not satellite.enabled:
            continue
        active = (freeze_minute - 1) in y_by_satellite[satellite.id]
        elapsed_minutes = 0
        if active:
            active_satellites.append(satellite.id)
            index = freeze_minute - 1
            while index in y_by_satellite[satellite.id]:
                elapsed_minutes += 1
                index -= 1
        satellite_states[satellite.id] = {
            "active": active,
            "elapsed_s": elapsed_minutes * STEP_S,
            "idle_minutes": (freeze_minute - 1 - max(y_by_satellite[satellite.id])
                             if y_by_satellite[satellite.id] else None),
            "min_remaining_s": max(0, (run_minutes - elapsed_minutes) * STEP_S),
        }

    # Carry the last continuous assignment and the already spent daily
    # switch budget. A plan split at the freeze time is still one contact.
    stations = {}
    pointings = {}
    contacts = {}
    by_satellite = defaultdict(list)
    for segment in parent_plan.get("coverage_segments", []):
        by_satellite[segment["satellite_id"]].extend(segment.get("samples") or [])
    for sid, samples in by_satellite.items():
        previous, last, elapsed = (), None, 0
        changes = defaultdict(int)
        for sample in sorted(samples, key=_sample_time):
            moment = _sample_time(sample)
            if moment >= freeze_before:
                break
            links = sample.get("links") or []
            signature = station_signature(links)
            if last != moment:
                if last is not None and _day_of(last - timedelta(seconds=STEP_S)) != _day_of(moment):
                    previous = ()
                elapsed = 0
            if signature != previous:
                if previous:
                    changes[_day_of(moment)] += 1
                elapsed = 0
            elapsed += 1
            previous = signature
            last = moment + timedelta(seconds=STEP_S)
            for link in links:
                aid, band = link["antenna_id"], link["band"]
                bands = contacts.setdefault(sid, {}).setdefault(aid, {})
                idle = round((freeze_before - last).total_seconds() / STEP_S)
                old = bands.get(band, {})
                duration = old["elapsed_minutes"] if old.get("idle_minutes") == idle + 1 else 0
                bands[band] = {"idle_minutes": idle, "elapsed_minutes": duration + 1}
                if link.get("end_pointing") is not None and (
                    aid not in pointings or last > pointings[aid][0]
                ):
                    pointings[aid] = (last, link["end_pointing"])
        stations[sid] = {
            "links": list(previous) if last and (
                last == freeze_before or _day_of(last - timedelta(seconds=STEP_S)) == _day_of(freeze_before)
            ) else [],
            "elapsed_minutes": elapsed if last == freeze_before else 0,
            "changes": dict(changes),
        }

    antenna_last: dict[str, tuple[str, datetime]] = {}
    for segment in parent_plan.get("antenna_segments") or []:
        segment_start = _parse_utc(segment.get("start_utc", "1970-01-01T00:00:00Z"))
        if segment_start >= freeze_before:
            continue
        segment_end = _parse_utc(segment.get("end_utc", "1970-01-01T00:00:00Z"))
        if segment_end <= segment_start:
            continue
        clipped_end = min(segment_end, freeze_before)
        antenna_id = segment.get("antenna_id")
        if not antenna_id:
            continue
        previous = antenna_last.get(antenna_id)
        if previous is None or clipped_end > previous[1]:
            antenna_last[antenna_id] = (
                segment.get("satellite_id", ""),
                clipped_end,
            )

    satellite_by_id = {sat.id: sat for sat in planning.satellites}
    antenna_by_id = {antenna.id: antenna for antenna in resources.antennas}
    antennas: dict[str, dict[str, Any]] = {}
    for antenna_id, (satellite_id, last_end) in antenna_last.items():
        antenna = antenna_by_id.get(antenna_id)
        if antenna is None:
            continue
        buffer_s = float(antenna.prep_time_s) + float(antenna.settle_time_s)
        elapsed_since_end = max(0.0, (freeze_before - last_end).total_seconds())
        antennas[antenna_id] = {
            "satellite_id": satellite_id,
            "last_end_utc": _iso(last_end),
            "remaining_prep_s": buffer_s - elapsed_since_end,
            "idle_s": elapsed_since_end,
            "teardown_s": getattr(satellite_by_id.get(satellite_id), "link_teardown_s", 0),
            "pointing": pointings.get(antenna_id, (None, None))[1],
        }
    return {
        "at_utc": _iso(freeze_before),
        "single_daily_contact": bool(parent_plan.get("single_daily_contact") or parent_plan.get("hours", 0) >= 24),
        "started_days": {sid: sorted(days) for sid, days in started_days.items()},
        "stations": stations,
        "contacts": contacts,
        "active_satellites": active_satellites,
        "satellites": satellite_states,
        "antennas": antennas,
    }


def _affected_satellites(
    parent_plan: dict[str, Any],
    event: ReplanEvent,
    freeze_before: datetime,
    plan_end: datetime,
    resources: Any,
) -> set[str]:
    if event.kind == "demand":
        return {event.satellite_id} if event.satellite_id else set()
    if event.kind == "task":
        return set()
    event_start = _parse_utc(event.start_utc)
    event_end = _parse_utc(event.end_utc)
    window_start = max(freeze_before, event_start)
    station_antennas = [
        antenna
        for antenna in resources.antennas
        if antenna.enabled
        and (not event.station_id or antenna.station_id == event.station_id)
        and (not event.antenna_id or antenna.id == event.antenna_id)
    ]
    extra_s = max(
        (
            float(antenna.prep_time_s) + float(antenna.settle_time_s)
            for antenna in station_antennas
            if antenna.station_id == event.station_id
        ),
        default=0.0,
    )
    window_end = min(plan_end, event_end + timedelta(seconds=extra_s))
    affected: set[str] = set()
    for segment in parent_plan.get("coverage_segments") or []:
        for sample in segment.get("samples") or []:
            at_utc = _sample_time(sample)
            if at_utc < window_start or at_utc >= window_end:
                continue
            for link in sample.get("links") or []:
                if event.kind in {"station", "rain", "gust"}:
                    if link.get("station_id") == event.station_id:
                        affected.add(segment["satellite_id"])
                elif event.kind == "antenna":
                    if link.get("antenna_id") == event.antenna_id:
                        affected.add(segment["satellite_id"])
    # A receiving dish is already busy while acquiring and shadowing.
    for handoff in parent_plan.get("relay_events", []):
        if (_parse_utc(handoff["setup_utc"]) < window_end
                and _parse_utc(handoff["release_utc"]) > window_start):
            for side in ("from", "to"):
                if ((event.antenna_id and event.antenna_id == handoff[side+"_antenna_id"])
                        or (event.station_id and event.station_id == handoff[side+"_station_id"])):
                    affected.add(handoff["satellite_id"])
    return affected


def _conflict_satellites(
    parent_plan: dict[str, Any],
    affected: set[str],
    freeze_before: datetime,
    plan_end: datetime,
) -> set[str]:
    if not affected:
        return set(affected)
    affected_resources: set[tuple[str, str]] = set()
    for segment in parent_plan.get("antenna_segments") or []:
        segment_start = _parse_utc(segment.get("start_utc", "1970-01-01T00:00:00Z"))
        segment_end = _parse_utc(segment.get("end_utc", "1970-01-01T00:00:00Z"))
        if segment["satellite_id"] not in affected:
            continue
        if segment_end <= freeze_before or segment_start >= plan_end:
            continue
        affected_resources.add(
            (str(segment.get("station_id") or ""), str(segment.get("antenna_id") or ""))
        )
    conflict = set(affected)
    for segment in parent_plan.get("antenna_segments") or []:
        segment_start = _parse_utc(segment.get("start_utc", "1970-01-01T00:00:00Z"))
        segment_end = _parse_utc(segment.get("end_utc", "1970-01-01T00:00:00Z"))
        if segment_end <= freeze_before or segment_start >= plan_end:
            continue
        key = (str(segment.get("station_id") or ""), str(segment.get("antenna_id") or ""))
        if key in affected_resources:
            conflict.add(segment["satellite_id"])
    return conflict


def _build_player_plan(
    *,
    parent_record: dict[str, Any],
    parent_plan: dict[str, Any],
    parent_days: list[dict[str, Any]],
    frozen_segments: list[dict[str, Any]],
    new_plan: dict[str, Any],
    planning: PlanningPersistedData,
    target_by_key: dict[tuple[str, str], int],
    freeze_before: datetime,
    event: ReplanEvent,
) -> dict[str, Any]:
    parent_start = _parse_utc(parent_plan["start_utc"])
    parent_end = _parse_utc(parent_plan["end_utc"])
    satellite_by_id = {sat.id: sat for sat in planning.satellites}
    new_segments: list[dict[str, Any]] = []
    for segment in new_plan.get("coverage_segments") or []:
        samples = _at_or_before(segment.get("samples") or [], parent_end)
        rebuilt = _segment_from_samples(
            segment,
            samples,
            satellite_code=segment.get("satellite_code", ""),
            satellite_name=segment.get("satellite_name", ""),
        )
        if rebuilt:
            new_segments.append(rebuilt)
    coverage_segments = []
    for seg in sorted([*frozen_segments, *new_segments],
                      key=lambda row: (row["satellite_id"], row["start_utc"])):
        prev = coverage_segments[-1] if coverage_segments else None
        if prev and prev["satellite_id"] == seg["satellite_id"] and prev["end_utc"] == seg["start_utc"]:
            coverage_segments[-1] = _segment_from_samples(prev, prev["samples"] + seg["samples"])
        else:
            coverage_segments.append(seg)
    # Charge the first allocation of a new segment if it changed sites
    # relative to the preceding contact on the same Beijing day.
    for prior, current in zip(coverage_segments, coverage_segments[1:]):
        if prior["satellite_id"] != current["satellite_id"]:
            continue
        last, first = prior["samples"][-1], current["samples"][0]
        if _day_of(_sample_time(last)) != _day_of(_sample_time(first)):
            continue
        old, new = station_signature(last["links"]), station_signature(first["links"])
        if old != new:
            current["switches"].insert(0, {
                "at_utc": first["at_utc"], "from": list(old), "to": list(new),
            })
            current["switch_count"] = len(current["switches"])
    coverage_segments.sort(key=lambda row: row["start_utc"])
    single_daily = new_plan.get("single_daily_contact", False)
    # Validate the merged timeline independently, including frozen minutes
    # and midnight. A future contact cannot repair a break in the prefix.
    last_end, longest, current, runs = {}, defaultdict(int), defaultdict(int), defaultdict(int)
    for segment in coverage_segments:
        for sample in segment["samples"]:
            at = _sample_time(sample)
            key = (segment["satellite_id"], _day_of(at))
            if last_end.get(key) != at:
                runs[key] += 1
                current[key] = 0
            current[key] += STEP_S
            longest[key] = max(longest[key], current[key])
            last_end[key] = at + timedelta(seconds=STEP_S)
    frozen_cov = _coverage_map(frozen_segments)
    new_cov = _coverage_map(new_segments)
    high_by_key = _high_elevation_map(coverage_segments, satellite_by_id)

    # Recompute the final day table from the merged segments.
    parent_day_by_key = {
        (row["satellite_id"], row["date"]): row
        for row in parent_plan.get("days") or []
    }
    new_day_by_key = {
        (row["satellite_id"], row["date"]): row
        for row in new_plan.get("days") or []
    }
    for key,row in parent_day_by_key.items():
        new_day_by_key.setdefault(key,row)
    keys = sorted(
        set(parent_day_by_key) | set(new_day_by_key),
        key=lambda item: (item[1], item[0]),
    )
    final_days: list[dict[str, Any]] = []
    for key in keys:
        satellite_id, day = key
        parent_row = parent_day_by_key.get(key)
        new_row = new_day_by_key.get(key)
        target = target_by_key.get(
            key,
            int(
                (parent_row or {}).get("required_s")
                or (new_row or {}).get("required_s")
                or satellite_by_id.get(satellite_id).daily_min_link_s
            ),
        )
        covered = frozen_cov.get(key, 0) + new_cov.get(key, 0)
        if single_daily and (runs[key] > 1 or longest[key] != covered
                             or (longest[key] < target and not new_plan.get("partial"))):
            raise ReplanError(f"{satellite_id} 在 {day} 无法保持单段连续建链，已保留原计划")
        gap = max(0, target - covered)
        high_target = int(
            (parent_row or {}).get("high_elevation_required_s")
            or (new_row or {}).get("high_elevation_required_s")
            or 0
        )
        if not new_plan.get("high_elevation_enabled", True):
            high_target = 0
        high_cov = high_by_key.get(key, 0)
        high_gap = max(0, high_target - high_cov)
        # Full-day replanning recomputes weather availability, including zero.
        basis = new_row if new_plan.get("link_strategy") and new_row else parent_row
        opportunity_s = int((basis or new_row or {}).get("opportunity_s", 0))
        geometry_s = int(
            (parent_row or {}).get("geometry_opportunity_s")
            or (new_row or {}).get("geometry_opportunity_s")
            or 0
        )
        final_days.append(
            {
                "satellite_id": satellite_id,
                "satellite_code": (parent_row or new_row or {}).get("satellite_code")
                or satellite_by_id.get(satellite_id).code,
                "date": day,
                "required_s": target,
                "reason": (new_row or {}).get("reason") if gap or high_gap else None,
                "continuous_upper_s": (new_row or {}).get("continuous_upper_s"),
                "continuous_required": single_daily,
                "continuous_required_s": target if single_daily else 0,
                "longest_chain_s": longest[key],
                "coverage_s": covered,
                "gap_s": gap,
                "high_elevation_required_s": high_target,
                "high_elevation_s": high_cov,
                "high_elevation_gap_s": high_gap,
                "opportunity_s": opportunity_s,
                "geometry_opportunity_s": geometry_s,
                "status": (
                    "未达标"
                    if gap > 0 or high_gap > 0
                    else ("无需求" if target == 0 and high_target == 0 else "达标")
                ),
                "no_opportunity": geometry_s == 0,
            }
        )
    affected_days = [
        row
        for row in final_days
        if (
            (parent_day_by_key.get((row["satellite_id"], row["date"])) or {}).get("required_s")
            != row["required_s"]
            or (parent_day_by_key.get((row["satellite_id"], row["date"])) or {}).get("coverage_s")
            != row["coverage_s"]
            or (parent_day_by_key.get((row["satellite_id"], row["date"])) or {}).get("gap_s")
            != row["gap_s"]
        )
    ]

    # Satellite summaries are recomputed from the merged segments.
    segments_by_sat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for segment in coverage_segments:
        segments_by_sat[segment["satellite_id"]].append(segment)
    satellite_rows: list[dict[str, Any]] = []
    for satellite in planning.satellites:
        if not satellite.enabled:
            continue
        segments = segments_by_sat.get(satellite.id, [])
        quality_values = [
            float(sample["quality"])
            for segment in segments
            for sample in segment.get("samples") or []
            if sample.get("quality") is not None
        ]
        elevations = [
            float(link.get("elevation_deg") or 0)
            for segment in segments
            for sample in segment.get("samples") or []
            for link in sample.get("links") or []
        ]
        day_rows = [row for row in final_days if row["satellite_id"] == satellite.id]
        satellite_rows.append(
            {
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
                    int(row.get("high_elevation_s") or 0) for row in day_rows
                ),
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
                "coverage_s": sum(row["coverage_s"] for row in day_rows),
                "chain_count": len(segments),
                "longest_chain_s": max(
                    (int(segment.get("duration_s") or 0) for segment in segments),
                    default=0,
                ),
                "avg_chain_s": round(
                    sum(row["coverage_s"] for row in day_rows) / len(segments), 1
                )
                if segments
                else 0,
                "switch_count": sum(int(segment.get("switch_count") or 0) for segment in segments),
                "avg_elevation_deg": round(sum(elevations) / len(elevations), 2)
                if elevations
                else None,
                "avg_quality": round(sum(quality_values) / len(quality_values), 4)
                if quality_values
                else None,
                "days": day_rows,
                "status": "达标"
                if all(
                    row["gap_s"] == 0
                    and int(row.get("high_elevation_gap_s") or 0) == 0
                    for row in day_rows
                )
                else "未达标",
            }
        )

    total_coverage = sum(row["coverage_s"] for row in satellite_rows)
    total_gap = sum(row["gap_s"] for row in final_days)
    governed = [
        row
        for row in final_days
        if row["required_s"] > 0
        or int(row.get("high_elevation_required_s") or 0) > 0
    ]
    satisfied = [
        row
        for row in governed
        if row["gap_s"] == 0
        and int(row.get("high_elevation_gap_s") or 0) == 0
    ]
    ratios = [
        min(row["coverage_s"], row["required_s"]) / row["required_s"]
        for row in governed
        if row["required_s"] > 0
    ]
    frozen_summary = [
        {
            "satellite_id": segment["satellite_id"],
            "start_utc": segment["start_utc"],
            "end_utc": segment["end_utc"],
            "duration_s": segment["duration_s"],
        }
        for segment in frozen_segments
    ]
    adjustments = []
    for (satellite_id, day), target in sorted(target_by_key.items()):
        old = (parent_day_by_key.get((satellite_id, day)) or {}).get("required_s")
        if old is not None and int(old) != int(target):
            adjustments.append(
                {
                    "kind": "demand",
                    "satellite_id": satellite_id,
                    "date": day,
                    "before_required_s": int(old),
                    "after_required_s": int(target),
                }
            )
    parent_satellite_by_id = {
        row.get("satellite_id"): row for row in parent_plan.get("satellites") or []
    }
    for row in final_days:
        old = parent_day_by_key.get((row["satellite_id"], row["date"])) or {}
        if not old:
            continue
        changed = any(
            int(old.get(field) or 0) != int(row.get(field) or 0)
            for field in (
                "coverage_s", "gap_s", "longest_chain_s",
                "high_elevation_s", "high_elevation_gap_s",
            )
        )
        if changed:
            adjustments.append(
                {
                    "kind": "day",
                    "satellite_id": row["satellite_id"],
                    "satellite_code": row.get("satellite_code"),
                    "date": row["date"],
                    "before_coverage_s": int(old.get("coverage_s") or 0),
                    "after_coverage_s": int(row.get("coverage_s") or 0),
                    "before_gap_s": int(old.get("gap_s") or 0),
                    "after_gap_s": int(row.get("gap_s") or 0),
                    "before_longest_chain_s": int(old.get("longest_chain_s") or 0),
                    "after_longest_chain_s": int(row.get("longest_chain_s") or 0),
                    "before_high_elevation_s": int(old.get("high_elevation_s") or 0),
                    "after_high_elevation_s": int(row.get("high_elevation_s") or 0),
                }
            )
    for row in satellite_rows:
        old = parent_satellite_by_id.get(row["satellite_id"])
        if not old:
            continue
        before_quality = old.get("avg_quality")
        after_quality = row.get("avg_quality")
        before_switches = int(old.get("switch_count") or 0)
        after_switches = int(row.get("switch_count") or 0)
        before_chains = int(old.get("chain_count") or 0)
        after_chains = int(row.get("chain_count") or 0)
        if (
            before_quality != after_quality
            or before_switches != after_switches
            or before_chains != after_chains
        ):
            adjustments.append(
                {
                    "kind": "summary",
                    "satellite_id": row["satellite_id"],
                    "satellite_code": row.get("satellite_code"),
                    "date": "汇总",
                    "before_coverage_s": int(old.get("coverage_s") or 0),
                    "after_coverage_s": int(row.get("coverage_s") or 0),
                    "before_quality": before_quality,
                    "after_quality": after_quality,
                    "before_switch_count": before_switches,
                    "after_switch_count": after_switches,
                    "before_chain_count": before_chains,
                    "after_chain_count": after_chains,
                }
            )

    merged_antenna_segments: list[dict[str, Any]] = []
    for segment in parent_plan.get("antenna_segments") or []:
        segment_start = _parse_utc(segment.get("start_utc", "1970-01-01T00:00:00Z"))
        segment_end = _parse_utc(segment.get("end_utc", "1970-01-01T00:00:00Z"))
        if segment_start >= freeze_before:
            continue
        clipped_end = min(segment_end, freeze_before)
        if clipped_end <= segment_start:
            continue
        frozen_segment = deepcopy(segment)
        frozen_segment["end_utc"] = _iso(clipped_end)
        frozen_segment["duration_s"] = int(
            (clipped_end - segment_start).total_seconds()
        )
        frozen_segment["frozen"] = True
        merged_antenna_segments.append(frozen_segment)
    for segment in new_plan.get("antenna_segments") or []:
        segment_start = _parse_utc(segment.get("start_utc", "1970-01-01T00:00:00Z"))
        segment_end = _parse_utc(segment.get("end_utc", "1970-01-01T00:00:00Z"))
        if segment_start < freeze_before or segment_start >= parent_end:
            continue
        clipped_end = min(segment_end, parent_end)
        if clipped_end <= segment_start:
            continue
        replanned_segment = deepcopy(segment)
        replanned_segment["end_utc"] = _iso(clipped_end)
        replanned_segment["duration_s"] = int(
            (clipped_end - segment_start).total_seconds()
        )
        replanned_segment["frozen"] = False
        merged_antenna_segments.append(replanned_segment)
    merged_antenna_segments.sort(
        key=lambda item: (
            item.get("antenna_id", ""),
            item.get("start_utc", ""),
            item.get("satellite_id", ""),
        )
    )

    return {
        "schema_version": 2,
        "model": "link_coverage",
        "mode": "weather" if parent_plan.get("weather_applied") else "geometry",
        "replan": True,
        "single_daily_contact": single_daily,
        "method": new_plan.get("method") or parent_plan.get("method") or "lexicographic",
        "optimizer": new_plan.get("optimizer") or new_plan.get("method") or "lexicographic",
        "optimization_method": new_plan.get("method") or parent_plan.get("method") or "lexicographic",
        "optimization_weights": new_plan.get("optimization_weights") or {},
        "epsilon": new_plan.get("epsilon", parent_plan.get("epsilon", 0.02)),
        "continuous_daily_requirement": new_plan.get(
            "continuous_daily_requirement",
            parent_plan.get("continuous_daily_requirement", False),
        ),
        "min_station_dwell_s": new_plan.get("min_station_dwell_s", 300),
        "max_station_switches_per_satellite_day": new_plan.get(
            "max_station_switches_per_satellite_day",
            parent_plan.get("max_station_switches_per_satellite_day", 4),
        ),
        "min_link_duration_s": new_plan.get("min_link_duration_s", parent_plan.get("min_link_duration_s", 300)),
        "max_solver_seconds": new_plan.get("max_solver_seconds", parent_plan.get("max_solver_seconds", 30)),
        "quality_enabled": new_plan.get("quality_enabled", True),
        "objectives": new_plan.get("objectives", list(OBJECTIVES)),
        "high_elevation_enabled": new_plan.get("high_elevation_enabled", True),
        "continuity_enabled": new_plan.get("continuity_enabled", True),
        "allow_cross_station": new_plan.get("allow_cross_station", True),
        "optimizer_parameters": new_plan.get("optimizer_parameters") or parent_plan.get("optimizer_parameters") or {},
        "signal_requirement": "2 Ka + 1 S",
        "link_priorities": {
            satellite.id: {
                "ka1": satellite.link_priority.ka1,
                "ka2": satellite.link_priority.ka2,
                "s": satellite.link_priority.s,
            }
            for satellite in planning.satellites
            if satellite.enabled
        },
        "start_utc": _iso(parent_start),
        "end_utc": _iso(parent_end),
        "hours": parent_plan.get("hours"),
        "step_s": STEP_S,
        "weather_enabled": bool(parent_plan.get("weather_applied")),
        "weather_requested": bool(parent_plan.get("weather_applied")),
        "weather_applied": bool(parent_plan.get("weather_applied")),
        "weather_note": new_plan.get("weather_note"),
        "weather": parent_plan.get("weather"),
        "orbit_source": parent_plan.get("orbit_source"),
        "orbit_source_note": parent_plan.get("orbit_source_note"),
        "coverage_model": parent_plan.get("coverage_model"),
        "daily_requirements": {
            satellite.id: satellite.daily_min_link_s
            for satellite in planning.satellites
            if satellite.enabled
        },
        "days": final_days,
        "satellites": satellite_rows,
        "coverage_segments": coverage_segments,
        "antenna_segments": merged_antenna_segments,
        "assigned": [],
        "pending": [],
        "errors": [],
        "conflicts": [],
        "metrics": {
            "satellite_count": len(satellite_rows),
            "satisfied_satellite_days": len(satisfied),
            "governed_satellite_days": len(governed),
            "continuity_required_days": len(governed) if single_daily else 0,
            "continuity_constrained_days": len(governed) if single_daily else 0,
            "continuity_satisfied_days": sum(r["gap_s"]==0 for r in governed) if single_daily else 0,
            "total_high_elevation_gap_s": sum(r["high_elevation_gap_s"] for r in final_days),
            "total_coverage_s": total_coverage,
            "total_switch_count": sum(row["switch_count"] for row in satellite_rows),
            "total_gap_s": total_gap,
            "total_chain_count": sum(int(row["chain_count"]) for row in satellite_rows),
            "average_chain_s": round(total_coverage / max(1, sum(int(row["chain_count"]) for row in satellite_rows)), 1),
            "longest_chain_s": max(
                (int(row["longest_chain_s"]) for row in satellite_rows), default=0
            ),
            **objective_metrics(final_days, coverage_segments),
            "worst_satisfaction_ratio": round(min(ratios), 4) if ratios else 1.0,
            "no_opportunity_satellite_days": sum(
                1 for row in governed if row.get("no_opportunity")
            ),
            "high_elevation_required_days": sum(
                1
                for row in final_days
                if int(row.get("high_elevation_required_s") or 0) > 0
            ),
            "high_elevation_satisfied_days": sum(
                1
                for row in final_days
                if int(row.get("high_elevation_required_s") or 0) > 0
                and int(row.get("high_elevation_gap_s") or 0) == 0
            ),
            "total_high_elevation_s": sum(
                int(row.get("high_elevation_s") or 0) for row in final_days
            ),
        },
        "unmet": [
            row
            for row in final_days
            if row["gap_s"] > 0
            or int(row.get("high_elevation_gap_s") or 0) > 0
        ],
        "affected": affected_days,
        "solver": {
            **(new_plan.get("solver") or {}),
            "replan_from": parent_plan.get("start_utc"),
            "freeze_before_utc": _iso(freeze_before),
        },
        "frozen": {
            "cutoff_utc": _iso(freeze_before),
            "segments": frozen_summary,
        },
        "adjustments": adjustments,
        "trigger_event": event.model_dump(mode="json"),
        "event_label": _event_label(event),
    }


def _replan_policy(parent, policy):
    prior = parent.get("relay") or {}
    strategy = policy.get("link_strategy") or parent.get("link_strategy") or (
        "relay" if prior else "fixed")
    if parent.get("hours") not in (24,48,72) or _parse_utc(parent["start_utc"]).astimezone(BEIJING).time() != datetime.min.time():
        if policy.get("link_strategy") or policy.get("relay"):
            raise ReplanError("选择建链策略需要从北京时间零点开始的完整日计划")
        return prior or None
    config = {**prior, **(policy.get("relay") or {})}
    limit = config.get("max_per_link",2)
    if prior.get("strategy")=="fixed" and not policy.get("relay"):
        limit = 2
    gain = policy.get("relay_gain_s")
    if gain is None:
        gain = parent.get("relay_gain_s",900) if parent.get("link_strategy")=="auto" else 900
    return dict(strategy=strategy, max_per_link=0 if strategy=="fixed" else limit,
                overlap_s=config.get("overlap_s",60), gain_s=gain if strategy=="auto" else 0)


def _reconcile_weather(prepared, parent, start, cut, affected):
    """Restore only executed minutes. Unlock future contacts invalidated by
    wind lead, recovery or terminal times beyond the raw event interval."""
    restored = set()
    def account(sid,aid,band,t,sample):
        key = sid,aid,band,t
        if key in prepared.options or t<0:
            return
        if t>=cut:
            affected.add(sid)
            return
        station = prepared.antenna_by_id[aid].station_id
        elevation = prepared.angles[sid,station][t][0]
        quality = elevation_quality(sample.get("elevation_deg", elevation))
        prepared.options[key] = LinkOption(sid, aid, station, band, t,
            sample.get("elevation_deg", elevation), quality, quality)
        restored.add((sid,prepared.minute_day[t]))
    for bar in parent["coverage_segments"]:
        for sample in bar["samples"]:
            t = int((_sample_time(sample)-start).total_seconds()//STEP_S)
            for link in sample["links"]:
                account(bar["satellite_id"],link["antenna_id"],link["band"],t,link)
    for e in parent.get("relay_events",[]):
        first,last = [int((_parse_utc(e[k])-start).total_seconds()//STEP_S)
                      for k in ("ready_utc","switch_utc")]
        for t in range(first,last):
            account(e["satellite_id"],e["to_antenna_id"],e["band"],t,{})
    if restored:
        from .relay_intervals import runs
        times = defaultdict(set)
        for sid,_,_,t in prepared.options:
            key = sid,prepared.minute_day[t]
            if key in restored:
                times[key].add(t)
        for key,values in times.items():
            prepared.mode_opportunity[key] = len(values)
            prepared.mode_max_run[key] = max(b-a for a,b in runs(values))


def execute_coverage_replan(
    parent_record: dict[str, Any],
    event: ReplanEvent,
    history_store,
    *,
    freeze_before_utc: str | None = None,
    expand_scope: bool = False,
    scope: str = "local",
    cache_state=None,
    compact_response: bool = False,
    method: str | None = None,
    policy: dict | None = None,
) -> dict[str, Any]:
    policy = policy or {}
    started = monotonic()
    parent_plan = parent_record.get("plan") or {}
    if parent_plan.get("model") != "link_coverage":
        raise ReplanError("该计划不是每日建链覆盖模型")
    resources, planning, _tasks, satellites = _load_record(parent_record)
    plan_start = _parse_utc(parent_plan["start_utc"])
    plan_end = _parse_utc(parent_plan["end_utc"])
    # Keep the full plan weather (including the effective restriction blocks).
    # The history snapshot intentionally stores only the forecast tables and
    # does not carry ``blocks``; using it here made replan results unreadable
    # in the antenna/weather legend (which expects blocks to exist).
    parent_weather = parent_plan.get("weather") or parent_record.get("weather_snapshot")
    weather_enabled = bool(parent_plan.get("weather_applied"))
    if event.kind == "rain":
        raise ReplanError("降雨仅作气象记录，已取消雨衰计算。请使用阵风或设备停用事件。")
    if event.kind == "gust" and not weather_enabled:
        raise ReplanError("几何覆盖计划没有气象快照，不能应用天气事件")
    if event.kind == "task":
        raise ReplanError("覆盖模型不支持临时任务事件，请使用每日建链需求事件")

    hours = deepcopy(parent_weather.get("hours")) if parent_weather else None
    modified_resources = resources.model_copy(deep=True)
    modified_hours = hours
    event_info = None
    if event.kind in {"rain", "gust", "antenna", "station"}:
        modified_resources, _modified_tasks, modified_hours, event_info = _apply_event(
            event, resources, [], hours, satellites
        )

    planning_modified = planning.model_copy(deep=True)
    target_by_key: dict[tuple[str, str], int] = {
        (row["satellite_id"], row["date"]): int(row["required_s"])
        for row in parent_plan.get("days") or []
    }
    if parent_plan.get("single_daily_contact") or parent_plan.get("hours", 0) >= 24:
        target_by_key = {key: max(value, MIN_DAILY_CONTACT_S) for key, value in target_by_key.items()}
    if event.kind == "demand":
        satellite = next(
            (item for item in planning_modified.satellites if item.id == event.satellite_id),
            None,
        )
        if satellite is None or not satellite.enabled:
            raise ReplanError("每日需求事件的目标卫星不存在或未启用")
        new_daily = int(event.min_service_duration_s or 0)
        if new_daily <= 0:
            raise ReplanError("每日需求事件必须填写正的每日最低建链时长")
        planning_modified.satellites = [
            item.model_copy(update={"daily_min_link_s": new_daily, "updated_at": _now_utc()})
            if item.id == satellite.id
            else item
            for item in planning_modified.satellites
        ]
        for (satellite_id, day), _target in list(target_by_key.items()):
            if satellite_id != satellite.id:
                continue
            day_start, day_end = _day_bounds(day)
            if day_start < _parse_utc(event.end_utc) and day_end > _parse_utc(event.start_utc):
                target_by_key[(satellite_id, day)] = max(
                    target_by_key[(satellite_id, day)], new_daily
                )
        event_info = {"id": "evt-demand", "kind": "demand", "label": _event_label(event)}

    effective_scope = "all" if expand_scope else scope
    if freeze_before_utc:
        freeze_before = _parse_utc(freeze_before_utc)
    else:
        freeze_before = _parse_utc(event.start_utc)
    previous_cut = (parent_plan.get("frozen") or {}).get("cutoff_utc")
    if previous_cut:
        freeze_before = max(freeze_before,_parse_utc(previous_cut))
    freeze_before = min(max(freeze_before, plan_start), plan_end)
    if freeze_before >= plan_end:
        raise ReplanError("重排时刻已经到达计划结束时间")

    frozen_segments: list[dict[str, Any]] = []
    for segment in parent_plan.get("coverage_segments") or []:
        samples = _before(segment.get("samples") or [], freeze_before)
        rebuilt = _segment_from_samples(
            segment,
            samples,
            satellite_code=segment.get("satellite_code", ""),
            satellite_name=segment.get("satellite_name", ""),
        )
        if rebuilt:
            frozen_segments.append(rebuilt)
    frozen_coverage = _coverage_map(frozen_segments)
    satellite_by_id_for_high = {
        satellite.id: satellite for satellite in planning.satellites
    }
    frozen_high = _high_elevation_map(
        frozen_segments, satellite_by_id_for_high
    )
    parent_high_targets = {
        (row["satellite_id"], row["date"]): int(
            row.get("high_elevation_required_s") or 0
        )
        for row in parent_plan.get("days") or []
    }
    parent_high_thresholds = {
        (row["satellite_id"], row["date"]): float(
            row.get("high_elevation_min_deg")
            or getattr(
                satellite_by_id_for_high.get(row["satellite_id"]),
                "high_elevation_min_deg",
                30.0,
            )
            or 30.0
        )
        for row in parent_plan.get("days") or []
    }
    if policy.get("high_elevation_enabled") and not parent_plan.get("high_elevation_enabled", True):
        from .planning_models import satellite_day_plan
        for key in parent_high_targets:
            satellite = satellite_by_id_for_high.get(key[0])
            if satellite:
                configured = satellite_day_plan(satellite, key[1]) or satellite
                parent_high_targets[key] = int(configured.high_elevation_min_duration_s or 0)
                parent_high_thresholds[key] = configured.high_elevation_min_deg
    remaining_high_targets = {
        key: max(0, target - frozen_high.get(key, 0))
        for key, target in parent_high_targets.items()
        if target > 0
    }
    remaining_targets = {
        key: max(0, target - frozen_coverage.get(key, 0))
        for key, target in target_by_key.items()
    }
    relay = _replan_policy(parent_plan,policy)
    dwell = policy.get("min_station_dwell_s")
    if dwell is None:
        dwell = int(parent_plan.get("min_station_dwell_s",300))
    # For MBB a standby reservation can cross the freeze before the first
    # payload minute. Keep full-day endpoints and pin the physical prefix.
    orbit_from = plan_start if relay else freeze_before
    remaining_hours = max(1, int(math.ceil((plan_end - orbit_from).total_seconds() / 3600)))
    modified_resources = modified_resources.model_copy(update={"updated_at": _now_utc()})
    planning_solver = planning_modified.model_copy(update={"updated_at": _now_utc()})
    # A replan needs ground tracks only. RF and weather are recomputed from
    # this event's snapshot even on a cache hit.
    orbit_start = monotonic()
    scene_key = (format_utc(orbit_from), remaining_hours, STEP_S,
                 tuple((s.id, s.tle_line1, s.tle_line2) for s in planning_solver.satellites))
    previous, scene = getattr(cache_state, "replan_scene", (None, None))
    if previous != scene_key:
        scene = build_orbit_scene(scene_key[0], remaining_hours, STEP_S, planning_solver,
                                  modified_resources, visibility_details=False)
        if cache_state is not None:
            cache_state.replan_scene = (scene_key, scene)
    # The last hour can be partial. Never mutate the shared orbit table.
    scene = {**scene, "end_utc": format_utc(plan_end)}
    orbit_done = monotonic()
    modified_weather = None
    if parent_weather is not None:
        modified_weather = deepcopy(parent_weather)
        modified_weather["hours"] = modified_hours
    parent_params = parent_plan.get("optimizer_parameters") or {}
    inherited_method = (
        parent_plan.get("method")
        or parent_plan.get("optimization_method")
        or "lexicographic"
    )
    method = method or inherited_method
    if method not in {"lexicographic", "weighted_sum", "epsilon", "pareto_scan", "nsga2", "nsga3"}:
        method = "lexicographic"
    prior = parent_plan.get("objectives") or []
    current = bool(prior) and set(prior) <= set(OBJECTIVES) and "shortest_coverage_s" in parent_plan["metrics"]
    objectives = policy.get("objectives") or (prior if current else OBJECTIVES)
    if len(set(objectives)) != len(objectives):
        raise ReplanError("优化目标不能重复")
    inherited_weights = policy.get("coverage_weights")
    if inherited_weights is None and current and inherited_method == "weighted_sum":
        inherited_weights = parent_plan.get("optimization_weights") or parent_params.get("weights")
    if method == "weighted_sum":
        defaults = {"coverage": 50, "shortest": 30, "quality": 20}
        active = ["coverage" if k == "duration" else k for k in objectives]
        inherited_weights = {**defaults, **(inherited_weights or {})}
        if not any(inherited_weights[k] > 0 for k in active):
            if policy.get("coverage_weights") is not None:
                raise ReplanError("已选目标的权重之和必须大于 0")
            inherited_weights = defaults
    inherited_epsilon = float(
        parent_plan.get("epsilon")
        if parent_plan.get("epsilon") is not None
        else parent_params.get("epsilon", 0.02)
    )
    if policy.get("coverage_epsilon") is not None:
        inherited_epsilon = policy["coverage_epsilon"]
    inherited_min_link_s = int(
        parent_plan.get("min_link_duration_s")
        or parent_params.get("min_link_duration_s")
        or 300
    )
    inherited_max_solver_s = float(
        parent_plan.get("max_solver_seconds")
        or parent_params.get("max_solver_seconds")
        or 30
    )
    inherited_high_elevation = bool(
        parent_plan.get(
            "high_elevation_enabled", parent_params.get("high_elevation_enabled", True)
        )
    )
    inherited_continuity = bool(
        parent_plan.get(
            "continuity_enabled", parent_params.get("continuity_enabled", True)
        )
    )
    inherited_cross_station = bool(
        parent_plan.get(
            "allow_cross_station", parent_params.get("allow_cross_station", True)
        )
    )
    if policy.get("high_elevation_enabled") is not None:
        inherited_high_elevation = policy["high_elevation_enabled"]
    if policy.get("allow_cross_station") is not None:
        inherited_cross_station = policy["allow_cross_station"]
    inherited_continuous_daily = bool(
        parent_plan.get(
            "continuous_daily_requirement",
            parent_params.get("continuous_daily_requirement", False),
        )
    )
    inherited_station_switch_cap = parent_plan.get(
        "max_station_switches_per_satellite_day",
        parent_params.get("max_station_switches_per_satellite_day", 4),
    )
    inherited_station_switch_cap = policy.get("max_station_switches_per_satellite_day",
                                              inherited_station_switch_cap)
    remaining_minutes = int(
        round((plan_end - freeze_before).total_seconds() / STEP_S)
    )
    initial_state = _build_initial_state(
        parent_plan,
        plan_start,
        freeze_before,
        resources,
        planning,
        inherited_min_link_s,
    )
    direct_affected = _affected_satellites(
        parent_plan, event, freeze_before, plan_end, resources
    )
    prepared = None
    if relay:
        prepared = prepare_links(scene, planning_state=planning_solver, resource_state=modified_resources,
            weather_enabled=weather_enabled,weather_snapshot=modified_weather,
            high_elevation_enabled=inherited_high_elevation)
        cut = int((freeze_before-plan_start).total_seconds()//STEP_S)
        _reconcile_weather(prepared,parent_plan,plan_start,cut,direct_affected)
    if effective_scope == "all":
        adjustable_satellites = {
            satellite.id for satellite in planning_modified.satellites if satellite.enabled
        }
    elif effective_scope == "conflict":
        adjustable_satellites = _conflict_satellites(
            parent_plan, direct_affected, freeze_before, plan_end
        )
    else:
        adjustable_satellites = set(direct_affected)
    future_assignments = _parent_future_assignments(
        parent_plan, freeze_before, plan_end
    )
    locked_assignments: dict[str, list[dict[str, Any]]] = {}
    for satellite in planning_modified.satellites:
        if not satellite.enabled or satellite.id in adjustable_satellites:
            continue
        locked_assignments[satellite.id] = [
            future_assignments.get(satellite.id, {}).get(
                minute, {"y": False, "links": []}
            )
            for minute in range(max(0, remaining_minutes))
        ]
    relay_context = None
    if relay:
        runs = defaultdict(dict)
        for segment in parent_plan["coverage_segments"]:
            for sample in segment["samples"]:
                moment = _sample_time(sample)
                minute = int((moment-plan_start).total_seconds() // STEP_S)
                day = runs[segment["satellite_id"], _day_of(moment)]
                for link in sample["links"]:
                    lane = link["antenna_id"], link["band"]
                    day[lane] = min(day.get(lane, (minute,))[0], minute), minute + 1
        pinned_edges = defaultdict(list)
        pinned_events = []
        for e in parent_plan.get("relay_events", []):
            if e["satellite_id"] in locked_assignments or _parse_utc(e["setup_utc"]) < freeze_before:
                pinned_events.append(e)
                when = _parse_utc(e["switch_utc"])
                pinned_edges[e["satellite_id"], _day_of(when)].append((
                    e["from_antenna_id"], e["to_antenna_id"], e["band"],
                    int((when-plan_start).total_seconds() // STEP_S)))
        relay_context = {"runs": runs, "pinned_edges": pinned_edges, "locked": set(locked_assignments),
                         "cut": cut, "pinned_events": pinned_events,
                         "prior_dwell_s": parent_plan.get("min_station_dwell_s",300)}
    new_plan = solve_link_coverage(
        scene,
        planning_solver,
        modified_resources,
        start_utc=format_utc(orbit_from),
        hours=remaining_hours,
        relay=relay,
        relay_context=relay_context,
        prepared=prepared,
        weather_enabled=weather_enabled,
        weather_snapshot=modified_weather,
        method=method,
        epsilon=inherited_epsilon,
        nsga_population=max(6, parent_params.get("population") or 6),
        nsga_generations=max(2, parent_params.get("generations") or 3),
        random_seed=parent_params.get("random_seed", 13),
        min_link_duration_s=inherited_min_link_s,
        max_solver_seconds=inherited_max_solver_s,
        objectives=objectives,
        weights=inherited_weights,
        daily_requirements=target_by_key if relay else remaining_targets,
        high_elevation_requirements=parent_high_targets if relay else remaining_high_targets,
        high_elevation_thresholds=parent_high_thresholds,
        high_elevation_enabled=inherited_high_elevation,
        continuity_enabled=inherited_continuity,
        allow_cross_station=inherited_cross_station,
        continuous_daily_requirement=inherited_continuous_daily,
        min_station_dwell_s=dwell,
        max_station_switches_per_satellite_day=(
            int(inherited_station_switch_cap)
            if inherited_station_switch_cap is not None
            else None
        ),
        initial_state=None if relay else initial_state,
        locked_assignments=None if relay else locked_assignments,
    )
    if new_plan.get("error"):
        raise ReplanError(f"重排求解失败：{new_plan['error']}")
    if relay:
        for e in parent_plan.get("relay_events", []):
            if (e["satellite_id"] in locked_assignments or _parse_utc(e["setup_utc"]) < freeze_before) and e not in new_plan["relay_events"]:
                raise ReplanError("接力重排改变了已经开始的交接，已保留原计划")
        # Reuse the normal merge routine, retaining the original measurements
        # and absolute timestamps for already executed payload.
        future = _parent_future_assignments(new_plan, plan_start, plan_end)
        original = _parent_future_assignments(parent_plan, plan_start, plan_end)
        for sat in planning_solver.satellites:
            sid = sat.id
            until = remaining_hours * 60 if sid in locked_assignments else relay_context["cut"]
            def frozen(table):
                return {t: sorted(map(tuple, row["links"])) for t, row in table.get(sid, {}).items()
                        if t < until}
            if frozen(original) != frozen(future):
                raise ReplanError("接力重排改变了冻结或锁定链路，已保留原计划")
        if event.kind in {"gust", "rain"}:
            name = "阵风" if event.kind == "gust" else "降雨"
            for row in new_plan["unmet"]:
                sid = row["satellite_id"]
                lanes = runs.get((sid, row["date"]), {})
                lost = any(a < cut < b and prepared.antenna_by_id[aid].station_id == event.station_id
                           and (sid, aid, band, cut) not in prepared.options
                           for (aid, band), (a, b) in lanes.items())
                if lost and cut not in future.get(sid, {}) and row["gap_s"]:
                    row["reason"] = (f"{name}重排时，原站链路在冻结截止时已不可用，未能无缝接力。"
                                     "保留已执行部分，当天不拼接恢复后的时段。")
                    if row["high_elevation_gap_s"]:
                        row["reason"] += "高仰角时长也未达标。"
        for segment in new_plan["coverage_segments"]:
            segment["samples"] = [x for x in segment["samples"] if _sample_time(x) >= freeze_before]
        for segment in new_plan["antenna_segments"]:
            if _parse_utc(segment["start_utc"]) < freeze_before < _parse_utc(segment["end_utc"]):
                segment["start_utc"] = _iso(freeze_before)
    final_plan = _build_player_plan(
        parent_record=parent_record,
        parent_plan=parent_plan,
        parent_days=parent_plan.get("days") or [],
        frozen_segments=frozen_segments,
        new_plan=new_plan,
        planning=planning_solver,
        target_by_key=target_by_key,
        freeze_before=freeze_before,
        event=event,
    )
    final_plan["partial"] = bool(final_plan["unmet"])
    if relay:
        final_plan["link_strategy"] = relay.get("strategy", "relay")
        final_plan["relay_gain_s"] = relay.get("gain_s", 0)
        final_plan["optimizer_parameters"].update(link_strategy=relay["strategy"],
            relay_gain_s=relay["gain_s"], max_solver_seconds=inherited_max_solver_s)
        final_plan["max_solver_seconds"] = inherited_max_solver_s
        final_plan["retained_relay_events"] = pinned_events
        if final_plan["link_strategy"] != "fixed" or pinned_events:
            final_plan["relay"] = relay
        final_plan["relay_events"] = new_plan["relay_events"]
        final_plan["metrics"]["relay_count"] = len(final_plan["relay_events"])
        final_plan["boundary_validation"] = new_plan["boundary_validation"]
    final_plan["weather"] = modified_weather
    final_plan["replan_scope"] = effective_scope
    final_plan["affected_satellites"] = sorted(direct_affected)
    final_plan["adjusted_satellites"] = sorted(adjustable_satellites)
    final_plan["locked_satellites"] = sorted(locked_assignments)
    final_plan["initial_state"] = initial_state
    unresolved = bool(final_plan.get("unmet"))
    if unresolved and effective_scope == "local":
        next_scope = "conflict"
    elif unresolved and effective_scope == "conflict":
        next_scope = "all"
    else:
        next_scope = None
    final_plan["solver"]["replan_timings_s"] = {
        **final_plan["solver"].get("replan_timings_s", {}),
        "orbit": round(orbit_done - orbit_start, 3),
        "before_save": round(monotonic() - started, 3),
    }
    final_plan["solver"]["orbit_cache_hit"] = previous == scene_key
    resource_snapshot = modified_resources.model_dump(mode="json")
    tle_snapshot = [sat.model_dump(mode="json") for sat in planning_solver.satellites]
    history_metadata = history_store.save_replan(
        parent_record["id"],
        final_plan,
        resource_snapshot,
        [],
        tle_snapshot,
        modified_weather,
        name="覆盖模型动态重排",
        trigger_event=event.model_dump(mode="json"),
        adjustments=final_plan.get("adjustments"),
        frozen=final_plan.get("frozen"),
    )
    final_plan["history"] = history_metadata
    # The workbench already holds the parent and receives the new plan
    # below. Return only the additional state needed for the next event.
    extra = {"old_plan": parent_plan}
    if compact_response:
        extra = {"next_parent": {
            **history_metadata,
            "id": history_metadata["plan_id"],
            "resource_snapshot": resource_snapshot,
            "tle_snapshot": tle_snapshot,
            "task_snapshot": [],
        }}
    return {
        "plan": final_plan,
        "history": history_metadata,
        "event": event_info,
        "event_label": _event_label(event),
        "affected_tasks": [],
        "adjustments": final_plan.get("adjustments") or [],
        "frozen": final_plan.get("frozen"),
        "requires_expansion": bool(next_scope),
        "next_scope": next_scope,
        "scope": effective_scope,
        "affected_satellites": sorted(direct_affected),
        "adjusted_satellites": sorted(adjustable_satellites),
        "locked_satellites": sorted(locked_assignments),
        **extra,
    }
