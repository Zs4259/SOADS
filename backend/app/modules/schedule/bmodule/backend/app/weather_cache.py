"""Provider records retain their original UTC labels. Scheduling uses half-open hours."""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import httpx

from .weather_sources import (
    fetch_met_norway, fetch_open_meteo, format_utc, normalize_met_norway,
    normalize_open_meteo, parse_utc,
)

HOUR = timedelta(hours=1)
PRIMARY = "open-meteo"
BACKUP = "met-norway"
MAX_AGE = 3 * HOUR
LOOKBACK = 6 * HOUR


def number(raw):
    if type(raw) in (float, int) and math.isfinite(raw) and raw >= 0:
        return raw
    return None


def liquid_rate(record, hours):
    rain, showers = number(record.get("rain_mm")), number(record.get("showers_mm"))
    if rain is not None and showers is not None:
        return (rain + showers) / hours
    total = number(record.get("precipitation_mm"))
    if total is None:
        return None
    symbol = (record.get("weather_symbol_code") or "").lower()
    if total == 0 or "snow" in symbol:
        return 0.0
    if "rain" in symbol or "sleet" in symbol:
        return total / hours
    return None


def _station_cache(raw, site):
    for item in raw.get("stations", []):
        if not isinstance(item, dict) or item.get("station_id") != site.id:
            continue
        if (item.get("latitude", site.lat_deg), item.get("longitude", site.lon_deg)) == (site.lat_deg, site.lon_deg):
            data = item.get("forecasts")
            return data if isinstance(data, dict) else {}
    return {}


def timeline(raw, site, start, end, now):
    """Join by the actual interval, taking the shortest valid backup first."""
    rows = {}
    cursor = start.replace(minute=0, second=0, microsecond=0)
    while cursor < end:
        rows[cursor] = dict(start_utc=format_utc(cursor), end_utc=format_utc(cursor + HOUR),
                            gust=None, wind=None, rain=None, sources={})
        cursor += HOUR
    providers = _station_cache(raw, site)
    for name in (PRIMARY, BACKUP):
        forecast = providers.get(name) or {}
        if not isinstance(forecast, dict):
            continue
        records = _records(forecast)
        for rec in sorted(records, key=lambda row: 0 if row.get("period_hours") == 1 else 1):
            try:
                stamp = parse_utc(rec["time_utc"])
                fetched = parse_utc(rec.get("fetched_at_utc") or forecast.get("fetched_at_utc") or raw["generated_at_utc"])
            except (TypeError, ValueError, KeyError, AttributeError):
                continue
            if now - fetched > MAX_AGE or fetched - now > timedelta(minutes=5):
                continue
            hours = rec.get("period_hours")
            # MET instant wind is not a 6-hour gust prediction.
            rounded = 6 if hours == 6 else 1
            origin = stamp - HOUR if name == PRIMARY else stamp
            for offset in range(rounded):
                hour = origin + offset * HOUR
                if hour not in rows:
                    continue
                row = rows[hour]
                values = {"rain": liquid_rate(rec, rounded) if hours else None}
                if offset == 0:
                    values["gust"] = number(rec.get("wind_gust_ms"))
                for key, value in values.items():
                    if value is not None and row[key] is None:
                        row[key] = value
                        row["sources"][key] = name
                        if key == "rain":
                            row["rain_period_h"] = rounded
            # Sustained wind is instantaneous for both providers.
            if stamp in rows and rows[stamp]["wind"] is None:
                value = number(rec.get("wind_speed_ms"))
                if value is not None:
                    rows[stamp]["wind"] = value
                    rows[stamp]["sources"]["wind"] = name
    return list(rows.values())


def _fetch(args):
    site, name, start, end, now = args
    try:
        with httpx.Client(timeout=5) as client:
            if name == PRIMARY:
                payload = fetch_open_meteo(client, site.lat_deg, site.lon_deg, start, end, retries=1)
                return normalize_open_meteo(payload, start, end + HOUR, now)
            payload = fetch_met_norway(client, site.lat_deg, site.lon_deg, retries=1)
            return normalize_met_norway(payload, start, end, now)
    except (httpx.HTTPError, RuntimeError, KeyError, TypeError, ValueError, AttributeError):
        return None


def _records(source):
    for name in ("records", "fallback_records"):
        rows = source.get(name)
        if isinstance(rows, list):
            yield from (r for r in rows if isinstance(r, dict))


def _merge(previous, new, old_stamp, now):
    # Keep older rows only if they supply a field missing in newer rows.
    # Each row keeps its own expiry, including after repeated partial updates.
    retained, covered, fallback = {}, {}, []
    current = parse_utc(now)
    for source, stamp in [(new, now), (previous, old_stamp)]:
        for row in _records(source):
            fetched = row.get("fetched_at_utc") or source.get("fetched_at_utc") or stamp
            try:
                key = format_utc(parse_utc(row["time_utc"]))
                if current - parse_utc(fetched) > MAX_AGE:
                    continue
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            fields = {field for field in ("wind_speed_ms", "wind_gust_ms")
                      if number(row.get(field)) is not None}
            if row.get("period_hours") and liquid_rate(row, 1) is not None:
                fields.add("rain")
            saved = dict(row, fetched_at_utc=fetched)
            if key not in retained:
                retained[key] = saved
                covered[key] = fields
            elif fields - covered[key]:
                fallback.append(saved)
                covered[key].update(fields)
    records = [retained[key] for key in sorted(retained)]
    coverage = {field: sum(r.get(field) is not None for r in records)
                for field in new.get("coverage", {})}
    return {**new, "records": records, "fallback_records": fallback,
            "coverage": {**coverage, "records": len(records)}}


