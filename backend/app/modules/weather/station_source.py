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
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.catalog import get_catalog
from app.core.module import PlatformContext
from app.core.timeutil import parse_utc

logger = logging.getLogger("soads.weather")


@dataclass(frozen=True)
class WeatherAntenna:
    id: str
    code: str
    name: str
    band_mode: str
    enabled: bool
    unavailable_now: bool
    maintenance_count: int
    ka_frequency_ghz: float | None = None
    ka_polarization: str | None = None
    ka_clear_sky_margin_db: float | None = None
    ka_min_remaining_margin_db: float | None = None
    ka_max_data_rate_mbps: float | None = None
    ka_rate_profile: tuple[tuple[float, float], ...] = ()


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
    enabled: bool = True
    outage_now: bool = False
    outage_count: int = 0
    antennas: tuple[WeatherAntenna, ...] = ()


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _interval_summary(values: Any, now: datetime) -> tuple[int, bool]:
    if not isinstance(values, list):
        return 0, False
    count = 0
    active = False
    for item in values:
        if not isinstance(item, dict):
            continue
        start_raw = _text(item.get("start_utc"))
        end_raw = _text(item.get("end_utc"))
        if start_raw is None or end_raw is None:
            continue
        try:
            start = parse_utc(start_raw)
            end = parse_utc(end_raw)
        except Exception:  # noqa: BLE001 - 异常区间按无效数据跳过
            continue
        if start is None or end is None:
            continue
        count += 1
        if start <= now < end:
            active = True
    return count, active


def _rate_profile(raw: Any) -> tuple[tuple[float, float], ...]:
    if not isinstance(raw, list):
        return ()
    out: list[tuple[float, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        margin = _num(item.get("margin_db"))
        rate = _num(item.get("rate_mbps"))
        if margin is not None and rate is not None:
            out.append((margin, rate))
    return tuple(sorted(out, key=lambda pair: pair[0], reverse=True))


def _antenna_from_b(raw: dict[str, Any], now: datetime) -> WeatherAntenna:
    antenna_id = _text(raw.get("id")) or ""
    code = _text(raw.get("code")) or antenna_id
    ka = raw.get("ka") if isinstance(raw.get("ka"), dict) else None
    s_cfg = raw.get("s") if isinstance(raw.get("s"), dict) else None
    band_mode = str(raw.get("band_mode") or "").upper()
    if not band_mode:
        band_mode = "KAS" if ka and s_cfg else "KA" if ka else "S" if s_cfg else "OTHER"
    count, active = _interval_summary(raw.get("unavailable_intervals"), now)
    return WeatherAntenna(
        id=antenna_id,
        code=code,
        name=_text(raw.get("name")) or code,
        band_mode=band_mode,
        enabled=raw.get("enabled") is not False,
        unavailable_now=active,
        maintenance_count=count,
        ka_frequency_ghz=_num(ka.get("frequency_ghz")) if ka else None,
        ka_polarization=_text(ka.get("polarization")) if ka else None,
        ka_clear_sky_margin_db=_num(ka.get("clear_sky_margin_db")) if ka else None,
        ka_min_remaining_margin_db=_num(ka.get("min_remaining_margin_db")) if ka else None,
        ka_max_data_rate_mbps=_num(ka.get("max_data_rate_mbps")) if ka else None,
        ka_rate_profile=_rate_profile(ka.get("rate_profile")) if ka else (),
    )


def _stations_from_catalog() -> list[WeatherStation]:
    catalog = get_catalog()
    out: list[WeatherStation] = []
    for station in catalog.stations():
        antennas = catalog.antennas_of(station.id)
        code = station.id[3:] if station.id.upper().startswith("ST-") else station.id
        records = tuple(
            WeatherAntenna(
                id=a.id,
                code=a.id,
                name=a.id,
                band_mode=a.band.upper(),
                enabled=True,
                unavailable_now=False,
                maintenance_count=0,
            )
            for a in antennas
        )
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
                antennas=records,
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

    now = ctx.now_utc
    antennas_by_station: dict[str, list[WeatherAntenna]] = {}
    for antenna in raw_antennas:
        if not isinstance(antenna, dict):
            continue
        station_id = _text(antenna.get("station_id"))
        if station_id is None:
            continue
        record = _antenna_from_b(antenna, now)
        if not record.id:
            continue
        antennas_by_station.setdefault(station_id, []).append(record)

    out: list[WeatherStation] = []
    for station in raw_stations:
        if not isinstance(station, dict):
            continue
        station_id = _text(station.get("id"))
        name = _text(station.get("name"))
        lat = _num(station.get("lat_deg"))
        lon = _num(station.get("lon_deg"))
        if station_id is None or name is None or lat is None or lon is None:
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        antennas = tuple(antennas_by_station.get(station_id, []))
        enabled_antennas = tuple(antenna for antenna in antennas if antenna.enabled)
        outage_count, outage_now = _interval_summary(station.get("outage_intervals"), now)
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
                antenna_ids=tuple(a.id for a in enabled_antennas),
                ka_antenna_ids=tuple(
                    a.id
                    for a in enabled_antennas
                    if a.ka_frequency_ghz is not None or a.band_mode in {"KA", "KAS"}
                ),
                s_antenna_ids=tuple(a.id for a in enabled_antennas if a.band_mode in {"S", "KAS"}),
                enabled=station.get("enabled") is not False,
                outage_now=outage_now,
                outage_count=outage_count,
                antennas=antennas,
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
