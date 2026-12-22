from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import combinations
from typing import Any

from ortools.sat.python import cp_model

DEFAULT_WEIGHTS = {
    "priority": 35.0,
    "completion": 25.0,
    "data": 20.0,
    "station_penalty": 20.0,
    "switch_penalty": 50.0,
}
SWITCH_SPLITS = (0.25, 0.5, 0.75)


@dataclass
class BandSlot:
    antenna_id: str
    station_id: str
    band: str
    rate_mbps: float
    intervals: list[tuple[int, int]]


@dataclass
class Candidate:
    task: Any
    antenna_ids: list[str]
    station_ids: list[str]
    assignments: list[dict[str, Any]]
    rate_mbps: float
    duration_s: int
    data_gb: float
    window_start_s: int
    window_end_s: int
    candidate_index: int = -1
    segments: list[dict[str, Any]] = field(default_factory=list)
    switch_count: int = 0
    # Fixed weather paths reserve setup before each acquisition.
    usage: list[tuple[str, int, int]] = field(default_factory=list)


@dataclass
class CandidateGeneration:
    candidates: list[Candidate] = field(default_factory=list)
    reason: str | None = None


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def state_fingerprint(resource_state: Any, planning_state: Any) -> str:
    payload = {
        "resources": resource_state.model_dump(mode="json"),
        "planning": planning_state.model_dump(mode="json"),
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _ceil_seconds(value: float) -> int:
    return int(math.ceil(value - 1e-9))


def _rate_mbps(antenna: Any, band: str) -> float:
    """几何调度使用晴空余量查速率档。"""
    if band == "Ka":
        config = antenna.ka
        if config is None or config.clear_sky_margin_db < config.min_remaining_margin_db:
            return 0.0
        margin = config.clear_sky_margin_db
        for point in sorted(config.rate_profile, key=lambda item: item.margin_db, reverse=True):
            if margin >= point.margin_db:
                return float(point.rate_mbps)
        return 0.0
    if band == "S":
        config = antenna.s
        return float(config.max_data_rate_mbps) if config is not None else 0.0
    return 0.0


def _intersect_intervals(
    interval_lists: list[list[tuple[int, int]]],
    lower: int,
    upper: int,
) -> list[tuple[int, int]]:
    current = [(lower, upper)]
    for intervals in interval_lists:
        if not current:
            break
        current = _intersect_two(current, intervals)
    return current


def _intersect_two(
    left: list[tuple[int, int]],
    right: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    i = 0
    j = 0
    while i < len(left) and j < len(right):
        start = max(left[i][0], right[j][0])
        end = min(left[i][1], right[j][1])
        if end > start:
            result.append((start, end))
        if left[i][1] <= right[j][1]:
            i += 1
        else:
            j += 1
    return result


def _subtract_intervals(
    intervals: list[tuple[int, int]],
    blocks: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    remaining = list(intervals)
    for block_start, block_end in blocks:
        next_remaining: list[tuple[int, int]] = []
        for start, end in remaining:
            if block_end <= start or block_start >= end:
                next_remaining.append((start, end))
                continue
            if start < block_start:
                next_remaining.append((start, min(end, block_start)))
            if end > block_end:
                next_remaining.append((max(start, block_end), end))
        remaining = next_remaining
    return [(start, end) for start, end in remaining if end > start]


def _relative_outages(
    intervals: list[Any],
    horizon_start: datetime,
    horizon_seconds: int,
) -> list[tuple[int, int]]:
    blocks: list[tuple[int, int]] = []
    for interval in intervals or []:
        start = _parse_utc(interval.start_utc)
        end = _parse_utc(interval.end_utc)
        start_s = max(0, int((start - horizon_start).total_seconds()))
        end_s = min(horizon_seconds, int((end - horizon_start).total_seconds()))
        if end_s > start_s:
            blocks.append((start_s, end_s))
    return blocks


def _band_slots(
    scene: dict[str, Any],
    task: Any,
    antenna_map: dict[str, Any],
    station_map: dict[str, Any],
) -> list[BandSlot]:
    step = int(scene["step_s"])
    horizon_start = _parse_utc(scene["start_utc"])
    horizon_seconds = int(
        (_parse_utc(scene["end_utc"]) - horizon_start).total_seconds()
    )
    allowed_stations = set(task.allowed_station_ids or [])
    slots: list[BandSlot] = []
    for link in scene.get("visibility", []):
        if link["satellite_id"] != task.satellite_id:
            continue
        if allowed_stations and link["station_id"] not in allowed_stations:
            continue
        for antenna_detail in link.get("antennas", []):
            antenna = antenna_map.get(antenna_detail["antenna_id"])
            if antenna is None or not antenna.enabled:
                continue
            station = station_map.get(link["station_id"])
            outage_blocks = _relative_outages(
                station.outage_intervals if station else [],
                horizon_start,
                horizon_seconds,
            ) + _relative_outages(
                antenna.unavailable_intervals,
                horizon_start,
                horizon_seconds,
            )
            for band_detail in antenna_detail.get("bands", []):
                intervals = [
                    (
                        int(interval["start_index"]) * step,
                        int(interval["end_index"]) * step,
                    )
                    for interval in band_detail.get("intervals", [])
                ]
                intervals = [(start, end) for start, end in intervals if end > start]
                intervals = _subtract_intervals(intervals, outage_blocks)
                if not intervals:
                    continue
                slots.append(
                    BandSlot(
                        antenna_id=antenna.id,
                        station_id=antenna.station_id,
                        band=band_detail["band"],
                        rate_mbps=_rate_mbps(antenna, band_detail["band"]),
                        intervals=intervals,
                    )
                )
    return slots


def _candidate_assignments(
    selected_slots: tuple[BandSlot, ...],
    antenna_map: dict[str, Any],
) -> list[dict[str, Any]]:
    bands_by_antenna: dict[str, set[str]] = defaultdict(set)
    for slot in selected_slots:
        bands_by_antenna[slot.antenna_id].add(slot.band)
    assignments = []
    for antenna_id in sorted(bands_by_antenna):
        antenna = antenna_map[antenna_id]
        assignments.append(
            {
                "antenna_id": antenna.id,
                "antenna_code": antenna.code,
                "antenna_name": antenna.name,
                "station_id": antenna.station_id,
                "bands": sorted(bands_by_antenna[antenna_id]),
            }
        )
    return assignments


def _assignment_details(
    assignments: list[dict[str, Any]],
    antenna_map: dict[str, Any],
    station_by_id: dict[str, Any],
) -> list[dict[str, Any]]:
    details = []
    for assignment in assignments:
        antenna = antenna_map[assignment["antenna_id"]]
        station = station_by_id.get(antenna.station_id)
        details.append(
            {
                "antenna_id": antenna.id,
                "antenna_code": antenna.code,
                "antenna_name": antenna.name,
                "station_id": antenna.station_id,
                "station_code": station.code if station else antenna.station_id,
                "station_name": station.name if station else antenna.station_id,
                "bands": assignment["bands"],
            }
        )
    return details


def _task_overlap_reason(task: Any, horizon_start: datetime, horizon_end: datetime) -> str | None:
    task_start = _parse_utc(task.earliest_start_utc)
    task_end = _parse_utc(task.latest_end_utc)
    if task_end <= horizon_start or task_start >= horizon_end:
        return "任务时间窗不在本次调度区间内"
    return None


def _generate_candidates_for_task(
    task: Any,
    scene: dict[str, Any],
    satellite_map: dict[str, Any],
    antenna_map: dict[str, Any],
    station_map: dict[str, Any],
    horizon_start: datetime,
    horizon_end: datetime,
) -> CandidateGeneration:
    satellite = satellite_map.get(task.satellite_id)
    if satellite is None or not satellite.enabled:
        return CandidateGeneration(reason="目标卫星未启用或不存在")

    task_start = _parse_utc(task.earliest_start_utc)
    task_end = _parse_utc(task.latest_end_utc)
    if task_end <= task_start:
        return CandidateGeneration(reason="任务时间窗无效")

    overlap_reason = _task_overlap_reason(task, horizon_start, horizon_end)
    if overlap_reason:
        return CandidateGeneration(reason=overlap_reason)

    horizon_seconds = int((horizon_end - horizon_start).total_seconds())
    lower_s = max(0, int((task_start - horizon_start).total_seconds()))
    upper_s = min(horizon_seconds, int((task_end - horizon_start).total_seconds()))
    if upper_s <= lower_s:
        return CandidateGeneration(reason="任务时间窗不在本次调度区间内")

    slots = _band_slots(scene, task, antenna_map, station_map)
    if not slots:
        return CandidateGeneration(reason="可见窗口内没有可用天线")

    ka_slots = [slot for slot in slots if slot.band == "Ka"]
    s_slots = [slot for slot in slots if slot.band == "S"]
    required_ka = int(task.required_ka_count)
    required_s = int(task.required_s_count)
    if required_ka > len(ka_slots) or required_s > len(s_slots):
        return CandidateGeneration(reason="可用 Ka/S 天线数量不足")

    candidates: list[Candidate] = []
    saw_common_window = False
    saw_duration = False
    duration = int(task.min_service_duration_s)

    # itertools.combinations returns a one-shot iterator; each Ka combination
    # must be able to pair with every S combination.
    ka_combos = list(combinations(ka_slots, required_ka)) if required_ka else [()]
    s_combos = list(combinations(s_slots, required_s)) if required_s else [()]
    for ka_combo in ka_combos:
        for s_combo in s_combos:
            selected = tuple(ka_combo) + tuple(s_combo)
            if not selected:
                continue
            common = _intersect_intervals(
                [slot.intervals for slot in selected],
                lower_s,
                upper_s,
            )
            if not common:
                continue
            saw_common_window = True
            rate = sum(slot.rate_mbps for slot in selected)
            data_gb = min(
                float(task.data_volume_gb),
                rate * duration / 8000.0,
            ) if task.data_volume_gb > 0 else 0.0
            assignments = _candidate_assignments(selected, antenna_map)
            station_ids = sorted(
                {assignment["station_id"] for assignment in assignments}
            )
            for window_start, window_end in common:
                if window_end - window_start < duration:
                    continue
                saw_duration = True
                candidates.append(
                    Candidate(
                        task=task,
                        antenna_ids=[assignment["antenna_id"] for assignment in assignments],
                        station_ids=station_ids,
                        assignments=assignments,
                        rate_mbps=rate,
                        duration_s=duration,
                        data_gb=data_gb,
                        window_start_s=window_start,
                        window_end_s=window_end,
                    )
                )

    if not candidates:
        if not saw_common_window:
            return CandidateGeneration(reason="满足需求的天线组合没有共同可见窗口")
        if not saw_duration:
            return CandidateGeneration(reason="共同可见窗口短于最短服务时长")
        return CandidateGeneration(reason="未找到可行候选")
    return CandidateGeneration(candidates=candidates)


def _generate_switch_candidates_for_task(
    task: Any,
    scene: dict[str, Any],
    satellite_map: dict[str, Any],
    antenna_map: dict[str, Any],
    station_map: dict[str, Any],
    horizon_start: datetime,
    horizon_end: datetime,
) -> list[Candidate]:
    total_duration = int(task.min_service_duration_s)
    if total_duration < 240:
        return []
    min_segment = max(60, total_duration // 4)
    segment_task = task.model_copy(
        update={"min_service_duration_s": min_segment}
    )
    generation = _generate_candidates_for_task(
        segment_task,
        scene,
        satellite_map,
        antenna_map,
        station_map,
        horizon_start,
        horizon_end,
    )
    if not generation.candidates:
        return []
    min_stations = min(len(item.station_ids) for item in generation.candidates)
    segments = [
        item
        for item in generation.candidates
        if len(item.station_ids) == min_stations
    ]
    unique_segments: dict[tuple[Any, ...], Candidate] = {}
    for item in segments:
        signature = (
            tuple(
                (assignment["antenna_id"], tuple(assignment["bands"]))
                for assignment in item.assignments
            ),
            item.window_start_s,
            item.window_end_s,
        )
        unique_segments.setdefault(signature, item)
    segments = list(unique_segments.values())

    blocks: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for fraction in SWITCH_SPLITS:
        first_duration = int(round(total_duration * fraction))
        second_duration = total_duration - first_duration
        if first_duration < min_segment or second_duration < min_segment:
            continue
        for first in segments:
            if first.window_end_s - first.window_start_s < first_duration:
                continue
            for second in segments:
                if first.station_ids == second.station_ids:
                    continue
                if second.window_end_s - second.window_start_s < second_duration:
                    continue
                start_low = max(
                    first.window_start_s,
                    second.window_start_s - first_duration,
                )
                start_high = min(
                    first.window_end_s - first_duration,
                    second.window_end_s - total_duration,
                )
                if start_low > start_high:
                    continue
                signature = (
                    tuple(
                        (assignment["antenna_id"], tuple(assignment["bands"]))
                        for assignment in first.assignments
                    ),
                    tuple(
                        (assignment["antenna_id"], tuple(assignment["bands"]))
                        for assignment in second.assignments
                    ),
                    first_duration,
                    second_duration,
                    start_low,
                    start_high,
                )
                if signature in seen:
                    continue
                seen.add(signature)
                rate = (
                    first.rate_mbps * first_duration
                    + second.rate_mbps * second_duration
                ) / total_duration
                data_gb = (
                    min(
                        float(task.data_volume_gb),
                        (
                            first.rate_mbps * first_duration
                            + second.rate_mbps * second_duration
                        )
                        / 8000.0,
                    )
                    if task.data_volume_gb > 0
                    else 0.0
                )
                assignments: list[dict[str, Any]] = []
                seen_bands: set[tuple[str, tuple[str, ...]]] = set()
                for segment in (first, second):
                    for assignment in segment.assignments:
                        key = (
                            assignment["antenna_id"],
                            tuple(assignment["bands"]),
                        )
                        if key not in seen_bands:
                            seen_bands.add(key)
                            assignments.append(assignment)
                blocks.append(
                    {
                        "start_low": start_low,
                        "start_high": start_high,
                        "assignments": assignments,
                        "antenna_ids": sorted(
                            {
                                antenna_id
                                for segment in (first, second)
                                for antenna_id in segment.antenna_ids
                            }
                        ),
                        "station_ids": sorted(
                            set(first.station_ids) | set(second.station_ids)
                        ),
                        "rate": rate,
                        "data_gb": data_gb,
                        "segments": [
                            {
                                "duration_s": first_duration,
                                "rate_mbps": first.rate_mbps,
                                "assignments": first.assignments,
                                "antenna_ids": first.antenna_ids,
                                "station_ids": first.station_ids,
                            },
                            {
                                "duration_s": second_duration,
                                "rate_mbps": second.rate_mbps,
                                "assignments": second.assignments,
                                "antenna_ids": second.antenna_ids,
                                "station_ids": second.station_ids,
                            },
                        ],
                    }
                )

    blocks.sort(
        key=lambda item: (
            item["start_low"],
            len(item["assignments"]),
            -item["rate"],
        )
    )
    return [
        Candidate(
            task=task,
            antenna_ids=item["antenna_ids"],
            station_ids=item["station_ids"],
            assignments=item["assignments"],
            rate_mbps=item["rate"],
            duration_s=total_duration,
            data_gb=item["data_gb"],
            window_start_s=item["start_low"],
            window_end_s=item["start_high"] + total_duration,
            segments=item["segments"],
            switch_count=1,
        )
        for item in blocks[:160]
    ]


def _task_payload(task: Any, satellite_map: dict[str, Any]) -> dict[str, Any]:
    satellite = satellite_map.get(task.satellite_id)
    return {
        "task_id": task.id,
        "task_code": task.code,
        "task_name": task.name,
        "priority": task.priority,
        "satellite_id": task.satellite_id,
        "satellite_code": satellite.code if satellite else task.satellite_id,
        "window_start_utc": task.earliest_start_utc,
        "window_end_utc": task.latest_end_utc,
    }


def build_geometry_plan(
    scene: dict[str, Any],
    planning_state: Any,
    resource_state: Any,
    weather_enabled: bool = False,
    optimizer: str = "lexicographic",
    weights: dict[str, float] | None = None,
    epsilon: float = 0.0,
    weather_pool: dict[str, CandidateGeneration] | None = None,
    reference_plan: dict[str, Any] | None = None,
    fixed_assignments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if weather_enabled != (weather_pool is not None):
        raise RuntimeError("气象开关与候选路径不匹配")
    horizon_start = _parse_utc(scene["start_utc"])
    horizon_end = _parse_utc(scene["end_utc"])
    horizon_minutes = int(round((horizon_end - horizon_start).total_seconds() / 60.0))

    satellite_map = {satellite.id: satellite for satellite in planning_state.satellites}
    antenna_map = {antenna.id: antenna for antenna in resource_state.antennas}
    station_map = {station.id: station for station in resource_state.stations}
    enabled_tasks = [task for task in planning_state.tasks if task.enabled]
    reference_assigned = {
        item.get("task_id"): item
        for item in (reference_plan or {}).get("assigned") or []
        if item.get("task_id")
    }
    reference_start_s: dict[str, int] = {}
    reference_stations: dict[str, set[str]] = {}
    for task_id, item in reference_assigned.items():
        try:
            reference_start_s[task_id] = int(
                round(
                    (
                        _parse_utc(item["start_utc"]) - horizon_start
                    ).total_seconds()
                )
            )
            reference_stations[task_id] = set(item.get("station_ids") or [])
        except (KeyError, TypeError, ValueError):
            continue

    all_candidates: list[Candidate] = []
    pending_reasons: dict[str, str] = {}
    candidate_counts: dict[str, int] = {}
    for task in enabled_tasks:
        if weather_pool is not None:
            generation = weather_pool[task.id]
            candidates = generation.candidates
        else:
            args = (task, scene, satellite_map, antenna_map, station_map, horizon_start, horizon_end)
            generation = _generate_candidates_for_task(*args)
            candidates = list(generation.candidates) + _generate_switch_candidates_for_task(*args)
        candidate_counts[task.id] = len(candidates)
        for candidate in candidates:
            candidate.candidate_index = len(all_candidates)
            all_candidates.append(candidate)
        if not candidates:
            pending_reasons[task.id] = generation.reason or "未找到可行候选"

    assigned: list[dict[str, Any]] = []
    selected_task_ids: set[str] = set()
    solver_status = "NO_CANDIDATES"
    solve_time_s = 0.0
    optimization_weights: dict[str, float] | None = None

    if all_candidates:
        model = cp_model.CpModel()
        candidate_vars: list[tuple[Candidate, cp_model.IntVar, cp_model.IntVar, cp_model.IntVar]] = []
        changed_terms: list[Any] = []
        time_shift_terms: list[Any] = []
        station_change_terms: list[Any] = []
        by_task: dict[str, list[cp_model.IntVar]] = defaultdict(list)
        by_antenna: dict[str, list[Any]] = defaultdict(list)
        by_satellite: dict[str, list[Any]] = defaultdict(list)

        for index, item in enumerate(fixed_assignments or []):
            satellite_id = item.get("satellite_id")
            segments = item.get("segments") or [
                {
                    "start_utc": item.get("start_utc"),
                    "end_utc": item.get("end_utc"),
                    "duration_s": item.get("duration_s"),
                    "assignments": item.get("assignments") or [],
                }
            ]
            for segment_index, segment in enumerate(segments):
                try:
                    seg_start = _parse_utc(segment["start_utc"])
                    seg_end = _parse_utc(segment["end_utc"])
                except (KeyError, TypeError, ValueError):
                    continue
                if seg_end <= horizon_start or seg_start >= horizon_end:
                    continue
                start_s = max(0, int(round((seg_start - horizon_start).total_seconds())))
                end_s = min(
                    horizon_minutes * 60,
                    int(round((seg_end - horizon_start).total_seconds())),
                )
                size_s = max(1, end_s - start_s)
                for assignment in segment.get("assignments") or []:
                    antenna_id = assignment.get("antenna_id")
                    antenna = antenna_map.get(antenna_id)
                    if antenna is None:
                        continue
                    buffer_s = _ceil_seconds(
                        float(antenna.prep_time_s) + float(antenna.settle_time_s)
                    )
                    interval = model.NewFixedSizeIntervalVar(
                        start_s,
                        size_s + buffer_s,
                        f"fixed_antenna_{index}_{segment_index}_{antenna_id}",
                    )
                    by_antenna[antenna_id].append(interval)
                if satellite_id:
                    satellite_interval = model.NewFixedSizeIntervalVar(
                        start_s,
                        size_s,
                        f"fixed_satellite_{index}_{segment_index}_{satellite_id}",
                    )
                    by_satellite[satellite_id].append(satellite_interval)

        fixed = defaultdict(list)
        for candidate in all_candidates:
            count = candidate.candidate_index
            selected = model.NewBoolVar(f"selected_{count}")
            start = model.NewIntVar(
                candidate.window_start_s,
                candidate.window_end_s - candidate.duration_s,
                f"start_{count}",
            )
            end = model.NewIntVar(
                candidate.window_start_s + candidate.duration_s,
                candidate.window_end_s,
                f"end_{count}",
            )
            model.Add(end == start + candidate.duration_s)
            candidate_vars.append((candidate, selected, start, end))
            by_task[candidate.task.id].append(selected)

            if reference_plan is not None:
                reference = reference_assigned.get(candidate.task.id)
                if reference is None:
                    # Newly inserted tasks necessarily alter the plan.
                    changed_terms.append(selected)
                else:
                    reference_s = reference_start_s.get(candidate.task.id)
                    if reference_s is not None:
                        shift = model.NewIntVar(
                            0,
                            max(1, horizon_minutes * 60),
                            f"shift_{count}",
                        )
                        model.AddAbsEquality(shift, start - reference_s)
                        time_shift_terms.append(shift)
                    reference_station_set = reference_stations.get(candidate.task.id, set())
                    candidate_station_set = set(candidate.station_ids or [])
                    station_diff = len(reference_station_set ^ candidate_station_set)
                    if station_diff:
                        station_change_terms.append(station_diff * selected)
                    if not station_diff and reference_s is not None:
                        same_start = model.NewBoolVar(f"same_start_{count}")
                        model.Add(start == reference_s).OnlyEnforceIf(same_start)
                        model.Add(start != reference_s).OnlyEnforceIf(same_start.Not())
                        changed = model.NewBoolVar(f"changed_{count}")
                        model.Add(changed >= selected - same_start)
                        model.Add(changed <= selected)
                        model.Add(changed <= 1 - same_start)
                        changed_terms.append(changed)
                    else:
                        changed_terms.append(selected)

            if candidate.usage:
                for key, a, b in candidate.usage:
                    fixed["antenna", key].append((a, b, count))
                fixed["satellite", candidate.task.satellite_id].append(
                    (candidate.window_start_s, candidate.window_end_s, count))
                continue
            if candidate.segments:
                antenna_usage: dict[str, list[tuple[int, int]]] = defaultdict(list)
                offset = 0
                for segment in candidate.segments:
                    segment_duration = int(segment["duration_s"])
                    for segment_assignment in segment["assignments"]:
                        antenna_usage[segment_assignment["antenna_id"]].append(
                            (offset, segment_duration)
                        )
                    offset += segment_duration
                for antenna_id, slices in antenna_usage.items():
                    antenna = antenna_map[antenna_id]
                    buffer_s = _ceil_seconds(
                        float(antenna.prep_time_s) + float(antenna.settle_time_s)
                    )
                    if len(slices) == 1:
                        slice_offset, slice_duration = slices[0]
                        interval_start: Any = start + slice_offset
                        size = slice_duration + buffer_s
                        interval_end = interval_start + size
                    else:
                        # The same antenna is kept through the handover.
                        interval_start = start
                        size = candidate.duration_s + buffer_s
                        interval_end = start + size
                    interval = model.NewOptionalIntervalVar(
                        interval_start,
                        size,
                        interval_end,
                        selected,
                        f"antenna_{antenna_id}_{count}",
                    )
                    by_antenna[antenna_id].append(interval)
            else:
                for assignment in candidate.assignments:
                    antenna = antenna_map[assignment["antenna_id"]]
                    buffer_s = _ceil_seconds(
                        float(antenna.prep_time_s) + float(antenna.settle_time_s)
                    )
                    size = candidate.duration_s + buffer_s
                    end_with_buffer = model.NewIntVar(
                        candidate.window_start_s + size,
                        candidate.window_end_s + buffer_s,
                        f"end_buffer_{count}_{antenna.id}",
                    )
                    model.Add(end_with_buffer == start + size)
                    interval = model.NewOptionalIntervalVar(
                        start,
                        size,
                        end_with_buffer,
                        selected,
                        f"antenna_{antenna.id}_{count}",
                    )
                    by_antenna[antenna.id].append(interval)

            satellite_interval = model.NewOptionalIntervalVar(
                start,
                candidate.duration_s,
                end,
                selected,
                f"satellite_{candidate.task.satellite_id}_{count}",
            )
            by_satellite[candidate.task.satellite_id].append(satellite_interval)

        # Fixed reservations form interval graphs. At most one member of
        # each maximal overlap clique may run. Ends precede starts on ties.
        for periods in fixed.values():
            events = sorted((t, delta, i) for a, b, i in periods for t, delta in ((a, 1), (b, -1)))
            active = set()
            added = False
            for _, delta, i in events:
                if delta < 0:
                    if added and len(active) > 1:
                        model.AddAtMostOne(candidate_vars[j][1] for j in active)
                    active.remove(i)
                    added = False
                else:
                    active.add(i)
                    added = True

        for task_id, variables in by_task.items():
            if len(variables) > 1:
                model.Add(sum(variables) <= 1)

        for intervals in by_antenna.values():
            if len(intervals) > 1:
                model.AddNoOverlap(intervals)
        for intervals in by_satellite.values():
            if len(intervals) > 1:
                model.AddNoOverlap(intervals)

        p1_variables = [
            selected
            for candidate, selected, _, _ in candidate_vars
            if candidate.task.priority == "P1"
        ]
        all_variables = [selected for _, selected, _, _ in candidate_vars]
        data_variables = [
            (int(round(candidate.data_gb * 1000.0)), selected)
            for candidate, selected, _, _ in candidate_vars
        ]
        station_penalty_variables = [
            (max(0, len(candidate.station_ids) - 1), selected)
            for candidate, selected, _, _ in candidate_vars
            if len(candidate.station_ids) > 1
        ]
        switch_variables = [
            candidate.switch_count * selected
            for candidate, selected, _, _ in candidate_vars
            if candidate.switch_count
        ]
        data_expression = sum(
            units * selected for units, selected in data_variables
        )
        station_expression = sum(
            penalty * selected for penalty, selected in station_penalty_variables
        )

        def solve_phase(
            expression: Any,
            maximize: bool = True,
        ) -> tuple[cp_model.CpSolver, int, int]:
            if maximize:
                model.Maximize(expression)
            else:
                model.Minimize(expression)
            solver = cp_model.CpSolver()
            solver.parameters.max_time_in_seconds = 8.0
            solver.parameters.num_search_workers = 8
            status = solver.Solve(model)
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                raise RuntimeError(f"调度求解失败：{solver.StatusName(status)}")
            return solver, solver.Value(expression), status

        final_status: int | None = None
        if optimizer == "weighted_sum":
            effective_weights = dict(DEFAULT_WEIGHTS)
            if weights:
                effective_weights.update(
                    {key: float(value) for key, value in weights.items() if key in DEFAULT_WEIGHTS}
                )
            effective_weights = {
                key: max(0.0, value) for key, value in effective_weights.items()
            }
            weight_sum = sum(effective_weights.values())
            if weight_sum <= 0:
                raise RuntimeError("加权求和的权重之和必须大于 0")
            effective_weights = {
                key: value / weight_sum for key, value in effective_weights.items()
            }
            optimization_weights = effective_weights
            max_p1 = len([task for task in enabled_tasks if task.priority == "P1"])
            max_total = len(enabled_tasks)
            max_data_units = sum(
                int(round(task.data_volume_gb * 1000.0)) for task in enabled_tasks
            )
            max_station_penalty = 0
            max_switch_count = 0
            for task in enabled_tasks:
                task_candidates = [
                    candidate for candidate in all_candidates if candidate.task.id == task.id
                ]
                if task_candidates:
                    max_switch_count += max(c.switch_count for c in task_candidates)
                    max_station_penalty += max(
                        len(candidate.station_ids) - 1 for candidate in task_candidates
                    )
            # Large enough that normalized data-volume terms survive integer
            # rounding (data is stored in 0.001 GB units).
            objective_scale = 1_000_000_000
            objective_terms: list[Any] = []
            if max_p1 > 0:
                coefficient = int(
                    round(objective_scale * effective_weights["priority"] / max_p1)
                )
                if coefficient:
                    objective_terms.extend(
                        coefficient * selected
                        for selected in p1_variables
                    )
            if max_total > 0:
                coefficient = int(
                    round(objective_scale * effective_weights["completion"] / max_total)
                )
                if coefficient:
                    objective_terms.extend(
                        coefficient * selected for selected in all_variables
                    )
            if max_data_units > 0:
                coefficient = int(
                    round(objective_scale * effective_weights["data"] / max_data_units)
                )
                if coefficient:
                    objective_terms.extend(
                        coefficient * units * selected
                        for units, selected in data_variables
                    )
            if max_station_penalty > 0:
                coefficient = int(
                    round(
                        objective_scale
                        * effective_weights["station_penalty"]
                        / max_station_penalty
                    )
                )
                if coefficient:
                    objective_terms.extend(
                        -coefficient * penalty * selected
                        for penalty, selected in station_penalty_variables
                    )
            if max_switch_count > 0:
                coefficient = int(
                    round(
                        objective_scale
                        * effective_weights["switch_penalty"]
                        / max_switch_count
                    )
                )
                if coefficient:
                    objective_terms.extend(
                        -coefficient * selected for selected in switch_variables
                    )
            if objective_terms:
                solver, _, final_status = solve_phase(sum(objective_terms))
            else:
                # The selected weights only refer to objectives that have no
                # variable in this instance; any feasible schedule is optimal.
                solver, _, final_status = solve_phase(0)
            solve_time_s += solver.WallTime()
        elif optimizer == "replan_stable":
            if p1_variables:
                solver, p1_value, final_status = solve_phase(sum(p1_variables))
                model.Add(sum(p1_variables) == p1_value)
                solve_time_s += solver.WallTime()
            if all_variables:
                solver, total_value, final_status = solve_phase(sum(all_variables))
                model.Add(sum(all_variables) == total_value)
                solve_time_s += solver.WallTime()
            if data_variables:
                solver, data_value, final_status = solve_phase(data_expression)
                solve_time_s += solver.WallTime()
                if epsilon > 0:
                    model.Add(data_expression >= math.ceil(data_value * (1 - epsilon) - 1e-8))
                else:
                    model.Add(data_expression == data_value)
            if changed_terms:
                changed_expression = sum(changed_terms)
                solver, changed_value, final_status = solve_phase(
                    changed_expression,
                    maximize=False,
                )
                model.Add(changed_expression == changed_value)
                solve_time_s += solver.WallTime()
            if time_shift_terms:
                shift_expression = sum(time_shift_terms)
                solver, shift_value, final_status = solve_phase(
                    shift_expression,
                    maximize=False,
                )
                model.Add(shift_expression == shift_value)
                solve_time_s += solver.WallTime()
            if switch_variables:
                switch_expression = sum(switch_variables)
                solver, switch_value, final_status = solve_phase(
                    switch_expression,
                    maximize=False,
                )
                model.Add(switch_expression == switch_value)
                solve_time_s += solver.WallTime()
            if station_change_terms:
                station_change_expression = sum(station_change_terms)
                solver, station_change_value, final_status = solve_phase(
                    station_change_expression,
                    maximize=False,
                )
                model.Add(station_change_expression == station_change_value)
                solve_time_s += solver.WallTime()
            if station_penalty_variables:
                solver, station_value, final_status = solve_phase(
                    station_expression,
                    maximize=False,
                )
                solve_time_s += solver.WallTime()
        else:
            if p1_variables:
                solver, p1_value, final_status = solve_phase(sum(p1_variables))
                model.Add(sum(p1_variables) == p1_value)
                solve_time_s += solver.WallTime()

            if all_variables:
                solver, total_value, final_status = solve_phase(sum(all_variables))
                model.Add(sum(all_variables) == total_value)
                solve_time_s += solver.WallTime()
            if switch_variables and not weather_enabled:
                # 换站是高代价的兜底手段：只有在不影响 P1/总任务时才使用。
                solver, switch_value, final_status = solve_phase(
                    sum(switch_variables),
                    maximize=False,
                )
                model.Add(sum(switch_variables) == switch_value)
                solve_time_s += solver.WallTime()
            if data_variables:
                solver, data_value, final_status = solve_phase(data_expression)
                solve_time_s += solver.WallTime()
                if weather_enabled and epsilon > 0:
                    model.Add(data_expression >= math.ceil(data_value * (1 - epsilon) - 1e-8))
                elif optimizer == "epsilon" and epsilon > 0:
                    allowed_floor = int(math.floor(data_value * (1.0 - epsilon)))
                    model.Add(data_expression >= allowed_floor)
                else:
                    model.Add(data_expression == data_value)
            if weather_enabled and switch_variables:
                solver, switch_value, final_status = solve_phase(sum(switch_variables), maximize=False)
                model.Add(sum(switch_variables) == switch_value)
                solve_time_s += solver.WallTime()
            if station_penalty_variables:
                solver, station_value, final_status = solve_phase(
                    station_expression,
                    maximize=False,
                )
                solve_time_s += solver.WallTime()
                if weather_enabled:
                    model.Add(station_expression == station_value)
            if weather_enabled and epsilon > 0 and (switch_variables or station_penalty_variables):
                solver, _, final_status = solve_phase(data_expression)
                solve_time_s += solver.WallTime()
        solver_status = solver.StatusName(final_status)
        selected_values = {
            candidate.candidate_index: (
                solver.Value(selected),
                solver.Value(start),
            )
            for candidate, selected, start, _ in candidate_vars
        }
        station_by_id = {station.id: station for station in resource_state.stations}
        for candidate in all_candidates:
            is_selected, start_s = selected_values.get(candidate.candidate_index, (0, 0))
            if not is_selected:
                continue
            selected_task_ids.add(candidate.task.id)
            start_dt = horizon_start + timedelta(seconds=start_s)
            end_dt = start_dt + timedelta(seconds=candidate.duration_s)
            satellite = satellite_map.get(candidate.task.satellite_id)
            assignments = _assignment_details(
                candidate.assignments,
                antenna_map,
                station_by_id,
            )
            segment_payloads = []
            total_raw_data = sum(
                segment["rate_mbps"] * segment["duration_s"] / 8000.0
                for segment in candidate.segments
            ) if candidate.segments else 0.0
            data_scale = (
                candidate.data_gb / total_raw_data
                if total_raw_data > 0
                else 0.0
            )
            if candidate.segments:
                offset_s = 0
                for segment in candidate.segments:
                    segment_start = start_dt + timedelta(seconds=offset_s)
                    segment_end = segment_start + timedelta(
                        seconds=int(segment["duration_s"])
                    )
                    segment_assignments = _assignment_details(
                        segment["assignments"],
                        antenna_map,
                        station_by_id,
                    )
                    segment_payloads.append(
                        {
                            "start_utc": _iso(segment_start),
                            "end_utc": _iso(segment_end),
                            "duration_s": int(segment["duration_s"]),
                            "data_gb": round(
                                segment["rate_mbps"]
                                * int(segment["duration_s"])
                                / 8000.0
                                * data_scale,
                                4,
                            ),
                            "rate_mbps": round(segment["rate_mbps"], 4),
                            "station_ids": sorted(
                                {
                                    item["station_id"]
                                    for item in segment_assignments
                                }
                            ),
                            "station_names": sorted(
                                {
                                    item["station_name"]
                                    for item in segment_assignments
                                }
                            ),
                            "assignments": segment_assignments,
                        }
                    )
                    offset_s += int(segment["duration_s"])
            assigned.append(
                {
                    "task_id": candidate.task.id,
                    "task_code": candidate.task.code,
                    "task_name": candidate.task.name,
                    "priority": candidate.task.priority,
                    "satellite_id": candidate.task.satellite_id,
                    "satellite_code": satellite.code if satellite else candidate.task.satellite_id,
                    "start_utc": _iso(start_dt),
                    "end_utc": _iso(end_dt),
                    "duration_s": candidate.duration_s,
                    "data_gb": round(candidate.data_gb, 4),
                    "requested_data_gb": candidate.task.data_volume_gb,
                    "resume_mode": candidate.task.resume_mode,
                    "rate_mbps": round(candidate.rate_mbps, 4),
                    "station_ids": sorted({item["station_id"] for item in assignments}),
                    "station_names": sorted({item["station_name"] for item in assignments}),
                    "station_count": len(candidate.station_ids),
                    "assignments": assignments,
                    "switched": bool(candidate.switch_count),
                    "switch_count": int(candidate.switch_count),
                    "segments": segment_payloads,
                }
            )

    assigned.sort(key=lambda item: (item["start_utc"], item["task_code"]))
    pending = []
    errors = []
    for task in enabled_tasks:
        if task.id in selected_task_ids:
            continue
        candidate_count = candidate_counts.get(task.id, 0)
        if candidate_count == 0:
            error_entry = _task_payload(task, satellite_map)
            error_entry["reason"] = pending_reasons.get(
                task.id
            ) or "任务时间窗内没有满足最短时长的连续可用窗口"
            error_entry["candidate_count"] = 0
            errors.append(error_entry)
            continue
        reason = pending_reasons.get(task.id)
        if reason is None:
            reason = "已生成候选，但未被求解器选中（资源冲突或优先级取舍）"
        pending_entry = _task_payload(task, satellite_map)
        pending_entry["reason"] = reason
        pending_entry["candidate_count"] = candidate_count
        pending.append(pending_entry)

    p1_tasks = [task for task in enabled_tasks if task.priority == "P1"]
    return {
        "mode": "weather" if weather_enabled else "geometry",
        "generated_at_utc": _iso(datetime.now(UTC)),
        "start_utc": scene["start_utc"],
        "end_utc": scene["end_utc"],
        "hours": horizon_minutes / 60.0,
        "step_s": int(scene["step_s"]),
        "solver_status": solver_status,
        "solve_time_s": round(solve_time_s, 3),
        "optimization_method": optimizer,
        "optimization_weights": optimization_weights,
        "epsilon": float(epsilon) if optimizer in {"epsilon", "replan_stable"} else 0.0,
        "weather_requested": bool(weather_enabled),
        "weather_applied": weather_enabled,
        "weather_note": "已应用气象约束。" if weather_enabled else "当前未启用气象约束。",
        "assumptions": {
            "completion": "满足最短服务时长即计为已排",
            "ka_data_mode": "parallel",
            "cross_station": "allowed_within_allowed_station_ids",
            "station_switch_penalty": "soft: minimize extra station count after P1/P2/data",
            "mid_task_switch": "soft high penalty: at most one switch at 25/50/75%",
            "outages": "station outage_intervals and antenna unavailable_intervals are applied",
            "unavailable_tasks": "tasks without a continuous feasible window are reported as errors and excluded from scheduling",
            "data_volume": "objective_cap_not_hard_constraint",
            "weather": "applied" if weather_enabled else "disabled",
        },
        "metrics": {
            "total_enabled_tasks": len(enabled_tasks),
            "valid_tasks": len(enabled_tasks) - len(errors),
            "error_tasks": len(errors),
            "scheduled_tasks": len(assigned),
            "p1_total": len(p1_tasks),
            "p1_scheduled": sum(1 for item in assigned if item["priority"] == "P1"),
            "total_data_gb": round(sum(item["data_gb"] for item in assigned), 4),
            "candidate_count": len(all_candidates),
            "multi_station_tasks": sum(1 for item in assigned if item["station_count"] > 1),
            "extra_station_uses": sum(
                max(0, item["station_count"] - 1) for item in assigned
            ),
            "switched_tasks": sum(1 for item in assigned if item["switched"]),
            "switch_count": sum(item["switch_count"] for item in assigned),
        },
        "assigned": assigned,
        "pending": pending,
        "errors": errors,
        "conflicts": [],
        "input_updated_at": {
            "resources": resource_state.updated_at,
            "planning": planning_state.updated_at,
        },
        "input_fingerprint": state_fingerprint(resource_state, planning_state),
    }
