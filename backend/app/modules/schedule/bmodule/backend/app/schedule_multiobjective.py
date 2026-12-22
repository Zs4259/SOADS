from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .schedule_engine import (
    Candidate,
    _assignment_details,
    _generate_candidates_for_task,
    _generate_switch_candidates_for_task,
    _iso,
    _parse_utc,
    _task_payload,
    build_geometry_plan,
    state_fingerprint,
)

# A finite CP-SAT weighted-sum scan. Each subproblem is exact; the outer scan
# samples the objective simplex so it remains quick enough for the web UI.
PARETO_WEIGHT_VECTORS: list[dict[str, float]] = [
    {"priority": 100, "completion": 0, "data": 0, "station_penalty": 0},
    {"priority": 0, "completion": 100, "data": 0, "station_penalty": 0},
    {"priority": 0, "completion": 0, "data": 100, "station_penalty": 0},
    {"priority": 0, "completion": 0, "data": 0, "station_penalty": 100},
    {"priority": 35, "completion": 25, "data": 20, "station_penalty": 20},
    {"priority": 45, "completion": 35, "data": 20, "station_penalty": 0},
    {"priority": 20, "completion": 20, "data": 40, "station_penalty": 20},
]

TAIL_BUFFER_S = 0


@dataclass
class CandidatePool:
    enabled_tasks: list[Any]
    decoder_tasks: list[Any]
    satellite_map: dict[str, Any]
    antenna_map: dict[str, Any]
    station_map: dict[str, Any]
    horizon_start: datetime
    horizon_end: datetime
    candidates_by_task: dict[str, list[Candidate]]
    candidate_counts: dict[str, int]
    pending_reasons: dict[str, str]
    all_candidates: list[Candidate]
    buffer_by_antenna: dict[str, int]


def _build_pool(
    scene: dict[str, Any],
    planning_state: Any,
    resource_state: Any,
    weather_pool=None,
) -> CandidatePool:
    horizon_start = _parse_utc(scene["start_utc"])
    horizon_end = _parse_utc(scene["end_utc"])
    satellite_map = {item.id: item for item in planning_state.satellites}
    antenna_map = {item.id: item for item in resource_state.antennas}
    station_map = {item.id: item for item in resource_state.stations}
    enabled_tasks = [task for task in planning_state.tasks if task.enabled]
    by_task: dict[str, list[Candidate]] = {}
    candidate_counts: dict[str, int] = {}
    pending_reasons: dict[str, str] = {}
    all_candidates: list[Candidate] = []
    for task in enabled_tasks:
        if weather_pool is not None:
            generation = weather_pool[task.id]
            candidates = generation.candidates
        else:
            args = (task, scene, satellite_map, antenna_map, station_map, horizon_start, horizon_end)
            generation = _generate_candidates_for_task(*args)
            candidates = list(generation.candidates) + _generate_switch_candidates_for_task(*args)
        candidate_counts[task.id] = len(candidates)
        by_task[task.id] = candidates
        if candidates:
            for candidate in candidates:
                candidate.candidate_index = len(all_candidates)
                all_candidates.append(candidate)
        else:
            pending_reasons[task.id] = generation.reason or "未找到可行候选"
    decoder_tasks = sorted(
        enabled_tasks,
        key=lambda task: (
            {"P1": 0, "P2": 1, "P3": 2}.get(task.priority, 3),
            task.code,
        ),
    )
    buffers = {
        antenna.id: int(
            math.ceil(float(antenna.prep_time_s) + float(antenna.settle_time_s))
        )
        for antenna in resource_state.antennas
    }
    return CandidatePool(
        enabled_tasks=enabled_tasks,
        decoder_tasks=decoder_tasks,
        satellite_map=satellite_map,
        antenna_map=antenna_map,
        station_map=station_map,
        horizon_start=horizon_start,
        horizon_end=horizon_end,
        candidates_by_task=by_task,
        candidate_counts=candidate_counts,
        pending_reasons=pending_reasons,
        all_candidates=all_candidates,
        buffer_by_antenna=buffers,
    )


