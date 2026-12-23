"""气象态势的站点/天线来源：优先读取模块 B（schedule）的运行时资源数据。

模块 B 会把站点与天线保存在 ``<data_dir>/schedule/resources.json``（本仓库
``backend/var/schedule/resources.json``）。这里以只读方式读取同一份数据，
不导入模块 B、不修改模块 B 的任何文件；文件不存在时回退到底座主数据
``config/catalog``，保证模块在独立测试或未启用 B 时仍可运行。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.catalog import get_catalog
from app.core.module import PlatformContext

logger = logging.getLogger("soads.weather")


@dataclass(frozen=True)
class WeatherStation:
    id: str
    code: str
    name: str
    lat_deg: float
    lon_deg: float
    alt_m: float | None
    region: str | None
    antenna_ids: tuple[str, ...]
    ka_antenna_ids: tuple[str, ...]
    s_antenna_ids: tuple[str, ...]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _stations_from_catalog() -> list[WeatherStation]:
    catalog = get_catalog()
    out: list[WeatherStation] = []
    for station in catalog.stations():
        antennas = catalog.antennas_of(station.id)
        code = station.id[3:] if station.id.upper().startswith("ST-") else station.id
        out.append(
            WeatherStation(
                id=station.id,
                code=code,
                name=station.name,
                lat_deg=station.lat_deg,
                lon_deg=station.lon_deg,
                alt_m=station.alt_m,
                region=station.region,
                antenna_ids=tuple(a.id for a in antennas),
                ka_antenna_ids=tuple(a.id for a in antennas if a.band == "ka"),
                s_antenna_ids=tuple(a.id for a in antennas if a.band == "s"),
            )
        )
    return out


def _read_module_b_resources(ctx: PlatformContext) -> dict[str, Any] | None:
    path = Path(ctx.config.data_dir) / "schedule" / "resources.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("读取模块 B 站点资源失败，回退到底座主数据")
        return None
    return data if isinstance(data, dict) else None


def _stations_from_module_b(ctx: PlatformContext) -> list[WeatherStation]:
    data = _read_module_b_resources(ctx)
    if not data:
        return []
    raw_stations = data.get("stations")
    raw_antennas = data.get("antennas")
    if not isinstance(raw_stations, list) or not isinstance(raw_antennas, list):
        return []

    antennas_by_station: dict[str, list[dict[str, Any]]] = {}
    for antenna in raw_antennas:
        if not isinstance(antenna, dict) or antenna.get("enabled") is False:
            continue
        station_id = _text(antenna.get("station_id"))
        antenna_id = _text(antenna.get("id"))
        if station_id is None or antenna_id is None:
            continue
        antennas_by_station.setdefault(station_id, []).append(antenna)

    out: list[WeatherStation] = []
    for station in raw_stations:
        if not isinstance(station, dict) or station.get("enabled") is False:
            continue
        station_id = _text(station.get("id"))
        name = _text(station.get("name"))
        lat = _num(station.get("lat_deg"))
        lon = _num(station.get("lon_deg"))
        if station_id is None or name is None or lat is None or lon is None:
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        antennas = antennas_by_station.get(station_id, [])
        antenna_ids: list[str] = []
        ka_ids: list[str] = []
        s_ids: list[str] = []
        for antenna in antennas:
            antenna_id = _text(antenna.get("id"))
            if antenna_id is None:
                continue
            band_mode = str(antenna.get("band_mode") or "").upper()
            antenna_ids.append(antenna_id)
            if isinstance(antenna.get("ka"), dict) or band_mode in {"KA", "KAS"}:
                ka_ids.append(antenna_id)
            if isinstance(antenna.get("s"), dict) or band_mode in {"S", "KAS"}:
                s_ids.append(antenna_id)
        out.append(
            WeatherStation(
                id=station_id,
                code=_text(station.get("code")) or station_id,
                name=name,
                lat_deg=lat,
                lon_deg=lon,
                alt_m=_num(
                    station.get("altitude_m")
                    if station.get("altitude_m") is not None
                    else station.get("alt_m")
                ),
                region=_text(station.get("region")) or None,
                antenna_ids=tuple(antenna_ids),
                ka_antenna_ids=tuple(ka_ids),
                s_antenna_ids=tuple(s_ids),
            )
        )
    return out


def list_stations(ctx: PlatformContext) -> list[WeatherStation]:
    """站点列表：模块 B 的运行时站点优先；不可用时回退底座主数据。"""
    stations = _stations_from_module_b(ctx)
    return stations if stations else _stations_from_catalog()


def get_station(ctx: PlatformContext, station_id: str | None) -> WeatherStation | None:
    stations = list_stations(ctx)
    if not stations:
        return None
    if not station_id:
        return stations[0]
    for station in stations:
        if station.id == station_id:
            return station
    wanted = station_id.strip().upper()
    code = wanted[3:] if wanted.startswith("ST-") else wanted
    for station in stations:
        if station.id.upper() == wanted or station.code.upper() == code:
            return station
    return None
