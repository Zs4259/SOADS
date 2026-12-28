from __future__ import annotations

import hashlib
import json
import math
import uuid
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .models import OutageInterval, StateResponse, normalize_utc
from .orbit_api import orbit_scene
from .planning_models import PlanningPersistedData, SatelliteOut, TaskOut
from .schedule_engine import _parse_utc, build_geometry_plan
from .schedule_multiobjective import solve_multiobjective
from .weather_schedule import WeatherPlanner
from .weather_sources import format_utc


class ReplanError(RuntimeError):
    pass


EVENT_LABELS = {
    "rain": "强降雨",
    "gust": "强阵风",
    "antenna": "天线故障",
    "station": "站点停用",
    "task": "临时任务",
    "demand": "提高每日建链需求",
}


class ReplanEvent(BaseModel):
    kind: Literal["rain", "gust", "antenna", "station", "task", "demand"]
    station_id: str | None = None
    antenna_id: str | None = None
    satellite_id: str | None = None
    parameter: float | None = Field(default=None, ge=0)
    start_utc: str
    end_utc: str
    note: str = Field(default="", max_length=500)
    task_name: str = Field(default="", max_length=120)
    priority: Literal["P1", "P2", "P3"] = "P1"
    min_service_duration_s: int | None = Field(default=None, ge=1, le=86400)
    required_ka_count: int = Field(default=2, ge=0, le=8)
    required_s_count: int = Field(default=1, ge=0, le=8)
    data_volume_gb: float = Field(default=0, ge=0)

    @field_validator("start_utc", "end_utc")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return normalize_utc(value)

    @model_validator(mode="after")
    def validate_event(self) -> "ReplanEvent":
        if _parse_utc(self.end_utc) <= _parse_utc(self.start_utc):
            raise ValueError("事件结束时间必须晚于开始时间")
        if self.kind in {"rain", "gust", "station", "antenna"} and not self.station_id:
            raise ValueError("该事件必须指定影响站点")
        if self.kind == "antenna" and not self.antenna_id:
            raise ValueError("天线故障必须指定天线")
        if self.kind == "task" and not self.satellite_id:
            raise ValueError("临时任务必须指定目标卫星")
        if self.kind == "demand" and not self.satellite_id:
            raise ValueError("每日需求变化必须指定目标卫星")
        if self.kind == "demand" and not self.min_service_duration_s:
            raise ValueError("每日需求变化必须填写新的每日最低建链时长")
        if self.kind in {"rain", "gust"} and self.parameter is None:
            raise ValueError("降雨/阵风事件必须填写强度")
        if self.required_ka_count + self.required_s_count <= 0 and self.kind == "task":
            raise ValueError("临时任务的 Ka/S 需求不能同时为 0")
        return self


class SnapshotStore:
    def __init__(self, state):
        self._state = state

    def state(self):
        return self._state


def _now_utc() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _event_label(event: ReplanEvent) -> str:
    return (event.note or "").strip() or EVENT_LABELS.get(event.kind, event.kind)


def _load_record(record: dict[str, Any]) -> tuple[StateResponse, PlanningPersistedData, list[TaskOut], list[SatelliteOut]]:
    resources = StateResponse.model_validate(record.get("resource_snapshot") or {})
    tasks = [TaskOut.model_validate(item) for item in record.get("task_snapshot") or []]
    satellites = [
        SatelliteOut.model_validate(item) for item in record.get("tle_snapshot") or []
    ]
    updated_at = (
        (record.get("plan") or {}).get("input_updated_at", {}).get("planning")
        or _now_utc()
    )
    planning = PlanningPersistedData(
        satellites=satellites,
        tasks=tasks,
        updated_at=updated_at,
    )
    return resources, planning, tasks, satellites


def _resource_has_station(resources: StateResponse, station_id: str) -> bool:
    return any(station.id == station_id for station in resources.stations)


