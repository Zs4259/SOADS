from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

from .models import utc_now
from .planning_models import (
    PlanningPersistedData,
    PlanningStateResponse,
    PlanningSummary,
    SatelliteDailyRequirementBatch,
    SatelliteOut,
    SatelliteUpdate,
    TaskCreate,
    TaskOut,
    TaskUpdate,
    parse_tle,
)
from .planning_seed import build_seed_planning
from .store import ConflictError, NotFoundError, StoreError


class PlanningStore:
    def __init__(self, path: Path, auto_seed: bool = True) -> None:
        self.path = path.resolve()
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self._data = self._load()
        elif auto_seed:
            self._data = build_seed_planning()
            self._write()
        else:
            self._data = PlanningPersistedData(
                satellites=[],
                tasks=[],
                updated_at=utc_now(),
            )

    def _load(self) -> PlanningPersistedData:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreError(f"无法读取任务计划数据文件 {self.path}: {exc}") from exc
        try:
            return PlanningPersistedData.model_validate(raw)
        except Exception as exc:
            raise StoreError(f"任务计划数据文件格式无效 {self.path}: {exc}") from exc

    def _write(self) -> None:
        self._data = self._data.model_copy(update={"updated_at": utc_now()})
        payload = self._data.model_dump(mode="json")
        temp_path = self.path.with_name(self.path.name + ".tmp")
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp_path, self.path)

    def _state(self) -> PlanningStateResponse:
        tasks = self._data.tasks
        satellites = self._data.satellites
        summary = PlanningSummary(
            satellite_count=len(satellites),
            enabled_satellite_count=sum(1 for satellite in satellites if satellite.enabled),
            task_count=len(tasks),
            enabled_task_count=sum(1 for task in tasks if task.enabled),
            p1_task_count=sum(1 for task in tasks if task.priority == "P1"),
            total_data_volume_gb=round(sum(task.data_volume_gb for task in tasks), 3),
            satellites_with_tasks=len({task.satellite_id for task in tasks}),
            total_daily_min_link_s=sum(satellite.daily_min_link_s for satellite in satellites),
            enabled_daily_min_link_s=sum(
                satellite.daily_min_link_s
                for satellite in satellites
                if satellite.enabled
            ),
        )
        return PlanningStateResponse(
            satellites=satellites,
            tasks=tasks,
            summary=summary,
            updated_at=self._data.updated_at,
        )

    def state(self) -> PlanningStateResponse:
        with self._lock:
            return self._state()

    def get_satellite(self, satellite_id: str) -> SatelliteOut:
        for satellite in self._data.satellites:
            if satellite.id == satellite_id:
                return satellite
        raise NotFoundError(f"卫星不存在：{satellite_id}")

    def update_satellite(self, satellite_id: str, payload: SatelliteUpdate) -> PlanningStateResponse:
        with self._lock:
            current = self.get_satellite(satellite_id)
            if payload.code != current.code and any(
                satellite.code == payload.code and satellite.id != satellite_id
                for satellite in self._data.satellites
            ):
                raise ConflictError(f"卫星编号已存在：{payload.code}")
            derived = parse_tle(payload.tle_line1, payload.tle_line2)
            payload_data = payload.model_dump()
            for field in ("link_setup_s", "link_teardown_s"):
                if field not in payload.model_fields_set:
                    payload_data[field] = getattr(current, field)
            if payload.daily_min_link_s is None:
                payload_data["daily_min_link_s"] = current.daily_min_link_s
            if payload.high_elevation_min_deg is None:
                payload_data["high_elevation_min_deg"] = current.high_elevation_min_deg
            if payload.high_elevation_min_duration_s is None:
                payload_data["high_elevation_min_duration_s"] = (
                    current.high_elevation_min_duration_s
                )
            if payload.link_priority is None:
                payload_data["link_priority"] = current.link_priority
            if payload.daily_plans is None:
                payload_data["daily_plans"] = current.daily_plans
            if (
                payload_data["high_elevation_min_duration_s"]
                > payload_data["daily_min_link_s"]
            ):
                raise ValueError("高仰角每日最低时长不能超过每日最低建链时长")
            satellite = SatelliteOut(
                id=current.id,
                created_at=current.created_at,
                updated_at=utc_now(),
                **payload_data,
                **derived,
            )
            self._data.satellites = [
                satellite if item.id == satellite_id else item for item in self._data.satellites
            ]
            self._write()
            return self._state()

    def set_daily_link_requirements(
        self,
        payload: SatelliteDailyRequirementBatch,
    ) -> PlanningStateResponse:
        with self._lock:
            by_id = {satellite.id: satellite for satellite in self._data.satellites}
            unknown = [
                item.satellite_id
                for item in payload.satellites
                if item.satellite_id not in by_id
            ]
            if unknown:
                raise NotFoundError(f"卫星不存在：{', '.join(sorted(set(unknown)))}")
            timestamp = utc_now()
            updates = {
                item.satellite_id: int(item.daily_min_link_s)
                for item in payload.satellites
            }
            for satellite_id, daily_s in updates.items():
                satellite = by_id[satellite_id]
                if satellite.high_elevation_min_duration_s > daily_s:
                    raise ValueError(
                        f"{satellite.code} 的高仰角每日最低时长不能超过每日最低建链时长"
                    )
            satellites = []
            for satellite in self._data.satellites:
                if satellite.id in updates:
                    satellite = satellite.model_copy(
                        update={
                            "daily_min_link_s": updates[satellite.id],
                            "updated_at": timestamp,
                        }
                    )
                satellites.append(satellite)
            self._data.satellites = satellites
            self._write()
            return self._state()

    def get_task(self, task_id: str) -> TaskOut:
        for task in self._data.tasks:
            if task.id == task_id:
                return task
        raise NotFoundError(f"任务计划不存在：{task_id}")

    def _validate_task(
        self,
        payload: TaskCreate | TaskUpdate,
        exclude_id: str | None = None,
        valid_station_ids: set[str] | None = None,
    ) -> None:
        if not any(satellite.id == payload.satellite_id for satellite in self._data.satellites):
            raise NotFoundError(f"卫星不存在：{payload.satellite_id}")
        for task in self._data.tasks:
            if task.code == payload.code and task.id != exclude_id:
                raise ConflictError(f"任务编号已存在：{task.code}")
        if valid_station_ids is not None:
            unknown = sorted(set(payload.allowed_station_ids) - valid_station_ids)
            if unknown:
                raise ValueError(f"允许站点不存在：{', '.join(unknown)}")

    def create_task(
        self,
        payload: TaskCreate,
        valid_station_ids: set[str] | None = None,
    ) -> PlanningStateResponse:
        with self._lock:
            self._validate_task(payload, valid_station_ids=valid_station_ids)
            timestamp = utc_now()
            task_id = f"task-{uuid.uuid4().hex[:10]}"
            while any(task.id == task_id for task in self._data.tasks):
                task_id = f"task-{uuid.uuid4().hex[:10]}"
            task = TaskOut(
                id=task_id,
                created_at=timestamp,
                updated_at=timestamp,
                **payload.model_dump(),
            )
            self._data.tasks.append(task)
            self._write()
            return self._state()

    def update_task(
        self,
        task_id: str,
        payload: TaskUpdate,
        valid_station_ids: set[str] | None = None,
    ) -> PlanningStateResponse:
        with self._lock:
            current = self.get_task(task_id)
            self._validate_task(payload, exclude_id=task_id, valid_station_ids=valid_station_ids)
            task = TaskOut(
                id=current.id,
                created_at=current.created_at,
                updated_at=utc_now(),
                **payload.model_dump(),
            )
            self._data.tasks = [
                task if item.id == task_id else item for item in self._data.tasks
            ]
            self._write()
            return self._state()

    def delete_task(self, task_id: str) -> PlanningStateResponse:
        with self._lock:
            if not any(task.id == task_id for task in self._data.tasks):
                raise NotFoundError(f"任务计划不存在：{task_id}")
            self._data.tasks = [task for task in self._data.tasks if task.id != task_id]
            self._write()
            return self._state()