def _find_start(
    candidate: Candidate,
    occupied_antennas: dict[str, list[tuple[int, int]]],
    occupied_satellites: dict[str, list[tuple[int, int]]],
    buffers: dict[str, int],
    step_s: int = 5,
) -> int | None:
    duration = candidate.duration_s
    for start_s in range(
        candidate.window_start_s,
        candidate.window_end_s - duration + 1,
        step_s,
    ):
        antenna_intervals, satellite_interval = _occupancy_intervals(
            candidate,
            start_s,
            buffers,
        )
        feasible = True
        for antenna_id, interval_start, interval_end in antenna_intervals:
            for other_start, other_end in occupied_antennas.get(antenna_id, []):
                if other_start < interval_end and interval_start < other_end:
                    feasible = False
                    break
            if not feasible:
                break
        if not feasible:
            continue
        sat_start, sat_end = satellite_interval
        for other_start, other_end in occupied_satellites.get(
            candidate.task.satellite_id, []
        ):
            if other_start < sat_end and sat_start < other_end:
                feasible = False
                break
        if feasible:
            return start_s
    return None


def _occupancy_intervals(
    candidate: Candidate,
    start_s: int,
    buffers: dict[str, int],
) -> tuple[list[tuple[str, int, int]], tuple[int, int]]:
    if candidate.usage:
        return candidate.usage, (start_s, start_s + candidate.duration_s)
    if not candidate.segments:
        return (
            [
                (
                    antenna_id,
                    start_s,
                    start_s + candidate.duration_s + buffers.get(antenna_id, 0),
                )
                for antenna_id in candidate.antenna_ids
            ],
            (start_s, start_s + candidate.duration_s),
        )
    antenna_usage: dict[str, list[tuple[int, int]]] = {}
    offset = 0
    for segment in candidate.segments:
        segment_duration = int(segment["duration_s"])
        for assignment in segment["assignments"]:
            antenna_usage.setdefault(assignment["antenna_id"], []).append(
                (offset, segment_duration)
            )
        offset += segment_duration
    intervals = []
    for antenna_id, slices in antenna_usage.items():
        buffer_s = buffers.get(antenna_id, 0)
        if len(slices) == 1:
            slice_offset, slice_duration = slices[0]
            intervals.append(
                (
                    antenna_id,
                    start_s + slice_offset,
                    start_s + slice_offset + slice_duration + buffer_s,
                )
            )
        else:
            intervals.append(
                (
                    antenna_id,
                    start_s,
                    start_s + candidate.duration_s + buffer_s,
                )
            )
    return intervals, (start_s, start_s + candidate.duration_s)


def _decode(
    genes: list[float] | Any,
    pool: CandidatePool,
) -> tuple[list[tuple[Any, Candidate, int]], list[Any]]:
    occupied_antennas: dict[str, list[tuple[int, int]]] = {}
    occupied_satellites: dict[str, list[tuple[int, int]]] = {}
    selected: list[tuple[Any, Candidate, int]] = []
    for index, task in enumerate(pool.decoder_tasks):
        candidates = pool.candidates_by_task.get(task.id, [])
        if not candidates:
            continue
        gene = max(0.0, min(float(genes[index]), 1.0))
        candidate = candidates[min(len(candidates) - 1, int(gene * len(candidates)))]
        start_s = _find_start(
            candidate,
            occupied_antennas,
            occupied_satellites,
            pool.buffer_by_antenna,
        )
        if start_s is None:
            continue
        antenna_intervals, satellite_interval = _occupancy_intervals(
            candidate,
            start_s,
            pool.buffer_by_antenna,
        )
        for antenna_id, interval_start, interval_end in antenna_intervals:
            occupied_antennas.setdefault(antenna_id, []).append(
                (interval_start, interval_end)
            )
        occupied_satellites.setdefault(task.satellite_id, []).append(
            satellite_interval
        )
        selected.append((task, candidate, start_s))
    return selected, []


def _objective_vector(selected: list[tuple[Any, Candidate, int]]) -> tuple[float, ...]:
    p1 = sum(1 for task, _, _ in selected if task.priority == "P1")
    total = len(selected)
    data = sum(candidate.data_gb for _, candidate, _ in selected)
    extra = sum(
        max(0, len(candidate.station_ids) - 1) for _, candidate, _ in selected
    )
    switches = sum(candidate.switch_count for _, candidate, _ in selected)
    return (float(p1), float(total), float(data), float(extra), float(switches))