def _apply_event(
    event: ReplanEvent,
    resources: StateResponse,
    tasks: list[TaskOut],
    hours: dict[str, list[dict[str, Any]]] | None,
    satellites: list[SatelliteOut],
) -> tuple[StateResponse, list[TaskOut], dict[str, list[dict[str, Any]]] | None, dict[str, Any] | None]:
    """Return modified resources/tasks/weather and a small event description."""
    modified_resources = resources.model_copy(deep=True)
    modified_tasks = [task.model_copy(deep=True) for task in tasks]
    modified_hours = deepcopy(hours)
    interval_id = "evt-" + uuid.uuid4().hex[:10]
    reason = event.note.strip() or _event_label(event)
    if event.kind in {"rain", "gust"}:
        if modified_hours is None:
            raise ReplanError("原计划没有气象快照，无法对该原计划应用天气事件")
        if event.station_id not in modified_hours:
            raise ReplanError("气象快照中没有该站点")
        changed = 0
        revised = []
        event_start, event_end = _parse_utc(event.start_utc), _parse_utc(event.end_utc)
        for original in modified_hours.get(event.station_id, []):
            row_start = _parse_utc(original["start_utc"])
            row_end = _parse_utc(original["end_utc"])
            if row_end <= event_start or row_start >= event_end:
                revised.append(original)
                continue
            if row_start < event_start:
                revised.append({**original, "end_utc": format_utc(event_start)})
            row = deepcopy(original)
            row.update(start_utc=format_utc(max(row_start, event_start)),
                       end_utc=format_utc(min(row_end, event_end)))
            revised.append(row)
            if event_end < row_end:
                revised.append({**original, "start_utc": format_utc(event_end)})
            changed += 1
            row[event.kind] = float(event.parameter)
            row.setdefault("sources", {})[event.kind] = "replan-event"
            if event.kind == "rain":
                row["rain_period_h"] = 1
        if changed == 0:
            raise ReplanError("事件时间与气象快照没有重叠")
        modified_hours[event.station_id] = revised
    elif event.kind == "station":
        station = next(
            (item for item in modified_resources.stations if item.id == event.station_id),
            None,
        )
        if station is None:
            raise ReplanError("事件站点不存在")
        interval = OutageInterval(
            id=interval_id,
            kind="station_outage",
            start_utc=event.start_utc,
            end_utc=event.end_utc,
            reason=reason,
        )
        station.outage_intervals = [*station.outage_intervals, interval]
    elif event.kind == "antenna":
        antenna = next(
            (item for item in modified_resources.antennas if item.id == event.antenna_id),
            None,
        )
        if antenna is None:
            raise ReplanError("事件天线不存在")
        interval = OutageInterval(
            id=interval_id,
            kind="fault",
            start_utc=event.start_utc,
            end_utc=event.end_utc,
            reason=reason,
        )
        antenna.unavailable_intervals = [*antenna.unavailable_intervals, interval]
    elif event.kind == "task":
        if not any(sat.id == event.satellite_id and sat.enabled for sat in satellites):
            raise ReplanError("临时任务的目标卫星不存在或未启用")
        if event.min_service_duration_s is not None:
            min_service = int(event.min_service_duration_s)
        else:
            min_service = 4 * 3600
        window_s = int(
            (_parse_utc(event.end_utc) - _parse_utc(event.start_utc)).total_seconds()
        )
        min_service = max(1, min(min_service, window_s))
        existing_codes = {task.code for task in modified_tasks}
        code = "EVT-" + uuid.uuid4().hex[:6].upper()
        while code in existing_codes:
            code = "EVT-" + uuid.uuid4().hex[:6].upper()
        modified_tasks.append(
            TaskOut(
                id="task-" + uuid.uuid4().hex[:10],
                code=code,
                name=event.task_name.strip() or event.note.strip() or "临时任务",
                satellite_id=event.satellite_id or "",
                enabled=True,
                priority=event.priority,
                earliest_start_utc=event.start_utc,
                latest_end_utc=event.end_utc,
                min_service_duration_s=min_service,
                required_ka_count=event.required_ka_count,
                required_s_count=event.required_s_count,
                data_volume_gb=event.data_volume_gb,
                allowed_station_ids=[],
                notes=reason,
                created_at=_now_utc(),
                updated_at=_now_utc(),
            )
        )
    return (
        modified_resources,
        modified_tasks,
        modified_hours,
        {"id": interval_id, "kind": event.kind, "label": _event_label(event)},
    )


