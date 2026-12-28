"""Make-before-break on a graph of RF intervals, with one continuous run per day.

A selected path carries one unit of traffic. Its successor listens before the
handoff but never contributes payload or a second copy of the coverage time.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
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
    standby: int = 0
    dwell: int = 1
    incoming: list = field(default_factory=list)
    outgoing: list = field(default_factory=list)


def runs(times):
    for _, group in groupby(enumerate(sorted(times)), lambda x: x[1] - x[0]):
        values = [t for _, t in group]
        yield values[0], values[-1] + 1


def switch_window(left_lo, left_hi, right_lo, right_hi, dwell, overlap):
    """Bounds for the payload switch. RF availability already includes terminal times."""
    return (max(left_lo + max(dwell, overlap), right_lo + overlap),
            min(left_hi, right_hi - dwell))


def relay_event(p, start, sid, old_aid, new_aid, band, switch, overlap):
    def at(seconds):
        return (start + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
    sat = p.satellite_by_id[sid]
    old, new = p.antenna_by_id[old_aid], p.antenna_by_id[new_aid]
    ready = switch - overlap
    return dict(satellite_id=sat.id, satellite_code=sat.code, band=band,
                from_antenna_id=old.id, to_antenna_id=new.id,
                from_code=old.code, to_code=new.code,
                from_station_id=old.station_id, to_station_id=new.station_id,
                setup_utc=at(ready-sat.link_setup_s), ready_utc=at(ready),
                switch_utc=at(switch), release_utc=at(switch+sat.link_teardown_s),
                overlap_s=overlap)


class RelayIntervals:
    complete_times = False
    projections = 0
    cuts = 0

    def __init__(self, owner, step, floor, switch_seconds, band_weights, max_guard):
        self.step, self.switch_seconds, self.band_weights = step, switch_seconds, band_weights
        self.windows, self.receivers, self.bounds, self.upper_by_day = {}, {}, {}, {}
        self.legs, self.edges, self.continuations = defaultdict(list), [], []
        self.resources = defaultdict(list)
        self.turn_bounds = {}
        self.settings = owner.relay
        self.partial = owner.best_effort
        # Multi-day recovery reserves a safe turn envelope up front. An
        # exact single-day search can refine a lower bound with lazy cuts.
        self.refine_turns = self.partial and (bool(owner.relay_context) or len(owner.prepared.days)==1)
        self.active, self.durations = {}, {}
        self.overlap = ceil(self.settings["overlap_s"] / step)
        self.limit = self.settings["max_per_link"]
        self.max_guard = max_guard
        self.dwell = max(1, ceil(owner.min_station_dwell_s / step))
        self.context = owner.relay_context
        self.pinned_overlap = {(e["satellite_id"],e["to_antenna_id"],e["band"],
                                int((datetime.fromisoformat(e["switch_utc"])-owner.start).total_seconds()//step)):
                               ceil(e["overlap_s"]/step) for e in (self.context or {}).get("pinned_events",())}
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
        owner.start_expr = sum(self.active.values()) - sum(self.continuations)
        self.transitions = sum(e[2] for e in self.edges)
        owner.antenna_assignment_expr = 3 * owner.start_expr + sum(e[2] for e in self.edges)

    def _day(self, owner, sat, day, floor, available):
        p, m, step = owner.prepared, owner.model, self.step
        sid, key = sat.id, (sat.id, day)
        first, stop = self.bounds[day]
        target = owner.daily_requirements.get(key, max(floor, sat.daily_min_link_s))
        high = owner.high_elevation_requirements.get(key, sat.high_elevation_min_duration_s or 0)
        active = m.new_bool_var("") if self.partial else 1
        self.active[key] = active
        ctx = self.context or {}
        locked = sid in ctx.get("locked",())
        cut = ctx.get("cut",0)
        old = ctx.get("runs",{}).get(key,{})
        frozen = ctx.get("pinned_edges",{}).get(key,())
        # A sudden outage on one active receiver ends the entire three-link
        # contact. Its companions cannot stay scheduled just to finish dwell.
        interrupted = self.partial and any(
            a < cut < b and (sid,aid,band,cut) not in p.options
            for (aid,band),(a,b) in old.items())
        initial = min((a for a,b in old.values()),default=None)
        started = initial is not None and (locked or initial-ceil(sat.link_setup_s/step)<cut)
        # A newly selected policy applies only to future acquisitions.
        minimum = (1 if started and self.partial else max(self.dwell,ceil(owner.min_link_duration_s/step)))
        if not self.partial:
            minimum = max(minimum, ceil(max(target, high) / step))
        owner.demand[key], owner.high_demand[key] = target, high
        owner.continuity_required_days.add(key)
        owner.continuity_constrained_days.add(key)
        lower = 0 if self.partial else minimum
        if stop - first < lower:
            m.add(False)
            lower = stop - first
        start = m.new_int_var(first, stop - lower, "")
        end = m.new_int_var(first + lower, stop, "")
        self.windows[key] = (start, end)
        duration = m.new_int_var(lower, stop - first, "")
        self.durations[key] = duration
        m.add(duration == end - start)
        owner.coverage[key] = duration * step
        owner.coverage_expr += owner.coverage[key]
        owner.gap[key] = 0
        if self.partial:
            m.add(duration >= minimum * active)
            m.add(duration <= (stop - first) * active)
            m.add(start == first).only_enforce_if(active.Not())
            gap = m.new_int_var(0, target, "")
            m.add_max_equality(gap, [0, target - duration * step])
            owner.gap[key] = gap
        opportunity = p.mode_opportunity.get(key, 0)
        if owner.fairness is not None and opportunity:
            m.add(owner.fairness * opportunity <= duration * 1000)

        # Trim disconnected components shorter than the required contact.
        components = [(a, b) for a, b in runs({t for ts in available.values() for t in ts})
                      if b - a >= minimum]
        if not components:
            m.add(active == 0)
            if self.context and any(a < self.context["cut"] or sat.id in self.context["locked"]
                                    for a, _ in self.context["runs"].get(key, {}).values()):
                m.add(False)
            return
        m.add(start >= first + (components[0][0] - first) * active)
        m.add(end <= components[-1][1])
        m.add(duration <= max(b-a for a, b in components))
        legs = self.legs[key]
        by_dish = defaultdict(list)
        for (aid, band), times in sorted(available.items()):
            for lo, hi in runs(times):
                prior = old.get((aid,band))
                at = prior[0] if prior and lo<=prior[0]<hi else None
                pinned = at is not None and (locked or (at==initial and started)
                         or (sid,aid,band,at) in self.pinned_overlap or at<cut)
                standby = self.pinned_overlap.get((sid,aid,band,at),self.overlap)
                dwell = self.dwell
                if pinned:
                    dwell = max(1,ceil(ctx.get("prior_dwell_s",owner.min_station_dwell_s)/step))
                    if locked or prior[1]<=cut:
                        dwell = min(dwell,prior[1]-at)
                    elif self.partial and at<cut and (hi==cut or interrupted):
                        dwell = min(dwell,cut-at)
                if hi - lo < dwell or not any(a <= lo < b for a, b in components):
                    continue
                leg = Leg(key, aid, band, lo, hi, m.new_bool_var(""),
                          m.new_int_var(lo, hi, ""), m.new_int_var(lo, hi, ""),
                          m.new_bool_var(""), m.new_bool_var(""), m.new_int_var(0, max(self.limit,len(frozen)), ""),
                          standby=standby, dwell=dwell)
                legs.append(leg)
                by_dish[aid].append(leg)
                m.add(leg.end >= leg.start + leg.dwell).only_enforce_if(leg.used)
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
                if left.aid == right.aid or left.band != right.band:
                    continue
                pinned_arc = any((src,dst,band)==(left.aid,right.aid,left.band)
                                 and left.lo<t<=left.hi and right.lo<=t<right.hi
                                 for src,dst,band,t in frozen)
                if not pinned_arc and (not self.limit or locked and "pinned_events" in ctx):
                    continue
                # Forward RF frontiers eliminate symmetric, non-extending
                # swaps. Always admit arcs of a saved parent.
                if ((right.hi <= left.hi or right.lo <= left.lo)
                        and not (self.context and (left.aid, left.band) in self.context["runs"].get(key, {})
                                 and (right.aid, right.band) in self.context["runs"].get(key, {}))):
                    continue
                early = max(left.lo+max(left.dwell,right.standby),right.lo+right.standby)
                late = min(left.hi,right.hi-right.dwell)
                if early > late:
                    continue
                arc = m.new_bool_var("")
                m.add(left.end == right.start).only_enforce_if(arc)
                m.add(left.end >= left.start + right.standby).only_enforce_if(arc)
                if not pinned_arc and frozen:
                    m.add(right.depth <= self.limit).only_enforce_if(arc)
                m.add(right.depth == left.depth + 1).only_enforce_if(arc)
                left.outgoing.append(arc)
                right.incoming.append(arc)
                self.edges.append((left, right, arc))
                if (not pinned_arc and p.antenna_by_id[left.aid].station_id != p.antenna_by_id[right.aid].station_id):
                    changes.append(arc)
        for leg in legs:
            m.add(leg.first + sum(leg.incoming) == leg.used)
            m.add(leg.last + sum(leg.outgoing) == leg.used)
            # The RF table already accounts for acquisition and release.
            m.add(leg.start >= leg.lo + leg.standby).only_enforce_if([leg.used, leg.first.Not()])
            # No standby before this satellite's continuous daily contact.
            m.add(leg.start >= start + leg.standby).only_enforce_if([leg.used, leg.first.Not()])
        for band, count in (("Ka", 2), ("S", 1)):
            m.add(sum(x.first for x in legs if x.band == band) == count * active)
            m.add(sum(x.last for x in legs if x.band == band) == count * active)
        if owner.max_station_switches_per_satellite_day is not None:
            used_cap = sum(p.antenna_by_id[a].station_id!=p.antenna_by_id[b].station_id for a,b,_,_ in frozen)
            m.add(sum(changes) <= max(0,owner.max_station_switches_per_satellite_day-used_cap))
        if not owner.allow_cross_station:
            flags = defaultdict(list)
            for leg in legs:
                flags[p.antenna_by_id[leg.aid].station_id].append(leg.used)
            sites = []
            for group in flags.values():
                in_use = m.new_bool_var("")
                m.add_max_equality(in_use, group)
                sites.append(in_use)
            m.add(sum(sites) == active)

        for aid, group in by_dish.items():
            # Each band can visit a dish only once per day. Both bands of a
            # dual receiver can follow the same target under one reservation.
            for band in ("Ka", "S"):
                m.add_at_most_one([x.used for x in group if x.band == band])
            ant = p.antenna_by_id[aid]
            used = m.new_bool_var("")
            m.add_max_equality(used, [x.used for x in group])
            a, b = m.new_int_var(first, stop, ""), m.new_int_var(first, stop, "")
            m.add_min_equality(a, [x.start - x.standby*(x.used-x.first)
                                   + (stop-x.lo)*(1-x.used) for x in group])
            m.add_max_equality(b, [x.end - (x.lo-first)*(1-x.used) for x in group])
            guard = ceil(ant.prep_time_s + ant.settle_time_s) if self.refine_turns else self.max_guard(ant)*step
            pad = guard + sat.link_teardown_s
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
        if not self.partial:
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
            if "pinned_events" in self.context:
                if locked or (a==first and a-setup<limit) or (sat.id,*lane,a) in self.pinned_overlap or a<cutoff:
                    needed.add(lane)
            elif a - setup - (self.overlap if a != first else 0) < limit:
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
                m.add(x.start - x.standby*(1-x.first) >= cutoff + setup).only_enforce_if(x.used)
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
            guards = [join.Not()]
            if self.partial:
                m.add(join <= self.active[left])
                m.add(join <= self.active[right])
                guards.extend([self.active[left], self.active[right]])
            m.add(gap*self.step >= max(self.step, sat.link_setup_s + sat.link_teardown_s)).only_enforce_if(guards)
            self.continuations.append(join)
            for x in self.legs[left]:
                same = [y.first for y in self.legs[right] if (x.aid, x.band) == (y.aid, y.band)]
                m.add(x.last <= sum(same)).only_enforce_if(join)
        for aid, ant in p.antenna_by_id.items():
            for s, _, b, u, _ in self.resources.get((aid, before), ()):
                for t, a, _, v, _ in self.resources.get((aid, after), ()):
                    if s != t:
                        overhead = p.satellite_by_id[s].link_teardown_s + p.satellite_by_id[t].link_setup_s
                        guard = overhead + (ceil(ant.prep_time_s + ant.settle_time_s) if self.refine_turns
                                            else self.max_guard(ant) * self.step)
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
                        # Bound all nearby turns in this direction, rather than
                        # rediscovering the same violation one minute at a time.
                        key = aid,s,t
                        if key not in self.turn_bounds:
                            overhead = (p.satellite_by_id[s].link_teardown_s +
                                        p.satellite_by_id[t].link_setup_s)
                            old = p.angles[s,ant.station_id]
                            new = p.angles[t,ant.station_id]
                            least = ceil((overhead+ant.prep_time_s+ant.settle_time_s)/self.step)
                            guard = ceil(overhead/self.step)+self.max_guard(ant)
                            self.turn_bounds[key] = next((gap for gap in range(least,guard)
                                if any(gap*self.step >= overhead+self.switch_seconds(ant,old[j],new[j+gap])
                                       for j in range(len(new)-gap))),guard)
                        bound = self.turn_bounds[key]
                        if a-b < bound:
                            order = owner.model.new_bool_var("")
                            owner.model.add(r[3] >= l[4]+bound).only_enforce_if([l[5],r[5],order])
                            owner.model.add(l[3] >= r[4]).only_enforce_if([l[5],r[5],order.Not()])
                        else:
                            owner.model.add_forbidden_assignments([l[5], r[5], l[4], r[3]], [(1,1,b,a)])
                        self.cuts += 1
            if count == self.cuts:
                return status
            if monotonic() >= deadline:
                return cp_model.UNKNOWN

    def _search(self, owner, expression, seconds):
        owner.model.maximize(expression)
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(.001, seconds)
        solver.parameters.random_seed = owner.random_seed
        status = owner._optimize(solver)
        owner.last_status = status
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            owner._set_hint(solver)
        return solver, status

    def extend_service(self, owner, seconds, high_credit=0):
        # One minute of useful service beats any tie-break on handoff count.
        # Only surplus time pays the acquisition penalty. Demand is secured
        # before this pass, including when a handoff saves just one minute.
        total = sum(self.durations.values())
        switches = self.transitions
        reward = total - ceil(self.settings.get("gain_s", 0) / self.step) * switches
        size = len(self.windows)
        max_arcs = 3 * self.limit * size
        span = size * 1440 + ceil(self.settings.get("gain_s", 0) / self.step) * max_arcs
        score = (high_credit * (span + 1) + reward) * (max_arcs + 1) - switches
        return self._search(owner, score, seconds)

    def recover_service(self, owner):
        m = owner.model
        # Radices bound all less important terms. Losing even a second of
        # demand cannot be compensated by a change in the other criteria.
        minimum = m.new_int_var(0, 10000, "min_service_ratio")
        reached, high = [], {}
        for key, duration in self.durations.items():
            target = owner.demand[key]
            if target and owner.prepared.mode_max_run.get(key, 0) >= max(
                    self.dwell, ceil(owner.min_link_duration_s / self.step)):
                m.add(minimum * target <= duration * self.step * 10000)
            met = m.new_bool_var("")
            m.add(owner.gap[key] == 0).only_enforce_if(met)
            m.add(owner.gap[key] > 0).only_enforce_if(met.Not())
            reached.append(met)
            if owner.high_demand[key]:
                credit = m.new_int_var(0, ceil(owner.high_demand[key] / self.step), "")
                m.add(credit * self.step <= owner.high_coverage.get(key, 0))
                high[key] = credit
        gap = sum(owner.gap.values())
        owner.gap_expr = gap
        score = (minimum - gap * 10001) * (len(reached) + 1) + sum(reached)
        first, status = self._search(owner, score, (owner.deadline - monotonic()) * .46)
        if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            return first, status
        owner.service_phases.append(dict(objective="daily_shortfall", status=owner.status_name(status),
            gap_s=first.value(gap), min_ratio=first.value(minimum)/10000,
            duration_met=first.value(sum(reached)), time_s=round(first.wall_time, 3)))
        # Do not let a timeout in a secondary pass destroy a valid witness.
        m.add(gap <= first.value(gap))
        m.add(minimum >= first.value(minimum))
        m.add(sum(reached) >= first.value(sum(reached)))
        solver, status = self.extend_service(owner, (owner.deadline-monotonic())*.68, sum(high.values()))
        if status == cp_model.UNKNOWN:
            solver, status = first, cp_model.FEASIBLE
            owner._set_hint(first)
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            # Epsilon trims and all other downstream objectives must not
            # create a new shortfall or move it to a different satellite.
            for key, var in owner.gap.items():
                m.add(var <= solver.value(var))
            for var in high.values():
                m.add(var >= solver.value(var))
        owner.last_status = status
        return solver, status

    def add_scores(self, owner, incumbent, deadline):
        # Project onto feasible contact edges and handoff times from the
        # duration stage. Prefix sums keep the exact minute quality and rate.
        self.projections = 1
        p, m = owner.prepared, owner.model
        for key, legs in self.legs.items():
            sid = key[0]
            start, end = (incumbent.value(v) for v in self.windows[key])
            points = {start, end}
            if self.partial:
                # Unused days have no endpoint table to project onto.
                if start == end:
                    m.add(self.active[key] == 0)
                    continue
            if owner.epsilon_slack:
                total = incumbent.value(owner.coverage_expr) // self.step
                trims = {1, owner.epsilon_slack//2, owner.epsilon_slack}
                trims.update(total * bps // 10000 for bps in owner.pareto_losses if bps)
                for trim in trims:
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
        result = [relay_event(owner.prepared, owner.start, left.key[0], left.aid, right.aid,
                              left.band, solver.value(left.end)*self.step, right.standby*self.step)
                  for left, right, arc in self.edges if solver.value(arc)]
        return sorted(result, key=lambda x: x["switch_utc"])