def _nsga_front(
    pool: CandidatePool,
    method: str,
) -> list[tuple[list[tuple[Any, Candidate, int]], tuple[float, ...]]]:
    import numpy as np
    from pymoo.algorithms.moo.nsga2 import NSGA2
    from pymoo.algorithms.moo.nsga3 import NSGA3
    from pymoo.core.problem import Problem
    from pymoo.optimize import minimize
    from pymoo.util.ref_dirs import get_reference_directions

    class ScheduleProblem(Problem):
        def __init__(self) -> None:
            super().__init__(
                n_var=len(pool.decoder_tasks),
                n_obj=5,
                xl=np.zeros(len(pool.decoder_tasks)),
                xu=np.ones(len(pool.decoder_tasks)),
            )

        def _evaluate(self, X, out, *args, **kwargs):
            objectives = np.empty((len(X), 5))
            for index, genes in enumerate(X):
                selected, _ = _decode(genes, pool)
                p1, total, data, extra, switches = _objective_vector(selected)
                objectives[index] = [-p1, -total, -data, extra, switches]
            out["F"] = objectives

    problem = ScheduleProblem()
    if method == "nsga2":
        algorithm = NSGA2(pop_size=40, eliminate_duplicates=True)
    else:
        reference_directions = get_reference_directions(
            "das-dennis",
            5,
            n_partitions=3,
        )
        algorithm = NSGA3(pop_size=40, ref_dirs=reference_directions)
    result = minimize(
        problem,
        algorithm,
        ("n_gen", 20),
        seed=1,
        verbose=False,
    )
    seen: set[tuple[float, ...]] = set()
    front: list[tuple[list[tuple[Any, Candidate, int]], tuple[float, ...]]] = []
    for genes, values in zip(result.X, result.F):
        objective = tuple(round(float(value), 6) for value in values)
        if objective in seen:
            continue
        seen.add(objective)
        selected, _ = _decode(genes, pool)
        front.append((selected, objective))
    return front


