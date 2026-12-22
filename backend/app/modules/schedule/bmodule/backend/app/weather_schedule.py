"""Weather-aware, uninterrupted service paths shared by CP-SAT and NSGA."""
from __future__ import annotations

import math
import os
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from itertools import combinations, islice, product

from .orbit_api import _geodetic_to_ecef, _local_angles_deg
from .schedule_engine import (
    Candidate, CandidateGeneration, _band_slots, _candidate_assignments,
    _iso, _parse_utc, _task_overlap_reason,
)
from .weather_physics import ka_link, wind_blocks

LABELS = {
    "wind_missing": "阵风缺测", "hold": "阵风未降至恢复阈值",
    "stow": "大风收拢", "restore": "安全确认与恢复",
    "rain_missing": "降雨缺测", "ka_out": "Ka 余量或速率不足", "ka_slow": "Ka 降速",
}
MAX_CANDIDATES = 144
BEAM = 8


def _overlap(intervals, start, end):
    return any(a < end and b > start for a, b in intervals)


def _spread(items, limit):
    if len(items) <= limit:
        return items
    return [items[round(i*(len(items)-1)/(limit-1))] for i in range(limit)]


@dataclass(frozen=True)
class Choice:
    slots: tuple[int, ...]
    devices: frozenset
    stations: frozenset


@dataclass
class Route:
    legs: tuple
    stations: frozenset
    switches: int
    megabits: float
    released: dict


EMPTY = Route((), frozenset(), 0, 0, {})


def _menu(slots, rates, task):
    """Keep alternatives across stations, including mixed-site Ka and S."""
    def options(band, count):
        keys = sorted((i for i in rates if slots[i].band == band), key=lambda i: -rates[i])
        return list(islice(combinations(keys, count), 128))

    choices = []
    for ka, s in product(options("Ka", task.required_ka_count), options("S", task.required_s_count)):
        keys = tuple(sorted(ka+s))
        choices.append(Choice(keys, frozenset(slots[i].antenna_id for i in keys),
                              frozenset(slots[i].station_id for i in keys)))
    choices.sort(key=lambda x: (-sum(rates[i] for i in x.slots), len(x.stations), len(x.devices)))
    unique = {}
    for c in choices:
        unique.setdefault(c.stations, c)
    return list(dict.fromkeys([*list(unique.values())[:10], *choices[:4]]))


def _advance(routes, a, b, rates, menu, ready, buffers):
    # Retain both high-throughput and low-handover paths. Re-using the same
    # physical antenna across an adjacent band change does not require setup.
    paths = {}
    for path in routes:
        previous = path.legs[-1][0] if path.legs else None
        options = menu
        if previous and previous not in menu and all(i in rates for i in previous.slots):
            options = [previous, *menu]
        for choice in options:
            incoming = choice.devices - previous.devices if previous else choice.devices
            if any(k not in ready or path.released.get(k, -math.inf) + buffers[k] > a
                   for k in incoming):
                continue
            count = path.switches + int(bool(previous and previous.stations != choice.stations))
            volume = sum(rates[i] for i in choice.slots) * (b-a)
            released = path.released
            if previous == choice:
                _, start, _, data = path.legs[-1]
                legs = path.legs[:-1] + ((choice, start, b, data + volume),)
            else:
                if previous:
                    released = {**released, **{k: a for k in previous.devices-choice.devices}}
                legs = path.legs + ((choice, a, b, volume),)
            new = Route(legs, path.stations | choice.stations, count,
                        path.megabits + volume, released)
            key = (choice, count)
            other = paths.get(key)
            if not other or (-new.megabits, len(new.stations), len(legs)) < (
                    -other.megabits, len(other.stations), len(other.legs)):
                paths[key] = new
    fast = sorted(paths.values(), key=lambda x: (-x.megabits, x.switches, len(x.stations), len(x.legs)))
    stable = sorted(fast, key=lambda x: (x.switches, len(x.stations), len(x.legs)))
    result = []
    seen = set()
    for pair in zip(fast, stable):
        for route in pair:
            if id(route) not in seen:
                result.append(route)
                seen.add(id(route))
                if len(result) == BEAM:
                    return result
    return result


