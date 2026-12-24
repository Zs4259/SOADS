"""Make-before-break on a graph of RF intervals, with one continuous run per day.

A selected path carries one unit of traffic. Its successor listens before the
handoff but never contributes payload or a second copy of the coverage time.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import groupby
from math import ceil
from time import monotonic

from ortools.sat.python import cp_model


@dataclass(eq=False)
class Leg:
    key: tuple
    aid: str
    band: str
    lo: int
    hi: int
    used: object
    start: object
    end: object
    first: object
    last: object
    depth: object
    incoming: list = field(default_factory=list)
    outgoing: list = field(default_factory=list)


def runs(times):
    for _, group in groupby(enumerate(sorted(times)), lambda x: x[1] - x[0]):
        values = [t for _, t in group]
        yield values[0], values[-1] + 1


class RelayIntervals:
    complete_times = False
    projections = 0
    cuts = 0

    def __init__(self, owner, step, floor, switch_seconds, band_weights, max_guard):
        self.step, self.switch_seconds, self.band_weights = step, switch_seconds, band_weights
        self.windows, self.receivers, self.bounds, self.upper_by_day = {}, {}, {}, {}
        self.legs, self.edges, self.continuations = defaultdict(list), [], []
        self.resources = defaultdict(list)
        self.settings = owner.relay
        self.overlap = ceil(self.settings["overlap_s"] / step)
        self.limit = self.settings["max_per_link"]
        self.max_guard = max_guard
        self.dwell = max(1, ceil(owner.min_station_dwell_s / step))
        self.context = owner.relay_context
        p, m = owner.prepared, owner.model
        owner.worst = m.new_constant(1000)
        if owner.fairness_enabled:
            owner.fairness = m.new_int_var(0, 1000, "fairness")
        availability = defaultdict(lambda: defaultdict(list))
        for sid, aid, band, t in p.options:
            availability[sid, p.minute_day[t]][aid, band].append(t)
        first = 0
        for day in p.days:
            stop = first + p.day_minutes[day]
            self.bounds[day] = first, stop
            for sat in p.satellites:
                self._day(owner, sat, day, floor, availability[sat.id, day])
            first = stop
        for before, after in zip(p.days, p.days[1:]):
            self._midnight(owner, before, after)
        for items in self.resources.values():
            m.add_no_overlap([item[-1] for item in items])
        # All active nodes have positive length, so paths cannot contain
        # cycles. A switch contributes one additional receiver acquisition.
        owner.start_expr = len(self.windows) - sum(self.continuations)
        owner.antenna_assignment_expr = 3 * owner.start_expr + sum(e[2] for e in self.edges)

    def _day(self, owner, sat, day, floor, available):
        p, m, step = owner.prepared, owner.model, self.step
        sid, key = sat.id, (sat.id, day)
        first, stop = self.bounds[day]
        target = owner.daily_requirements.get(key, max(floor, sat.daily_min_link_s))
        high = owner.high_elevation_requirements.get(key, sat.high_elevation_min_duration_s or 0)
        minimum = max(self.dwell, ceil(max(target, high, owner.min_link_duration_s) / step))
        owner.demand[key], owner.high_demand[key] = target, high
        owner.continuity_required_days.add(key)
        owner.continuity_constrained_days.add(key)
        if stop - first < minimum:
            m.add(False)
            minimum = stop - first
        start = m.new_int_var(first, stop - minimum, "")
        end = m.new_int_var(first + minimum, stop, "")
        self.windows[key] = (start, end)
        duration = m.new_int_var(minimum, stop - first, "")
        m.add(duration == end - start)
        owner.coverage[key] = duration * step
        owner.coverage_expr += owner.coverage[key]
        owner.gap[key] = 0
        opportunity = p.mode_opportunity.get(key, 0)
        if owner.fairness is not None and opportunity:
            m.add(owner.fairness * opportunity <= duration * 1000)

        # Trim disconnected components shorter than the required contact.
        components = [(a, b) for a, b in runs({t for ts in available.values() for t in ts})
                      if b - a >= minimum]
        if not components:
            m.add(False)
            return
        m.add(start >= components[0][0])
        m.add(end <= components[-1][1])
        m.add(duration <= max(b-a for a, b in components))
        legs = self.legs[key]
        by_dish = defaultdict(list)
        for (aid, band), times in sorted(available.items()):
            for lo, hi in runs(times):
                if hi - lo < self.dwell or not any(a <= lo < b for a, b in components):
                    continue
                leg = Leg(key, aid, band, lo, hi, m.new_bool_var(""),
                          m.new_int_var(lo, hi, ""), m.new_int_var(lo, hi, ""),
                          m.new_bool_var(""), m.new_bool_var(""), m.new_int_var(0, self.limit, ""))
                legs.append(leg)
                by_dish[aid].append(leg)
                m.add(leg.end >= leg.start + self.dwell).only_enforce_if(leg.used)
                m.add(leg.start == lo).only_enforce_if(leg.used.Not())
                m.add(leg.end == lo).only_enforce_if(leg.used.Not())
                m.add(leg.start == start).only_enforce_if(leg.first)
                m.add(leg.end == end).only_enforce_if(leg.last)
                m.add(leg.depth == 0).only_enforce_if(leg.first)
                for var in (leg.start, leg.end):
                    self.receivers[len(self.receivers)] = var
        changes = []
        # A directed arc encodes a whole range of possible switch minutes.
        # The paths share nodes instead of enumerating their Cartesian product.
        for left in legs:
            for right in legs:
                if not self.limit or left.aid == right.aid or left.band != right.band:
                    continue
                # Forward RF frontiers eliminate symmetric, non-extending
                # swaps in fast mode. Always admit arcs of a saved parent.
                if (owner.optimizer_mode == "fast" and (right.hi <= left.hi or right.lo <= left.lo)
                        and not (self.context and (left.aid, left.band) in self.context["runs"].get(key, {})
                                 and (right.aid, right.band) in self.context["runs"].get(key, {}))):
                    continue
                early = max(left.lo + max(self.dwell, self.overlap), right.lo + self.overlap)
                late = min(left.hi, right.hi - self.dwell)
                if early > late:
                    continue
                arc = m.new_bool_var("")
                m.add(left.end == right.start).only_enforce_if(arc)
                m.add(left.end >= left.start + self.overlap).only_enforce_if(arc)
                m.add(right.depth == left.depth + 1).only_enforce_if(arc)
                left.outgoing.append(arc)
                right.incoming.append(arc)
                self.edges.append((left, right, arc))
                if p.antenna_by_id[left.aid].station_id != p.antenna_by_id[right.aid].station_id:
                    changes.append(arc)
        for leg in legs:
            m.add(leg.first + sum(leg.incoming) == leg.used)
            m.add(leg.last + sum(leg.outgoing) == leg.used)
            # The RF table already accounts for acquisition and release.
            m.add(leg.start >= leg.lo + self.overlap).only_enforce_if([leg.used, leg.first.Not()])
            # No standby before this satellite's continuous daily contact.
            m.add(leg.start >= start + self.overlap).only_enforce_if([leg.used, leg.first.Not()])
        for band, count in (("Ka", 2), ("S", 1)):
            m.add(sum(x.first for x in legs if x.band == band) == count)
            m.add(sum(x.last for x in legs if x.band == band) == count)
        if owner.max_station_switches_per_satellite_day is not None:
            m.add(sum(changes) <= owner.max_station_switches_per_satellite_day)
        if not owner.allow_cross_station:
            flags = defaultdict(list)
            for leg in legs:
                flags[p.antenna_by_id[leg.aid].station_id].append(leg.used)
            sites = []
            for group in flags.values():
                active = m.new_bool_var("")
                m.add_max_equality(active, group)
                sites.append(active)
            m.add(sum(sites) == 1)

        for aid, group in by_dish.items():
            # Each band can visit a dish only once per day. Both bands of a
            # dual receiver can follow the same target under one reservation.
            for band in ("Ka", "S"):
                m.add_at_most_one([x.used for x in group if x.band == band])
            ant = p.antenna_by_id[aid]
            used = m.new_bool_var("")
            m.add_max_equality(used, [x.used for x in group])
            a, b = m.new_int_var(first, stop, ""), m.new_int_var(first, stop, "")
            m.add_min_equality(a, [x.start - self.overlap*(x.used-x.first)
                                   + (stop-x.lo)*(1-x.used) for x in group])
            m.add_max_equality(b, [x.end - (x.lo-first)*(1-x.used) for x in group])
            pad = self.max_guard(ant) * step + sat.link_teardown_s
            length = m.new_int_var(0, (stop-first)*step + pad + sat.link_setup_s, "")
            block = m.new_optional_interval_var(a*step - sat.link_setup_s, length,
                                                b*step + pad, used, "")
            self.resources[aid, day].append((sid, a, b, used, block))
        if high:
            self._high(owner, sat, key, high)
        if self.context:
            self._pin(owner, key, sat)

    def _high(self, owner, sat, key, high):
        p, m = owner.prepared, owner.model
        start, end = self.windows[key]
        legs = self.legs[key]
        threshold = owner.high_elevation_threshold(sat, key[1])
        # Only high-demand satellites require this additional check. Split
        # by the exact RF windows and low-elevation sets. Count the union of
        # minutes where no selected payload leg is below the threshold.
        def signature(t):
            eligible, low = [], []
            for x in legs:
                if x.lo <= t < x.hi:
                    if p.options[sat.id, x.aid, x.band, t].elevation_deg >= threshold:
                        eligible.append(x.band)
                    else:
                        low.append(x)
            if eligible.count("Ka") < 2 or "S" not in eligible:
                return None
            return tuple(low)
        terms = []
        for below, group in groupby(range(*self.bounds[key[1]]), signature):
            if below is None:
                continue
            times = list(group)
            # In a uniformly high block a single intersection is exact.
            lo, hi = times[0], times[-1] + 1
            if not below:
                a, b = m.new_int_var(lo, hi, ""), m.new_int_var(lo, hi, "")
                on = m.new_bool_var("")
                m.add(a >= start).only_enforce_if(on)
                m.add(b <= end).only_enforce_if(on)
                m.add(a == b).only_enforce_if(on.Not())
                m.add(a <= b)
                terms.append(b-a)
                continue
            for t in times:
                ok = m.new_bool_var("")
                m.add(start <= t).only_enforce_if(ok)
                m.add(end > t).only_enforce_if(ok)
                for x in below:
                    before = m.new_bool_var("")
                    m.add(x.end <= t).only_enforce_if([ok, x.used, before])
                    m.add(x.start > t).only_enforce_if([ok, x.used, before.Not()])
                terms.append(ok)
        owner.high_coverage[key] = sum(terms) * self.step
        owner.high_gap[key] = 0
        m.add(owner.high_coverage[key] >= high)

    def _pin(self, owner, key, sat):
        """Reserve every already started acquisition, including in-flight MBB."""
        m = owner.model
        cutoff = self.context["cut"]
        locked = sat.id in self.context["locked"]
        limit = self.bounds[key[1]][1] if locked else cutoff
        old = self.context["runs"].get(key, {})
        setup = ceil(sat.link_setup_s / self.step)
        first = min((a for a, _ in old.values()), default=None)
        needed = set()
        for lane, (a, b) in old.items():
            if a - setup - (self.overlap if a != first else 0) < limit:
                needed.add(lane)
        for x in self.legs[key]:
            lane = (x.aid, x.band)
            a, b = old.get(lane, (-1, -1))
            if lane in needed and x.lo <= a < x.hi:
                needed.remove(lane)
                m.add(x.used == 1)
                m.add(x.start == a)
                if locked or b <= cutoff:
                    m.add(x.end == b)
                else:
                    m.add(x.end >= cutoff)
            elif locked:
                m.add(x.used == 0)
            else:
                m.add(x.start - self.overlap*(1-x.first) >= cutoff + setup).only_enforce_if(x.used)
        if needed:
            m.add(False)
        # Simultaneous Ka receivers are interchangeable for quality, but
        # the source of an acquisition already in progress is immutable.
        for old_aid, new_aid, band, at in self.context.get("pinned_edges", {}).get(key, ()):
            matches = []
            for left, right, arc in self.edges:
                if (left.key == key and left.band == band and left.aid == old_aid
                        and right.aid == new_aid and left.lo < at <= left.hi
                        and right.lo <= at < right.hi):
                    m.add(left.end == at).only_enforce_if(arc)
                    matches.append(arc)
            m.add(sum(matches) == 1)

    def _midnight(self, owner, before, after):
        p, m = owner.prepared, owner.model
        for sat in p.satellites:
            left, right = (sat.id, before), (sat.id, after)
            gap = self.windows[right][0] - self.windows[left][1]
            join = m.new_bool_var("")
            m.add(gap == 0).only_enforce_if(join)
            m.add(gap*self.step >= max(self.step, sat.link_setup_s + sat.link_teardown_s)).only_enforce_if(join.Not())
            self.continuations.append(join)
            for x in self.legs[left]:
                same = [y.first for y in self.legs[right] if (x.aid, x.band) == (y.aid, y.band)]
                m.add(x.last <= sum(same)).only_enforce_if(join)
        for aid, ant in p.antenna_by_id.items():
            for s, _, b, u, _ in self.resources.get((aid, before), ()):
                for t, a, _, v, _ in self.resources.get((aid, after), ()):
                    if s != t:
                        overhead = p.satellite_by_id[s].link_teardown_s + p.satellite_by_id[t].link_setup_s
                        guard = overhead + self.max_guard(ant) * self.step
                        m.add((a-b)*self.step >= guard).only_enforce_if([u, v])

    def hint_fixed(self, owner, fixed, solver):
        for key, pair in self.windows.items():
            a, b = (solver.value(v) for v in fixed.windows[key])
            owner.model.add_hint(pair[0], a)
            owner.model.add_hint(pair[1], b)
            for leg in self.legs[key]:
                flag = fixed.receivers.get((key, leg.aid, leg.band))
                chosen = int(leg.lo <= a and leg.hi >= b and flag is not None and solver.value(flag))
                for v in (leg.used, leg.first, leg.last):
                    owner.model.add_hint(v, chosen)
                owner.model.add_hint(leg.start, a if chosen else leg.lo)
                owner.model.add_hint(leg.end, b if chosen else leg.lo)

    def optimize(self, owner, solver, seconds):
        p = owner.prepared
        deadline = monotonic() + seconds
        while True:
            solver.parameters.max_time_in_seconds = max(.001, deadline-monotonic())
            status = solver.solve(owner.model)
            if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
                return status
            occupied = defaultdict(list)
            for (aid, day), items in self.resources.items():
                for sid, a, b, use, _ in items:
                    if solver.value(use):
                        occupied[aid].append((solver.value(a), solver.value(b), sid, a, b, use))
            count = self.cuts
            for aid, rows in occupied.items():
                rows.sort(key=lambda item: item[0])
                ant = p.antenna_by_id[aid]
                for l, r in zip(rows, rows[1:]):
                    s, t = l[2], r[2]
                    if s == t:
                        continue
                    b, a = l[1], r[0]
                    cost = (p.satellite_by_id[s].link_teardown_s + p.satellite_by_id[t].link_setup_s
                            + self.switch_seconds(ant, p.angles[s, ant.station_id][b],
                                                  p.angles[t, ant.station_id][a]))
                    if (a-b)*self.step < cost:
                        owner.model.add_forbidden_assignments([l[5], r[5], l[4], r[3]], [(1,1,b,a)])
                        self.cuts += 1
            if count == self.cuts:
                return status
            if monotonic() >= deadline:
                return cp_model.UNKNOWN

    def add_scores(self, owner, incumbent, deadline):
        # Project onto feasible contact edges and handoff times from the
        # duration stage. Prefix sums keep the exact minute quality and rate.
        self.projections = 1
        p, m = owner.prepared, owner.model
        for key, legs in self.legs.items():
            sid = key[0]
            start, end = (incumbent.value(v) for v in self.windows[key])
            points = {start, end}
            if owner.epsilon_slack:
                for trim in (1, owner.epsilon_slack//2, owner.epsilon_slack):
                    points.update((start+trim, end-trim))
            for x in legs:
                if incumbent.value(x.used):
                    points.update((incumbent.value(x.start), incumbent.value(x.end)))
            ka, s = self.band_weights(p.satellite_by_id[sid])
            for x in legs:
                values = sorted({x.lo} | {v for v in points if x.lo <= v <= x.hi})
                if len(values) < 2:
                    m.add(x.used == 0)
                    continue
                weight = ka if x.band == "Ka" else s
                q = data = 0
                rows = [(x.lo, 0, 0)]
                for a, b in zip(values, values[1:]):
                    for t in range(a, b):
                        opt = p.options[sid, x.aid, x.band, t]
                        q += round(opt.optimization_quality * 1000 * weight)
                        data += round(opt.rate_mbps * self.step / 8)
                    rows.append((b, q, data))
                for var, sign in ((x.start, -1), (x.end, 1)):
                    quality = m.new_int_var(0, q, "")
                    volume = m.new_int_var(0, data, "")
                    m.add_allowed_assignments([var, quality, volume], rows)
                    owner.quality_expr += sign * quality
                    owner.data_expr += sign * volume

    def selections(self, solver):
        for (sid, day), legs in self.legs.items():
            for x in legs:
                if solver.value(x.used):
                    for t in range(solver.value(x.start), solver.value(x.end)):
                        yield sid, x.aid, x.band, t

    def events(self, owner, solver):
        def at(seconds):
            return (owner.start + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
        p = owner.prepared
        result = []
        for left, right, arc in self.edges:
            if not solver.value(arc):
                continue
            sat = p.satellite_by_id[left.key[0]]
            old, new = p.antenna_by_id[left.aid], p.antenna_by_id[right.aid]
            switch = solver.value(left.end) * self.step
            ready = switch - self.overlap*self.step
            result.append(dict(satellite_id=sat.id, satellite_code=sat.code, band=left.band,
                               from_antenna_id=old.id, to_antenna_id=new.id,
                               from_code=old.code, to_code=new.code,
                               from_station_id=old.station_id, to_station_id=new.station_id,
                               setup_utc=at(ready-sat.link_setup_s), ready_utc=at(ready),
                               switch_utc=at(switch), release_utc=at(switch+sat.link_teardown_s),
                               overlap_s=self.overlap*self.step))
        return sorted(result, key=lambda x: x["switch_utc"])