def _build_weather_summary(
    hours: dict[str, list[dict[str, Any]]],
    resources: StateResponse,
    start: datetime,
    end: datetime,
    warning: str = "",
) -> dict[str, Any]:
    stations = []
    for site in resources.stations:
        if not site.enabled:
            continue
        selected = [
            row
            for row in hours.get(site.id, [])
            if _parse_utc(row["start_utc"]) < end and _parse_utc(row["end_utc"]) > start
        ]
        stations.append(
            {
                "id": site.id,
                "name": site.name,
                "code": site.code,
                "records": selected,
                "complete_hours": sum(
                    1
                    for row in selected
                    if row.get("gust") is not None and row.get("rain") is not None
                ),
            }
        )
    version = hashlib.sha256(
        json.dumps(
            {
                "hours": hours,
                "start_utc": format_utc(start),
                "end_utc": format_utc(end),
                "warning": warning,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    return {
        "version": version,
        "generated_at_utc": _now_utc(),
        "warning": warning,
        "start_utc": format_utc(start),
        "end_utc": format_utc(end),
        "stations": stations,
    }


def _to_segments(item: dict[str, Any]) -> list[dict[str, Any]]:
    if item.get("segments"):
        return deepcopy(item["segments"])
    return [
        {
            "start_utc": item["start_utc"],
            "end_utc": item["end_utc"],
            "duration_s": int(item.get("duration_s") or 0),
            "data_gb": float(item.get("data_gb") or 0),
            "rate_mbps": float(item.get("rate_mbps") or 0),
            "station_ids": deepcopy(item.get("station_ids") or []),
            "station_names": deepcopy(item.get("station_names") or []),
            "assignments": deepcopy(item.get("assignments") or []),
        }
    ]


def _summarize_segments(segments: list[dict[str, Any]], base: dict[str, Any]) -> dict[str, Any]:
    if not segments:
        return base
    total_duration = sum(int(seg.get("duration_s") or 0) for seg in segments)
    total_data = sum(float(seg.get("data_gb") or 0) for seg in segments)
    station_ids = sorted(
        {station for seg in segments for station in (seg.get("station_ids") or [])}
    )
    station_names = sorted(
        {station for seg in segments for station in (seg.get("station_names") or [])}
    )
    assignments = []
    seen = set()
    for seg in segments:
        for assignment in seg.get("assignments") or []:
            key = (
                assignment.get("antenna_id"),
                tuple(assignment.get("bands") or []),
            )
            if key not in seen:
                seen.add(key)
                assignments.append(deepcopy(assignment))
    switch_count = max(0, len(segments) - 1)
    base.update(
        start_utc=min(seg["start_utc"] for seg in segments),
        end_utc=max(seg["end_utc"] for seg in segments),
        duration_s=total_duration,
        data_gb=round(total_data, 4),
        rate_mbps=round(total_data * 8000 / total_duration, 4) if total_duration else 0.0,
        station_ids=station_ids,
        station_names=station_names,
        station_count=len(station_ids),
        assignments=assignments,
        segments=segments,
        switched=switch_count > 0,
        switch_count=switch_count,
    )
    return base


def _frozen_prefix(
    item: dict[str, Any],
    cutoff: datetime,
) -> dict[str, Any] | None:
    start = _parse_utc(item["start_utc"])
    if cutoff <= start:
        return None
    end = min(_parse_utc(item["end_utc"]), cutoff)
    if end <= start:
        return None
    segments = []
    for segment in _to_segments(item):
        seg_start = _parse_utc(segment["start_utc"])
        seg_end = _parse_utc(segment["end_utc"])
        if seg_start >= cutoff:
            break
        clipped_end = min(seg_end, cutoff)
        if clipped_end <= seg_start:
            continue
        original = deepcopy(segment)
        original_duration = int(original.get("duration_s") or 0)
        new_duration = int((clipped_end - seg_start).total_seconds())
        if original_duration > 0:
            original["data_gb"] = round(
                float(original.get("data_gb") or 0)
                * new_duration
                / original_duration,
                4,
            )
        original["end_utc"] = format_utc(clipped_end)
        original["duration_s"] = new_duration
        segments.append(original)
    if not segments:
        return None
    frozen = deepcopy(item)
    frozen["frozen"] = True
    frozen["frozen_duration_s"] = int((end - start).total_seconds())
    frozen["frozen_start_utc"] = format_utc(start)
    frozen["frozen_end_utc"] = format_utc(end)
    return _summarize_segments(segments, frozen)


def _merge_frozen_future(
    frozen: dict[str, Any],
    future: dict[str, Any],
) -> dict[str, Any]:
    segments = _to_segments(frozen) + _to_segments(future)
    segments.sort(key=lambda item: item["start_utc"])
    merged = deepcopy(future)
    merged["frozen"] = False
    merged["has_frozen"] = True
    merged["frozen_duration_s"] = int(frozen.get("frozen_duration_s") or 0)
    merged["frozen_start_utc"] = frozen.get("start_utc")
    merged["frozen_end_utc"] = frozen.get("end_utc")
    return _summarize_segments(segments, merged)


def _assignment_resources(item: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    stations: set[str] = set()
    antennas: set[str] = set()
    segments = _to_segments(item)
    for segment in segments:
        stations.update(segment.get("station_ids") or [])
        for assignment in segment.get("assignments") or []:
            if assignment.get("station_id"):
                stations.add(assignment["station_id"])
            if assignment.get("antenna_id"):
                antennas.add(assignment["antenna_id"])
    return stations, antennas, {seg["start_utc"] for seg in segments}


def _affected_tasks(parent_plan: dict[str, Any], event: ReplanEvent) -> list[dict[str, Any]]:
    event_start = _parse_utc(event.start_utc)
    event_end = _parse_utc(event.end_utc)
    affected = []
    for item in parent_plan.get("assigned") or []:
        item_start = _parse_utc(item["start_utc"])
        item_end = _parse_utc(item["end_utc"])
        if item_end <= event_start or item_start >= event_end:
            continue
        stations, antennas, _ = _assignment_resources(item)
        hit = False
        if event.kind in {"rain", "gust", "station"}:
            hit = event.station_id in stations
        elif event.kind == "antenna":
            hit = event.antenna_id in antennas
        elif event.kind == "task":
            hit = False
        if hit:
            station_names = sorted(
                {
                    assignment.get("station_name")
                    for segment in _to_segments(item)
                    for assignment in segment.get("assignments") or []
                    if assignment.get("station_name")
                }
            )
            antenna_names = sorted(
                {
                    assignment.get("antenna_code")
                    for segment in _to_segments(item)
                    for assignment in segment.get("assignments") or []
                    if assignment.get("antenna_code")
                }
            )
            affected.append(
                {
                    "task_id": item.get("task_id"),
                    "task_code": item.get("task_code"),
                    "task_name": item.get("task_name"),
                    "satellite_code": item.get("satellite_code"),
                    "start_utc": item.get("start_utc"),
                    "end_utc": item.get("end_utc"),
                    "station_ids": sorted(stations),
                    "antenna_ids": sorted(antennas),
                    "station_names": station_names,
                    "antenna_names": antenna_names,
                }
            )
    return affected


def _conflict_tasks(
    tasks: list[TaskOut],
    resources: StateResponse,
    parent_plan: dict[str, Any],
    affected: list[dict[str, Any]],
    cutoff: datetime,
) -> list[dict[str, Any]]:
    """Find future tasks occupying stations that affected tasks may need."""
    task_by_id = {task.id: task for task in tasks}
    parent_assigned = {
        item.get("task_id"): item
        for item in parent_plan.get("assigned") or []
        if item.get("task_id")
    }
    affected_ids = {item.get("task_id") for item in affected}
    all_stations = {station.id for station in resources.stations}
    conflicts: dict[str, dict[str, Any]] = {}
    for hit in affected:
        affected_task = task_by_id.get(hit.get("task_id"))
        if affected_task is None:
            continue
        allowed = set(affected_task.allowed_station_ids) or all_stations
        hit_start = _parse_utc(hit["start_utc"])
        hit_end = _parse_utc(hit["end_utc"])
        for task_id, other in parent_assigned.items():
            if task_id in affected_ids or task_id == hit.get("task_id"):
                continue
            if _parse_utc(other["end_utc"]) <= cutoff:
                continue
            if _parse_utc(other["end_utc"]) <= hit_start or _parse_utc(other["start_utc"]) >= hit_end:
                continue
            other_stations = set(other.get("station_ids") or [])
            if not allowed or not (allowed & other_stations):
                continue
            conflicts.setdefault(
                task_id,
                {
                    "task_id": task_id,
                    "task_code": other.get("task_code"),
                    "task_name": other.get("task_name"),
                    "start_utc": other.get("start_utc"),
                    "end_utc": other.get("end_utc"),
                    "station_ids": sorted(other_stations),
                    "station_names": other.get("station_names") or [],
                    "reason": "占用受影响任务可能使用的站点资源",
                },
            )
    return sorted(
        conflicts.values(),
        key=lambda item: (item.get("start_utc") or "", item.get("task_code") or ""),
    )


def _adjustments(
    parent_assigned: dict[str, dict[str, Any]],
    new_assigned: dict[str, dict[str, Any]],
    frozen_by_task: dict[str, Any],
) -> list[dict[str, Any]]:
    result = []
    task_ids = sorted(set(parent_assigned) | set(new_assigned) | set(frozen_by_task))
    for task_id in task_ids:
        before = parent_assigned.get(task_id)
        after = new_assigned.get(task_id)
        frozen_info = frozen_by_task.get(task_id)
        if frozen_info is not None:
            kind = "部分冻结续排" if after else "已执行冻结"
        elif before and after:
            kind = "重新安排" if (
                before.get("start_utc"), before.get("end_utc")
            ) != (after.get("start_utc"), after.get("end_utc")) else "保持"
        elif after:
            kind = "新增"
        elif before:
            kind = "取消"
        else:
            kind = "保持"
        result.append(
            {
                "task_id": task_id,
                "task_code": (before or after or {}).get("task_code"),
                "task_name": (before or after or {}).get("task_name"),
                "kind": kind,
                "before": {
                    "start_utc": before.get("start_utc"),
                    "end_utc": before.get("end_utc"),
                    "station_names": before.get("station_names"),
                } if before else None,
                "after": {
                    "start_utc": after.get("start_utc"),
                    "end_utc": after.get("end_utc"),
                    "station_names": after.get("station_names"),
                } if after else None,
                "frozen_duration_s": (frozen_info or {}).get("frozen_duration_s"),
            }
        )
    return result


def _plan_task_map(tasks: list[TaskOut]) -> dict[str, TaskOut]:
    return {task.id: task for task in tasks}


def _max_buffer_seconds(resources: StateResponse) -> int:
    return max(
        (
            int(math.ceil(float(antenna.prep_time_s) + float(antenna.settle_time_s)))
            for antenna in resources.antennas
            if antenna.enabled
        ),
        default=0,
    )


def _task_duration_satisfied(item: dict[str, Any], task: TaskOut) -> bool:
    return int(item.get("duration_s") or 0) >= max(
        1, int(task.min_service_duration_s) - 1
    )


def _stability_metrics(
    parent_plan: dict[str, Any],
    plan: dict[str, Any],
) -> dict[str, Any]:
    before = {
        item.get("task_id"): item
        for item in parent_plan.get("assigned") or []
        if item.get("task_id")
    }
    after = {
        item.get("task_id"): item
        for item in plan.get("assigned") or []
        if item.get("task_id")
    }
    modified = 0
    time_shift_s = 0.0
    station_changes = 0
    new_tasks = 0
    for task_id in set(before) | set(after):
        prior = before.get(task_id)
        current = after.get(task_id)
        if prior is None:
            new_tasks += 1
            modified += 1
            continue
        if current is None:
            modified += 1
            continue
        try:
            shift = abs(
                (_parse_utc(current["start_utc"]) - _parse_utc(prior["start_utc"])).total_seconds()
            )
            end_shift = abs(
                (_parse_utc(current["end_utc"]) - _parse_utc(prior["end_utc"])).total_seconds()
            )
        except (KeyError, TypeError, ValueError):
            shift = 0.0
            end_shift = 0.0
        time_shift_s += shift
        prior_stations = set(prior.get("station_ids") or [])
        current_stations = set(current.get("station_ids") or [])
        if prior_stations != current_stations:
            station_changes += 1
        if shift > 1.0 or end_shift > 1.0 or prior_stations != current_stations:
            modified += 1
    return {
        "modified_tasks": modified,
        "time_shift_s": round(time_shift_s, 3),
        "station_changes": station_changes,
        "new_tasks": new_tasks,
    }


def _update_metrics(
    plan: dict[str, Any],
    tasks: list[TaskOut],
    frozen_by_task: dict[str, Any],
) -> None:
    task_map = _plan_task_map(tasks)
    enabled = [task for task in tasks if task.enabled]
    scheduled_ids: set[str] = set()
    p1_ids: set[str] = set()
    for item in plan.get("assigned") or []:
        task = task_map.get(item.get("task_id"))
        if not task:
            continue
        if _task_duration_satisfied(item, task):
            scheduled_ids.add(task.id)
            if task.priority == "P1":
                p1_ids.add(task.id)
    p1_tasks = [task for task in enabled if task.priority == "P1"]
    plan["metrics"] = {
        **plan.get("metrics", {}),
        "total_enabled_tasks": len(enabled),
        "valid_tasks": len(enabled) - len(plan.get("errors") or []),
        "error_tasks": len(plan.get("errors") or []),
        "scheduled_tasks": len(scheduled_ids),
        "p1_total": len(p1_tasks),
        "p1_scheduled": len(p1_ids),
        "total_data_gb": round(
            sum(float(item.get("data_gb") or 0) for item in plan.get("assigned") or []),
            4,
        ),
        "multi_station_tasks": sum(
            1
            for item in plan.get("assigned") or []
            if int(item.get("station_count") or 0) > 1
        ),
        "extra_station_uses": sum(
            max(0, int(item.get("station_count") or 0) - 1)
            for item in plan.get("assigned") or []
        ),
        "switched_tasks": sum(
            1 for item in plan.get("assigned") or [] if item.get("switched")
        ),
        "switch_count": sum(
            int(item.get("switch_count") or 0) for item in plan.get("assigned") or []
        ),
        "frozen_tasks": len(frozen_by_task),
    }


def _freeze_and_plan_tasks(
    tasks: list[TaskOut],
    parent_plan: dict[str, Any],
    freeze_before: datetime,
    lead_seconds: int,
    scope_ids: set[str] | None = None,
) -> tuple[
    list[TaskOut],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    set[str],
]:
    parent_by_task = {
        item.get("task_id"): item for item in parent_plan.get("assigned") or []
    }
    frozen_by_task: dict[str, dict[str, Any]] = {}
    visible_frozen: dict[str, dict[str, Any]] = {}
    solver_tasks: list[TaskOut] = []
    completed_ids: set[str] = set()
    replan_start = freeze_before + timedelta(seconds=lead_seconds)
    for task in tasks:
        if not task.enabled:
            continue
        if scope_ids is not None and task.id not in scope_ids:
            continue
        item = parent_by_task.get(task.id)
        supported = False
        remaining_s = int(task.min_service_duration_s)
        remaining_data_gb = float(task.data_volume_gb)
        if item is not None:
            start = _parse_utc(item["start_utc"])
            if start < freeze_before:
                frozen = _frozen_prefix(item, freeze_before)
                if frozen is not None:
                    visible_frozen[task.id] = frozen
                    frozen_by_task[task.id] = {
                        "task_id": task.id,
                        "task_code": task.code,
                        "task_name": task.name,
                        "start_utc": frozen["start_utc"],
                        "end_utc": frozen["end_utc"],
                        "duration_s": frozen["duration_s"],
                        "frozen_duration_s": frozen["frozen_duration_s"],
                        "data_gb": float(frozen.get("data_gb") or 0),
                    }
                    executed = int(frozen["frozen_duration_s"])
                    remaining_data_gb = max(
                        0.0,
                        float(task.data_volume_gb) - float(frozen.get("data_gb") or 0),
                    )
                    remaining_service = max(0, int(task.min_service_duration_s) - executed)
                    # A continuous-tracking task must get a new uninterrupted
                    # service window after an interruption. A resumable task can
                    # finish the remaining service duration and data.
                    remaining_s = (
                        int(task.min_service_duration_s)
                        if task.resume_mode == "continuous" and remaining_service > 0
                        else remaining_service
                    )
                    if remaining_service <= 0:
                        completed_ids.add(task.id)
                    else:
                        supported = True
            else:
                supported = True
        else:
            supported = True
        if not supported:
            continue
        if remaining_s <= 0:
            continue
        earliest = max(_parse_utc(task.earliest_start_utc), replan_start)
        solver_tasks.append(
            task.model_copy(
                update={
                    "earliest_start_utc": format_utc(earliest),
                    "min_service_duration_s": remaining_s,
                    "data_volume_gb": remaining_data_gb,
                    "updated_at": _now_utc(),
                }
            )
        )
    return solver_tasks, frozen_by_task, visible_frozen, completed_ids


def _weather_snapshot(
    hours: dict[str, list[dict[str, Any]]],
    summary: dict[str, Any],
) -> dict[str, Any]:
    return {
        "version": summary.get("version"),
        "generated_at_utc": summary.get("generated_at_utc"),
        "warning": summary.get("warning"),
        "start_utc": summary.get("start_utc"),
        "end_utc": summary.get("end_utc"),
        "stations": summary.get("stations") or [],
        "summary": summary,
        "hours": hours,
    }


def execute_replan(
    parent_record: dict[str, Any],
    event: ReplanEvent,
    history_store,
    *,
    freeze_before_utc: str | None = None,
    expand_scope: bool = False,
    scope: str = "local",
) -> dict[str, Any]:
    parent_plan = parent_record.get("plan") or {}
    resources, planning, tasks, satellites = _load_record(parent_record)
    plan_start = _parse_utc(parent_plan["start_utc"])
    plan_end = _parse_utc(parent_plan["end_utc"])
    parent_weather = parent_record.get("weather_snapshot")
    hours = deepcopy(parent_weather.get("hours")) if parent_weather else None
    affected = _affected_tasks(parent_plan, event)
    modified_resources, modified_tasks, modified_hours, event_info = _apply_event(
        event,
        resources,
        tasks,
        hours,
        satellites,
    )
    weather_needed = bool(parent_plan.get("weather_applied")) or event.kind in {
        "rain",
        "gust",
    }
    if weather_needed and modified_hours is None:
        raise ReplanError("原计划没有气象快照，无法生成气象事件重排")
    if expand_scope:
        freeze_before = plan_start
    elif freeze_before_utc:
        freeze_before = _parse_utc(freeze_before_utc)
    else:
        freeze_before = _parse_utc(event.start_utc)
    freeze_before = min(max(freeze_before, plan_start), plan_end)
    lead_seconds = _max_buffer_seconds(modified_resources)
    task_by_id = _plan_task_map(modified_tasks)
    parent_task_ids = {task.id for task in tasks}
    new_task_ids = {task.id for task in modified_tasks if task.id not in parent_task_ids}
    affected_ids = {item.get("task_id") for item in affected}
    parent_assigned = {
        item.get("task_id"): item for item in parent_plan.get("assigned") or []
    }
    effective_scope = "all" if expand_scope else (scope or "local")
    if effective_scope not in {"local", "conflict", "all"}:
        raise ReplanError("未知的重排范围")
    conflict_tasks = (
        _conflict_tasks(
            modified_tasks,
            modified_resources,
            parent_plan,
            affected,
            freeze_before,
        )
        if effective_scope in {"local", "conflict"}
        else []
    )
    local_scope_ids = affected_ids | new_task_ids
    if effective_scope == "all":
        scope_ids = None
    elif effective_scope == "conflict":
        scope_ids = local_scope_ids | {item["task_id"] for item in conflict_tasks}
    else:
        scope_ids = local_scope_ids
    locked_by_task = (
        {
            task_id: item
            for task_id, item in parent_assigned.items()
            if task_id not in scope_ids and task_id in task_by_id
        }
        if scope_ids is not None
        else {}
    )
    solver_tasks, frozen_by_task, visible_frozen, completed_ids = _freeze_and_plan_tasks(
        modified_tasks,
        parent_plan,
        freeze_before,
        lead_seconds,
        scope_ids,
    )
    parent_scheduled_ids = {
        item.get("task_id")
        for item in parent_plan.get("assigned") or []
        if task_by_id.get(item.get("task_id"))
        and _task_duration_satisfied(item, task_by_id[item.get("task_id")])
    }
    solver_planning = PlanningPersistedData(
        satellites=satellites,
        tasks=solver_tasks,
        updated_at=_now_utc(),
    )
    modified_resources = modified_resources.model_copy(update={"updated_at": _now_utc()})
    scene = orbit_scene(
        start=format_utc(plan_start),
        hours=max(1, int(round((plan_end - plan_start).total_seconds() / 3600))),
        step_s=60,
        planning=SnapshotStore(solver_planning),
        resources=SnapshotStore(modified_resources),
    )
    method = "replan_stable"
    epsilon = float(parent_plan.get("epsilon") or 0.0)
    summary = None
    weather_planner = None
    if weather_needed:
        warning = ""
        if parent_weather and parent_weather.get("warning"):
            warning = str(parent_weather["warning"])
        if event.kind in {"rain", "gust"}:
            warning = (warning + " · " if warning else "") + "动态重排叠加突发事件"
        summary = _build_weather_summary(
            modified_hours,
            modified_resources,
            plan_start,
            plan_end,
            warning,
        )
        weather_planner = WeatherPlanner(
            scene,
            solver_planning,
            modified_resources,
            modified_hours,
        )
    try:
        options = {
            "weather_enabled": weather_needed,
            "weather_pool": weather_planner.pool if weather_planner else None,
            "epsilon": epsilon,
        }
        plan = build_geometry_plan(
            scene,
            solver_planning,
            modified_resources,
            **options,
            optimizer=method,
            reference_plan=parent_plan,
            fixed_assignments=list(locked_by_task.values()),
        )
        result = {"plan": plan, "frontier": [plan]}
        if weather_planner:
            for frontier_plan in result["frontier"]:
                weather_planner.attach(frontier_plan, summary, epsilon)
    except RuntimeError as exc:
        return {
            "outcome": "failed",
            "requires_expansion": True,
            "suggestion": "局部重排无可行解，建议扩大重排范围（取消冻结，重新求解全部任务）。",
            "error": str(exc),
            "plan": None,
            "history": None,
            "affected_tasks": affected,
            "parent": {"id": parent_record["id"], "version": parent_record["version"]},
        }
    plan = result["plan"]
    future_by_task = {
        item.get("task_id"): item for item in plan.get("assigned") or []
    }
    merged: list[dict[str, Any]] = []
    for task_id in sorted(
        set(visible_frozen) | set(future_by_task) | set(locked_by_task),
        key=lambda value: (task_by_id.get(value).code if task_by_id.get(value) else value),
    ):
        frozen = visible_frozen.get(task_id)
        future = future_by_task.get(task_id)
        locked = locked_by_task.get(task_id)
        if frozen and future:
            merged.append(_merge_frozen_future(frozen, future))
        elif frozen:
            merged.append(frozen)
        elif future:
            merged.append(future)
        elif locked:
            merged.append(deepcopy(locked))
    merged.sort(key=lambda item: (item.get("start_utc") or "", item.get("task_code") or ""))
    plan["assigned"] = merged
    merged_by_task = {item.get("task_id"): item for item in merged}
    for item in merged:
        task = task_by_id.get(item.get("task_id"))
        if task is not None:
            item["resume_mode"] = task.resume_mode
            item["requested_data_gb"] = float(task.data_volume_gb)
        frozen_info = frozen_by_task.get(item.get("task_id"))
        if frozen_info:
            item["executed_data_gb"] = float(frozen_info.get("data_gb") or 0)
    _update_metrics(plan, modified_tasks, frozen_by_task)
    stability = _stability_metrics(parent_plan, plan)
    plan["stability"] = stability
    plan["metrics"].update(
        {
            "modified_tasks": stability["modified_tasks"],
            "time_shift_s": stability["time_shift_s"],
            "station_changes": stability["station_changes"],
        }
    )
    plan["replan"] = {
        "parent_plan_id": parent_record["id"],
        "parent_version": parent_record["version"],
        "event": event.model_dump(mode="json"),
        "event_label": _event_label(event),
        "freeze_before_utc": format_utc(freeze_before),
        "simulation_time_utc": format_utc(freeze_before),
        "scope": effective_scope,
        "expanded_scope": expand_scope or effective_scope == "all",
        "scope_task_ids": sorted(scope_ids) if scope_ids is not None else None,
        "locked_task_ids": sorted(locked_by_task),
        "conflict_task_ids": [item["task_id"] for item in conflict_tasks],
        "affected_task_ids": [item["task_id"] for item in affected],
        "frozen_tasks": list(frozen_by_task.values()),
        "new_task_ids": sorted(new_task_ids),
    }
    scheduled_ids = {
        item.get("task_id")
        for item in merged
        if task_by_id.get(item.get("task_id"))
        and _task_duration_satisfied(item, task_by_id[item.get("task_id")])
    }
    required_ids = set(parent_scheduled_ids) | set(new_task_ids)
    failed_ids = sorted(required_ids - scheduled_ids)
    requires_expansion = bool(failed_ids)
    plan["replan"]["failed_task_ids"] = failed_ids
    plan["replan"]["requires_expansion"] = requires_expansion
    next_scope = None
    if requires_expansion:
        if effective_scope == "local" and conflict_tasks:
            next_scope = "conflict"
        elif effective_scope in {"local", "conflict"}:
            next_scope = "all"
    plan["replan"]["next_scope"] = next_scope
    adjustments = _adjustments(parent_assigned, merged_by_task, frozen_by_task)
    plan["replan"]["adjustments"] = adjustments
    history_metadata = None
    if not requires_expansion:
        history_metadata = history_store.save_replan(
            parent_record["id"],
            plan,
            modified_resources.model_dump(mode="json"),
            [task.model_dump(mode="json") for task in modified_tasks],
            [satellite.model_dump(mode="json") for satellite in satellites],
            _weather_snapshot(modified_hours, summary) if summary else None,
            name=_event_label(event),
            trigger_event=event.model_dump(mode="json"),
            adjustments=adjustments,
            frozen={
                "freeze_before_utc": format_utc(freeze_before),
                "tasks": list(frozen_by_task.values()),
                "completed_task_ids": sorted(completed_ids),
            },
        )
        plan["history"] = history_metadata
    else:
        if next_scope == "conflict":
            plan["replan"]["suggestion"] = (
                "建议扩大重排范围，将占用可用站点资源的冲突任务加入重排："
                + "、".join(
                    item.get("task_code") or str(item.get("task_id"))
                    for item in conflict_tasks
                )
            )
        else:
            plan["replan"]["suggestion"] = (
                "建议扩大重排范围（取消冻结，重新求解全部未执行任务）。"
            )
    return {
        "outcome": "success" if not requires_expansion else "requires_expansion",
        "requires_expansion": requires_expansion,
        "suggestion": plan["replan"].get("suggestion"),
        "plan": plan,
        "history": history_metadata,
        "affected_tasks": affected,
        "frozen": {
            "freeze_before_utc": format_utc(freeze_before),
            "tasks": list(frozen_by_task.values()),
            "completed_task_ids": sorted(completed_ids),
        },
        "adjustments": adjustments,
        "parent": {
            "id": parent_record["id"],
            "version": parent_record["version"],
            "name": parent_record["name"],
            "family_id": parent_record["family_id"],
        },
        "event": event.model_dump(mode="json"),
        "event_info": event_info,
        "scope": effective_scope,
        "next_scope": next_scope,
        "conflict_tasks": conflict_tasks,
    }