class WeatherPlanner:
    def __init__(self, scene, planning, resources, hours):
        self.scene = scene
        self.start = _parse_utc(scene["start_utc"])
        self.end = _parse_utc(scene["end_utc"])
        self.seconds = self.offset(scene["end_utc"])
        self.step = int(scene["step_s"])
        self.satellites = {s.id: s for s in planning.satellites if s.enabled}
        self.antennas = {a.id: a for a in resources.antennas if a.enabled}
        self.stations = {s.id: s for s in resources.stations if s.enabled}
        self.buffers = {k: math.ceil(a.prep_time_s + a.settle_time_s)
                        for k, a in self.antennas.items()}
        self.blocks = []
        self.samples = {}
        self.runs = {}
        self.stop = {}
        self.weather_pending = set()
        self.tracks = {t["satellite_id"]: t["points"] for t in scene["tracks"]}
        try:
            self.height = float(os.getenv("SATMODB_RAIN_HEIGHT_KM", "5"))
        except ValueError as exc:
            raise RuntimeError("SATMODB_RAIN_HEIGHT_KM 必须填写数字") from exc
        if not 0 < self.height <= 20:
            raise RuntimeError("雨层顶高应在 0 至 20 km 之间")
        self.rows = {k: [(self.offset(r["start_utc"]), self.offset(r["end_utc"]), r)
                         for r in records] for k, records in hours.items()}
        for k, antenna in self.antennas.items():
            station = self.stations.get(antenna.station_id)
            if not station:
                continue
            rows = hours.get(station.id, [])
            held = wind_blocks(antenna, rows, self.start) if rows else [
                (-self.buffers[k], self.seconds, "wind_missing")]
            self.stop[k] = [(a, b) for a, b, _ in held] + [
                (self.offset(p.start_utc), self.offset(p.end_utc))
                for p in station.outage_intervals + antenna.unavailable_intervals]
            for a, b, kind in held:
                self.block(k, a, b, kind)
        self.pool = {t.id: self.generate(t) for t in planning.tasks if t.enabled}

    def offset(self, stamp):
        return int((_parse_utc(stamp) - self.start).total_seconds())

    def stamp(self, seconds):
        return _iso(self.start + timedelta(seconds=seconds))

    def block(self, key, a, b, kind, sat=None, rate=None):
        a, b = max(0, a), min(self.seconds, b)
        if b <= a:
            return
        attrs = dict(antenna_id=key, satellite_id=sat, kind=kind, rate_mbps=rate)
        if self.blocks and self.blocks[-1]["end_utc"] == self.stamp(a) and all(
                self.blocks[-1][k] == v for k, v in attrs.items()):
            self.blocks[-1]["end_utc"] = self.stamp(b)
        else:
            self.blocks.append(dict(**attrs, start_utc=self.stamp(a), end_utc=self.stamp(b),
                                    label=LABELS[kind]))

    def profile(self, sat, slot):
        """Intersect visibility, maintenance, wind and rain on exact boundaries."""
        key = (sat, slot.antenna_id, slot.band)
        if key in self.runs:
            return self.runs[key]
        device = self.antennas[slot.antenna_id]
        site = self.stations[slot.station_id]
        ecef, geo = _geodetic_to_ecef(site.lat_deg, site.lon_deg, site.altitude_m)
        points = self.tracks[sat]
        blocked = self.stop[device.id]
        cuts = {x for interval in blocked for x in interval}
        runs = self.runs[key] = []
        samples = self.samples[key] = []
        for begin, finish in slot.intervals:
            for left, right, row in self.rows.get(site.id, []):
                lo, hi = max(0, begin, left), min(self.seconds, finish, right)
                if hi <= lo:
                    continue
                events = {lo, hi, *(x for x in cuts if lo < x < hi)}
                if slot.band == "Ka":
                    events.update(range((lo//self.step + 1)*self.step, hi, self.step))
                boundaries = sorted(events)
                for a, b in zip(boundaries, boundaries[1:]):
                    if _overlap(blocked, a, b):
                        continue
                    rate, loss, margin, elevation = slot.rate_mbps, None, None, None
                    if slot.band == "Ka":
                        elevation = _local_angles_deg(points[a//self.step], ecef, geo)[0]
                        rate, loss, margin = ka_link(device.ka, row["rain"], elevation,
                                                     site.altitude_m, self.height)
                        if rate <= 0:
                            kind = "rain_missing" if row["rain"] is None else "ka_out"
                            self.block(device.id, a, b, kind, sat, 0)
                            continue
                        if rate < min(device.ka.max_data_rate_mbps, slot.rate_mbps):
                            self.block(device.id, a, b, "ka_slow", sat, rate)
                    samples.append((a, b, rate, row, loss, margin, elevation))
                    if runs and runs[-1][1:] == (a, rate):
                        a = runs.pop()[0]
                    runs.append((a, b, rate))
        return runs

    def generate(self, task):
        if task.satellite_id not in self.satellites:
            return CandidateGeneration(reason="目标卫星未启用或不存在")
        reason = _task_overlap_reason(task, self.start, self.end)
        if reason:
            return CandidateGeneration(reason=reason)
        lo = max(0, self.offset(task.earliest_start_utc))
        hi = min(self.seconds, self.offset(task.latest_end_utc))
        duration = int(task.min_service_duration_s)
        slots = [s for s in _band_slots(self.scene, task, self.antennas, self.stations)
                 if s.station_id in self.stations and
                 ((s.band == "Ka" and task.required_ka_count) or
                  (s.band == "S" and task.required_s_count))]
        longest = self.longest_geometry(slots, lo, hi, task)
        if longest < duration:
            reason = (f"扣除停机后，Ka/S 同时可用的最长几何窗口为 {longest//60} 分 {longest%60} 秒，"
                      f"需连续 {duration//60} 分 {duration%60} 秒")
            return CandidateGeneration(reason=reason)
        runs = [self.profile(task.satellite_id, slot) for slot in slots]
        devices = {s.antenna_id for s in slots}
        # Handover opportunities include all reliability and rate boundaries,
        # the first setup-ready instant after a shutdown, and quarter splits.
        events = {lo, hi}
        for series in runs:
            events.update(x for a, b, _ in series for x in (a, b) if lo < x < hi)
        for key in devices:
            events.update(b + self.buffers[key] for _, b in self.stop[key]
                          if lo < b + self.buffers[key] < hi)
        times = sorted(events)
        spans = []
        for a in times[:-1]:
            rates = {i: rate for i, series in enumerate(runs)
                     for left, right, rate in series if left <= a < right}
            ready = {k for k in devices if not _overlap(self.stop[k], a-self.buffers[k], a)}
            spans.append((rates, _menu(slots, rates, task), ready))
        starts = set(range(lo, hi-duration+1, 300))
        starts.update(x for t in events for x in (t, t-duration) if lo <= x <= hi-duration)
        pool = []
        for start in sorted(starts):
            end = start+duration
            cuts = sorted({start, end, *(start+duration*i//4 for i in (1, 2, 3)),
                           *(t for t in times if start < t < end)})
            routes = [EMPTY]
            for a, b in zip(cuts, cuts[1:]):
                rates, menu, ready = spans[bisect_right(times, a)-1]
                routes = _advance(routes, a, b, rates, menu, ready, self.buffers)
                if not routes:
                    break
            for route in routes:
                pool.append(self.candidate(task, route, slots, start, end))

        if not pool:
            flags = {b["kind"] for b in self.blocks if b["antenna_id"] in devices
                     and b["satellite_id"] in (None, task.satellite_id)
                     and self.offset(b["start_utc"]) < hi and self.offset(b["end_utc"]) > lo}
            causes = "、".join(LABELS[k] for k in LABELS if k in flags and k != "ka_slow")
            self.weather_pending.add(task.id)
            return CandidateGeneration(reason=f"未找到连续可行路径（{causes or '准备时间或换站衔接受限'}）")
        if len(pool) > MAX_CANDIDATES:
            # Keep temporal diversity for conflicts plus both sides of the
            # volume vs handover trade-off. This is a bounded search.
            fast = sorted(pool, key=lambda c: (-c.data_gb, c.switch_count, len(c.station_ids)))
            stable = sorted(pool, key=lambda c: (c.switch_count, len(c.station_ids), -c.data_gb))
            best = {}
            for candidate in fast:
                best.setdefault(candidate.window_start_s, candidate)
            keep = fast[:24] + stable[:24] + _spread(list(best.values()), 48) + _spread(pool, 48)
            pool = list({id(c): c for c in keep}.values())
        return CandidateGeneration(candidates=pool)

    @staticmethod
    def longest_geometry(slots, lo, hi, task):
        events = {lo, hi}
        events.update(x for s in slots for pair in s.intervals for x in pair if lo < x < hi)
        times = sorted(events)
        maximum = length = 0
        for a, b in zip(times, times[1:]):
            available = [s.band for s in slots if any(x <= a < y for x, y in s.intervals)]
            if available.count("Ka") >= task.required_ka_count and available.count("S") >= task.required_s_count:
                length += b-a
                maximum = max(maximum, length)
            else:
                length = 0
        return maximum

    def candidate(self, task, route, slots, start, end):
        occupancy = defaultdict(list)
        segments = []
        used = set()
        for choice, a, b, megabits in route.legs:
            used.update(choice.slots)
            assignments = _candidate_assignments([slots[i] for i in choice.slots], self.antennas)
            segments.append(dict(assignments=assignments, duration_s=b-a, rate_mbps=megabits/(b-a)))
            for k in choice.devices:
                periods = occupancy[k]
                if periods and periods[-1][1] == a:
                    periods[-1] = (periods[-1][0], b)
                else:
                    periods.append((a-self.buffers[k], b))
        return Candidate(
            task=task, antenna_ids=sorted(occupancy), station_ids=sorted(route.stations),
            assignments=_candidate_assignments([slots[i] for i in used], self.antennas),
            rate_mbps=route.megabits/(end-start), duration_s=end-start,
            data_gb=min(task.data_volume_gb, route.megabits/8000),
            window_start_s=start, window_end_s=end, segments=segments,
            switch_count=route.switches,
            usage=[(k, a, b) for k, periods in occupancy.items() for a, b in periods],
        )

    def attach(self, plan, summary, epsilon):
        plan.update(mode="weather", weather_applied=True, epsilon=epsilon)
        plan["weather"] = {k: v for k, v in summary.items() if k != "stations"}
        plan["weather"].update(blocks=self.blocks, rain_height_km=self.height)
        incomplete = any(s["complete_hours"] < len(s["records"]) for s in summary["stations"])
        plan["weather_note"] = ("已应用阵风保护和 Ka 雨衰约束。" +
                                ("缺测时段已按频段限制使用。" if incomplete else ""))
        plan["assumptions"].update(weather="gust interlocks + P.838-3 uniform rain layer",
                                   mid_task_switch="multiple continuous handovers, bounded search",
                                   station_switch_penalty="station-set changes counted per transition")
        for item in list(plan["errors"]):
            if item["task_id"] in self.weather_pending:
                plan["errors"].remove(item)
                plan["pending"].append(item)
        plan["metrics"]["error_tasks"] = len(plan["errors"])
        plan["metrics"]["valid_tasks"] = plan["metrics"]["total_enabled_tasks"] - len(plan["errors"])
        for item in plan["assigned"]:
            for leg in item["segments"]:
                lo, hi = self.offset(leg["start_utc"]), self.offset(leg["end_utc"])
                for assignment in leg["assignments"]:
                    assignment["conditions"] = []
                    for band in assignment["bands"]:
                        key = item["satellite_id"], assignment["antenna_id"], band
                        assignment["conditions"].extend(self.conditions(key, lo, hi))

    def conditions(self, key, lo, hi):
        grouped = []
        for a, b, rate, row, loss, margin, elevation in self.samples[key]:
            a, b = max(a, lo), min(b, hi)
            if a >= b:
                continue
            if grouped and grouped[-1]["rate_mbps"] == rate and grouped[-1]["hour"] == row["start_utc"]:
                current = grouped[-1]
                current["end_utc"] = self.stamp(b)
                if loss is not None:
                    current["loss_db"] = max(current["loss_db"], round(loss, 3))
                    current["margin_db"] = min(current["margin_db"], round(margin, 3))
                    current["elevation_deg"] = min(current["elevation_deg"], round(elevation, 2))
            else:
                grouped.append(dict(band=key[2], start_utc=self.stamp(a), end_utc=self.stamp(b),
                                    hour=row["start_utc"], gust=row["gust"], rain=row["rain"],
                                    rate_mbps=rate, loss_db=round(loss, 3) if loss is not None else None,
                                    margin_db=round(margin, 3) if margin is not None else None,
                                    elevation_deg=round(elevation, 2) if elevation is not None else None))
        return grouped