class WeatherCache:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()
        self.last_attempt = None
        self.last_warning = ""

    def read(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict) and isinstance(raw.get("stations"), list):
                return raw
        except (OSError, ValueError):
            pass
        return {}

    def _update(self, raw, sites, start, end, now):
        stamp = format_utc(now)
        jobs = [(s, p, start, end, stamp) for s in sites for p in (PRIMARY, BACKUP)]
        failures = []
        fresh = {}
        with ThreadPoolExecutor(max_workers=6) as workers:
            for (site, name, *_), forecast in zip(jobs, workers.map(_fetch, jobs)):
                if not forecast or not forecast.get("records"):
                    failures.append(f"{site.code} {name}")
                else:
                    fresh[site.id, name] = forecast
        self.last_warning = "未取得更新，保留有效缓存 · " + "、".join(failures) if failures else ""
        if not fresh:
            return raw
        stations = []
        for site in sites:
            old = _station_cache(raw, site)
            forecasts = {name: {**source, "fetched_at_utc": source.get("fetched_at_utc")
                                or raw.get("generated_at_utc")}
                         for name, source in old.items() if isinstance(source, dict)}
            for name in (PRIMARY, BACKUP):
                if (site.id, name) in fresh:
                    forecasts[name] = _merge(forecasts.get(name, {}), fresh[site.id, name],
                                             raw.get("generated_at_utc"), stamp)
            stations.append(dict(station_id=site.id, station_code=site.code,
                                 station_name=site.name, latitude=site.lat_deg,
                                 longitude=site.lon_deg, altitude_m=site.altitude_m,
                                 enabled=site.enabled, forecasts=forecasts))
        updated = {**raw, "generated_at_utc": stamp, "stations": stations,
                   "window": dict(start_utc=format_utc(start), end_utc=format_utc(end),
                                  hours=(end-start).total_seconds()/3600)}
        self.path.parent.mkdir(exist_ok=True, parents=True)
        with NamedTemporaryFile("w", dir=self.path.parent, encoding="utf-8", delete=False) as temp:
            json.dump(updated, temp, ensure_ascii=False, indent=2, allow_nan=False)
        Path(temp.name).replace(self.path)
        return updated

    def snapshot(self, resources, start, end, refresh="none"):
        with self.lock:
            now = datetime.now(UTC)
            raw = self.read()
            sites = [s for s in resources.stations if s.enabled]
            first = start.replace(minute=0, second=0, microsecond=0) - LOOKBACK
            last = end.replace(minute=0, second=0, microsecond=0) + (HOUR if end.minute or end.second else timedelta())
            lead_s = max((a.stow_lead_s for a in resources.antennas if a.enabled), default=0)
            last += max(1, math.ceil(lead_s/3600)) * HOUR  # advance stow

            def build():
                return {s.id: timeline(raw, s, first, last, now) for s in sites}

            hours = build()
            missing = any(r["gust"] is None or r["rain"] is None
                          for values in hours.values() for r in values)
            key = (first, last, tuple((s.id, s.lat_deg, s.lon_deg) for s in sites))
            recent = self.last_attempt and self.last_attempt[0] == key and time.monotonic() - self.last_attempt[1] < 300
            if refresh == "force" or (refresh == "auto" and missing and not recent):
                if os.getenv("SATMODB_WEATHER_OFFLINE") == "1":
                    self.last_warning = "离线模式，仅使用有效缓存"
                else:
                    self.last_attempt = (key, time.monotonic())
                    try:
                        raw = self._update(raw, sites, first, max(last, first + 80 * HOUR), now)
                    except (OSError, ValueError):
                        self.last_warning = "气象缓存写入失败，保留上次有效数据"
                    hours = build()

            version = hashlib.sha256(json.dumps([raw.get("generated_at_utc"), hours],
                                                sort_keys=True).encode()).hexdigest()
            rows = []
            for site in sites:
                selected = [r for r in hours[site.id]
                            if parse_utc(r["start_utc"]) < end and parse_utc(r["end_utc"]) > start]
                count = sum(r["gust"] is not None and r["rain"] is not None for r in selected)
                rows.append(dict(id=site.id, name=site.name, code=site.code,
                                 records=selected, complete_hours=count))
            summary = dict(version=version, generated_at_utc=raw.get("generated_at_utc"),
                           start_utc=format_utc(start), end_utc=format_utc(end),
                           warning=self.last_warning, stations=rows)
            return summary, hours
