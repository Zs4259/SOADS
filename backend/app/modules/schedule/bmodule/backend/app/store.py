from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .models import (
    AntennaCreate,
    AntennaOut,
    AntennaUpdate,
    OutageInterval,
    PersistedData,
    ResourceSummary,
    StateResponse,
    StationCreate,
    StationOut,
    StationUpdate,
    utc_now,
)
from .seed import build_seed_data, make_default_antennas, new_antenna_id, new_station_id


class StoreError(Exception):
    pass


class NotFoundError(StoreError):
    pass


class ConflictError(StoreError):
    pass


class ResourceStore:
    """Single JSON file persistence for the resource configuration.

    The file is small and the application is single-user, so an in-process lock plus
    atomic replace is enough. All writes keep a full resource snapshot, which also
    makes later schedule experiments easy to archive.
    """

    def __init__(self, path: Path, auto_seed: bool = True) -> None:
        self.path = path.resolve()
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self._data = self._load()
        elif auto_seed:
            self._data = build_seed_data()
            self._write()
        else:
            self._data = PersistedData(
                stations=[],
                antennas=[],
                updated_at=utc_now(),
            )

    def _load(self) -> PersistedData:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreError(f"无法读取资源数据文件 {self.path}: {exc}") from exc
        try:
            return PersistedData.model_validate(raw)
        except Exception as exc:  # Pydantic ValidationError is intentionally wrapped
            raise StoreError(f"资源数据文件格式无效 {self.path}: {exc}") from exc

    def _write(self) -> None:
        self._data = self._data.model_copy(update={"updated_at": utc_now()})
        payload = self._data.model_dump(mode="json")
        temp_path = self.path.with_name(self.path.name + ".tmp")
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp_path, self.path)

    def _state(self) -> StateResponse:
        stations = self._data.stations
        antennas = self._data.antennas
        summary = ResourceSummary(
            station_count=len(stations),
            enabled_station_count=sum(1 for station in stations if station.enabled),
            antenna_count=len(antennas),
            enabled_antenna_count=sum(1 for antenna in antennas if antenna.enabled),
            ka_capable_count=sum(1 for antenna in antennas if antenna.band_mode in ("KA", "KAS")),
            enabled_ka_capable_count=sum(
                1
                for antenna in antennas
                if antenna.enabled and antenna.band_mode in ("KA", "KAS")
            ),
            s_capable_count=sum(1 for antenna in antennas if antenna.band_mode in ("S", "KAS")),
            enabled_s_capable_count=sum(
                1
                for antenna in antennas
                if antenna.enabled and antenna.band_mode in ("S", "KAS")
            ),
            dual_band_count=sum(1 for antenna in antennas if antenna.band_mode == "KAS"),
            enabled_dual_band_count=sum(
                1
                for antenna in antennas
                if antenna.enabled and antenna.band_mode == "KAS"
            ),
        )
        return StateResponse(
            stations=stations,
            antennas=antennas,
            summary=summary,
            updated_at=self._data.updated_at,
        )

    def state(self) -> StateResponse:
        with self._lock:
            return self._state()

    def get_station(self, station_id: str) -> StationOut:
        for station in self._data.stations:
            if station.id == station_id:
                return station
        raise NotFoundError(f"站点不存在：{station_id}")

    def get_antenna(self, antenna_id: str) -> AntennaOut:
        for antenna in self._data.antennas:
            if antenna.id == antenna_id:
                return antenna
        raise NotFoundError(f"天线不存在：{antenna_id}")

    @staticmethod
    def _ensure_station_code_unique(
        stations: list[StationOut], code: str, exclude_id: str | None = None
    ) -> None:
        target = code.upper()
        for station in stations:
            if station.code == target and station.id != exclude_id:
                raise ConflictError(f"站点编号已存在：{station.code}")

    @staticmethod
    def _ensure_antenna_code_unique(
        antennas: list[AntennaOut], code: str, exclude_id: str | None = None
    ) -> None:
        target = code.upper()
        for antenna in antennas:
            if antenna.code == target and antenna.id != exclude_id:
                raise ConflictError(f"天线编号已存在：{antenna.code}")

    def create_station(self, payload: StationCreate) -> StateResponse:
        with self._lock:
            self._ensure_station_code_unique(self._data.stations, payload.code)
            timestamp = utc_now()
            station_id = new_station_id()
            while any(station.id == station_id for station in self._data.stations):
                station_id = new_station_id()
            station = StationOut(
                id=station_id,
                created_at=timestamp,
                updated_at=timestamp,
                **payload.model_dump(exclude={"seed_default_antennas"}),
            )
            self._data.stations.append(station)
            if payload.seed_default_antennas:
                self._data.antennas.extend(make_default_antennas(station, timestamp))
            self._write()
            return self._state()

    def update_station(self, station_id: str, payload: StationUpdate) -> StateResponse:
        with self._lock:
            current = self.get_station(station_id)
            self._ensure_station_code_unique(
                self._data.stations, payload.code, exclude_id=station_id
            )
            station = StationOut(
                id=current.id,
                created_at=current.created_at,
                updated_at=utc_now(),
                **payload.model_dump(),
            )
            self._data.stations = [
                station if item.id == station_id else item for item in self._data.stations
            ]
            self._write()
            return self._state()

    def delete_station(self, station_id: str) -> StateResponse:
        with self._lock:
            if not any(station.id == station_id for station in self._data.stations):
                raise NotFoundError(f"站点不存在：{station_id}")
            self._data.stations = [
                station for station in self._data.stations if station.id != station_id
            ]
            self._data.antennas = [
                antenna for antenna in self._data.antennas if antenna.station_id != station_id
            ]
            self._write()
            return self._state()

    def report_station_maintenance(
        self,
        station_id: str,
        interval: OutageInterval,
    ) -> StateResponse:
        with self._lock:
            current = self.get_station(station_id)
            if any(
                item.kind == interval.kind
                and item.start_utc == interval.start_utc
                and item.end_utc == interval.end_utc
                for item in current.outage_intervals
            ):
                raise ConflictError("该站点同一时段已有同类型维护/不可用记录")
            station = current.model_copy(
                update={
                    "outage_intervals": [*current.outage_intervals, interval],
                    "updated_at": utc_now(),
                }
            )
            self._data.stations = [
                station if item.id == station_id else item
                for item in self._data.stations
            ]
            self._write()
            return self._state()

    def cancel_station_maintenance(
        self,
        station_id: str,
        interval_id: str,
    ) -> StateResponse:
        with self._lock:
            current = self.get_station(station_id)
            remaining = [
                item for item in current.outage_intervals if item.id != interval_id
            ]
            if len(remaining) == len(current.outage_intervals):
                raise NotFoundError("站级维护记录不存在")
            station = current.model_copy(
                update={
                    "outage_intervals": remaining,
                    "updated_at": utc_now(),
                }
            )
            self._data.stations = [
                station if item.id == station_id else item
                for item in self._data.stations
            ]
            self._write()
            return self._state()

    def create_antenna(self, payload: AntennaCreate) -> StateResponse:
        with self._lock:
            self.get_station(payload.station_id)
            self._ensure_antenna_code_unique(self._data.antennas, payload.code)
            timestamp = utc_now()
            antenna_id = new_antenna_id()
            while any(antenna.id == antenna_id for antenna in self._data.antennas):
                antenna_id = new_antenna_id()
            antenna = AntennaOut(
                id=antenna_id,
                station_id=payload.station_id,
                created_at=timestamp,
                updated_at=timestamp,
                **payload.model_dump(exclude={"station_id"}),
            )
            self._data.antennas.append(antenna)
            self._write()
            return self._state()

    def update_antenna(self, antenna_id: str, payload: AntennaUpdate) -> StateResponse:
        with self._lock:
            current = self.get_antenna(antenna_id)
            self._ensure_antenna_code_unique(self._data.antennas, payload.code, exclude_id=antenna_id)
            antenna = AntennaOut(
                id=current.id,
                station_id=current.station_id,
                created_at=current.created_at,
                updated_at=utc_now(),
                **payload.model_dump(),
            )
            self._data.antennas = [
                antenna if item.id == antenna_id else item for item in self._data.antennas
            ]
            self._write()
            return self._state()

    def delete_antenna(self, antenna_id: str) -> StateResponse:
        with self._lock:
            if not any(antenna.id == antenna_id for antenna in self._data.antennas):
                raise NotFoundError(f"天线不存在：{antenna_id}")
            self._data.antennas = [
                antenna for antenna in self._data.antennas if antenna.id != antenna_id
            ]
            self._write()
            return self._state()

    def report_antenna_maintenance(
        self,
        antenna_id: str,
        interval: OutageInterval,
    ) -> StateResponse:
        with self._lock:
            current = self.get_antenna(antenna_id)
            if any(
                item.kind == interval.kind
                and item.start_utc == interval.start_utc
                and item.end_utc == interval.end_utc
                for item in current.unavailable_intervals
            ):
                raise ConflictError("该天线同一时段已有同类型维护/不可用记录")
            antenna = current.model_copy(
                update={
                    "unavailable_intervals": [
                        *current.unavailable_intervals,
                        interval,
                    ],
                    "updated_at": utc_now(),
                }
            )
            self._data.antennas = [
                antenna if item.id == antenna_id else item
                for item in self._data.antennas
            ]
            self._write()
            return self._state()

    def cancel_antenna_maintenance(
        self,
        antenna_id: str,
        interval_id: str,
    ) -> StateResponse:
        with self._lock:
            current = self.get_antenna(antenna_id)
            remaining = [
                item
                for item in current.unavailable_intervals
                if item.id != interval_id
            ]
            if len(remaining) == len(current.unavailable_intervals):
                raise NotFoundError("天线维护记录不存在")
            antenna = current.model_copy(
                update={
                    "unavailable_intervals": remaining,
                    "updated_at": utc_now(),
                }
            )
            self._data.antennas = [
                antenna if item.id == antenna_id else item
                for item in self._data.antennas
            ]
            self._write()
            return self._state()