def _assemble_plan(
    pool: CandidatePool,
    scene: dict[str, Any],
    planning_state: Any,
    resource_state: Any,
    selected: list[tuple[Any, Candidate, int]],
    method: str,
    solver_status: str,
    solve_time_s: float,
    weather_enabled: bool,
) -> dict[str, Any]:
    assigned: list[dict[str, Any]] = []
    selected_task_ids: set[str] = set()
    for task, candidate, start_s in selected:
        selected_task_ids.add(task.id)
        start_dt = pool.horizon_start + timedelta(seconds=start_s)
        end_dt = start_dt + timedelta(seconds=candidate.duration_s)
        satellite = pool.satellite_map.get(task.satellite_id)
        assignments = _assignment_details(
            candidate.assignments,
            pool.antenna_map,
            pool.station_map,
        )
        segment_payloads = []
        if candidate.segments:
            total_raw_data = sum(
                segment["rate_mbps"] * segment["duration_s"] / 8000.0
                for segment in candidate.segments
            )
            data_scale = (
                candidate.data_gb / total_raw_data if total_raw_data > 0 else 0.0
            )
            offset_s = 0
            for segment in candidate.segments:
                segment_start = start_dt + timedelta(seconds=offset_s)
                segment_end = segment_start + timedelta(
                    seconds=int(segment["duration_s"])
                )
                segment_assignments = _assignment_details(
                    segment["assignments"],
                    pool.antenna_map,
                    pool.station_map,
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
                            {item["station_id"] for item in segment_assignments}
                        ),
                        "station_names": sorted(
                            {item["station_name"] for item in segment_assignments}
                        ),
                        "assignments": segment_assignments,
                    }
                )
                offset_s += int(segment["duration_s"])
        assigned.append(
            {
                "task_id": task.id,
                "task_code": task.code,
                "task_name": task.name,
                "priority": task.priority,
                "satellite_id": task.satellite_id,
                "satellite_code": satellite.code if satellite else task.satellite_id,
                "start_utc": _iso(start_dt),
                "end_utc": _iso(end_dt),
                "duration_s": candidate.duration_s,
                "data_gb": round(candidate.data_gb, 4),
                "requested_data_gb": task.data_volume_gb,
                "resume_mode": task.resume_mode,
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
    for task in pool.enabled_tasks:
        if task.id in selected_task_ids:
            continue
        candidate_count = pool.candidate_counts.get(task.id, 0)
        if candidate_count == 0:
            entry = _task_payload(task, pool.satellite_map)
            entry["reason"] = pool.pending_reasons.get(
                task.id
            ) or "任务时间窗内没有满足最短时长的连续可用窗口"
            entry["candidate_count"] = 0
            errors.append(entry)
            continue
        reason = pool.pending_reasons.get(task.id)
        if reason is None:
            reason = "已生成候选，但未被多目标求解器选中（资源冲突或优先级取舍）"
        entry = _task_payload(task, pool.satellite_map)
        entry["reason"] = reason
        entry["candidate_count"] = candidate_count
        pending.append(entry)
    horizon_minutes = (pool.horizon_end - pool.horizon_start).total_seconds() / 60.0
    p1_tasks = [task for task in pool.enabled_tasks if task.priority == "P1"]
    return {
        "mode": "weather" if weather_enabled else "geometry",
        "generated_at_utc": _iso(datetime.now(UTC)),
        "start_utc": scene["start_utc"],
        "end_utc": scene["end_utc"],
        "hours": horizon_minutes / 60.0,
        "step_s": int(scene["step_s"]),
        "solver_status": solver_status,
        "solve_time_s": round(solve_time_s, 3),
        "optimization_method": method,
        "optimization_weights": None,
        "epsilon": 0.0,
        "weather_requested": bool(weather_enabled),
        "weather_applied": weather_enabled,
        "weather_note": "已应用气象约束。" if weather_enabled else "当前未启用气象约束。",
        "assumptions": {
            "completion": "满足最短服务时长即计为已排",
            "ka_data_mode": "parallel",
            "cross_station": "allowed_within_allowed_station_ids",
            "station_switch_penalty": "soft: NSGA objective / Pareto scan axis",
            "mid_task_switch": "soft high penalty: at most one switch at 25/50/75%",
            "outages": "station outage_intervals and antenna unavailable_intervals are applied",
            "unavailable_tasks": "tasks without a continuous feasible window are reported as errors and excluded from scheduling",
            "data_volume": "objective_cap_not_hard_constraint",
            "weather": "applied" if weather_enabled else "disabled",
            "multiobjective": method,
        },
        "metrics": {
            "total_enabled_tasks": len(pool.enabled_tasks),
            "valid_tasks": len(pool.enabled_tasks) - len(errors),
            "error_tasks": len(errors),
            "scheduled_tasks": len(assigned),
            "p1_total": len(p1_tasks),
            "p1_scheduled": sum(1 for item in assigned if item["priority"] == "P1"),
            "total_data_gb": round(sum(item["data_gb"] for item in assigned), 4),
            "candidate_count": len(pool.all_candidates),
            "multi_station_tasks": sum(
                1 for item in assigned if item["station_count"] > 1
            ),
            "extra_station_uses": sum(
                max(0, item["station_count"] - 1) for item in assigned
            ),
            "switched_tasks": sum(1 for item in assigned if item["switched"]),
            "switch_count": sum(item["switch_count"] for item in assigned),
        },
        "input_updated_at": {
            "resources": resource_state.updated_at,
            "planning": planning_state.updated_at,
        },
        "input_fingerprint": state_fingerprint(resource_state, planning_state),
        "assigned": assigned,
        "pending": pending,
        "errors": errors,
    }


def _dominates(left: dict[str, Any], right: dict[str, Any]) -> bool:
    l_metrics = left["metrics"]
    r_metrics = right["metrics"]
    left_values = (
        l_metrics["p1_scheduled"],
        l_metrics["scheduled_tasks"],
        l_metrics["total_data_gb"],
        -l_metrics["extra_station_uses"],
        -l_metrics["switch_count"],
    )
    right_values = (
        r_metrics["p1_scheduled"],
        r_metrics["scheduled_tasks"],
        r_metrics["total_data_gb"],
        -r_metrics["extra_station_uses"],
        -r_metrics["switch_count"],
    )
    return all(a >= b for a, b in zip(left_values, right_values)) and any(
        a > b for a, b in zip(left_values, right_values)
    )


def _nondominated(plans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[float, ...], dict[str, Any]] = {}
    for plan in plans:
        metrics = plan["metrics"]
        key = (
            round(metrics["p1_scheduled"], 4),
            round(metrics["scheduled_tasks"], 4),
            round(metrics["total_data_gb"], 4),
            round(metrics["extra_station_uses"], 4),
            round(metrics["switch_count"], 4),
        )
        unique.setdefault(key, plan)
    candidates = list(unique.values())
    return [
        plan
        for plan in candidates
        if not any(_dominates(other, plan) for other in candidates if other is not plan)
    ]


def _sort_front(plans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(plan: dict[str, Any]) -> tuple[float, ...]:
        metrics = plan["metrics"]
        return (
            -metrics["p1_scheduled"],
            -metrics["scheduled_tasks"],
            -metrics["switch_count"],
            -metrics["total_data_gb"],
            metrics["extra_station_uses"],
        )

    return sorted(plans, key=key)


def _rank(plans, weather_enabled, epsilon):
    front = _nondominated(plans)
    if not weather_enabled or not front:
        return _sort_front(front)
    def service(p):
        return (p["metrics"]["p1_scheduled"], p["metrics"]["scheduled_tasks"])
    best = max(map(service, front))
    floor = (1-epsilon)*max(p["metrics"]["total_data_gb"] for p in front if service(p) == best)
    def order(p):
        m = p["metrics"]
        return (-m["p1_scheduled"], -m["scheduled_tasks"], m["total_data_gb"] < floor,
                m["switch_count"], m["extra_station_uses"], -m["total_data_gb"])
    return sorted(front, key=order)


def solve_multiobjective(
    scene: dict[str, Any],
    planning_state: Any,
    resource_state: Any,
    method: str,
    weather_enabled: bool = False,
    weather_pool=None,
    epsilon: float = 0.0,
) -> dict[str, Any]:
    if weather_enabled != (weather_pool is not None):
        raise RuntimeError("气象开关与候选路径不匹配")
    started = time.perf_counter()
    if method not in {"pareto_scan", "nsga2", "nsga3"}:
        raise ValueError(f"未知多目标优化方法：{method}")
    if method == "pareto_scan":
        plans = []
        for weights in PARETO_WEIGHT_VECTORS:
            plan = build_geometry_plan(
                scene,
                planning_state,
                resource_state,
                weather_enabled=weather_enabled,
                weather_pool=weather_pool,
                optimizer="weighted_sum",
                weights=weights,
            )
            plan["optimization_method"] = "pareto_scan"
            plans.append(plan)
        plans = _rank(plans, weather_enabled, epsilon)
        primary = plans[0]
        return {
            "plan": primary,
            "frontier": plans,
            "solve_time_s": round(time.perf_counter() - started, 3),
        }

    pool = _build_pool(scene, planning_state, resource_state, weather_pool)
    if not pool.all_candidates:
        plan = _assemble_plan(
            pool,
            scene,
            planning_state,
            resource_state,
            [],
            method,
            "NO_CANDIDATES",
            time.perf_counter() - started,
            weather_enabled,
        )
        return {
            "plan": plan,
            "frontier": [plan],
            "solve_time_s": round(time.perf_counter() - started, 3),
        }
    front_selected = _nsga_front(pool, method)
    plans = []
    for selected, _objective in front_selected:
        plan = _assemble_plan(
            pool,
            scene,
            planning_state,
            resource_state,
            selected,
            method,
            "NSGA-II" if method == "nsga2" else "NSGA-III",
            time.perf_counter() - started,
            weather_enabled,
        )
        plans.append(plan)
    plans = _rank(plans, weather_enabled, epsilon)
    if not plans:
        plan = _assemble_plan(
            pool,
            scene,
            planning_state,
            resource_state,
            [],
            method,
            "NO_FEASIBLE_SOLUTION",
            time.perf_counter() - started,
            weather_enabled,
        )
        plans = [plan]
    primary = plans[0]
    return {
        "plan": primary,
        "frontier": plans,
        "solve_time_s": round(time.perf_counter() - started, 3),
    }
