"""Compact continuation of a single-contact daily plan at a frozen minute."""
from .coverage_intervals import DailyIntervals


class ReplanIntervals(DailyIntervals):
    @staticmethod
    def supports(owner, floor):
        p, initial = owner.prepared, owner.initial_state
        if not initial.get("single_daily_contact") or not p.days or len(p.days) > 3:
            return False
        if any(len(rows) != len(p.minute_day) for rows in owner.locked_assignments.values()):
            return False
        for sat in p.satellites:
            state = initial.get("satellites", {}).get(sat.id)
            if state is None:
                return False
            for day in p.days:
                target = owner.daily_requirements.get((sat.id, day))
                if target is None:
                    return False
                started = day in initial.get("started_days", {}).get(sat.id, ())
                # Only a continuation at the very start may be shorter than
                # the turn guard. Other short runs need the general solver.
                if target < floor and not (started and day == p.days[0]):
                    return False
            if state["active"] and len(ReplanIntervals._previous(initial, sat.id)) != 3:
                return False
        return True

    @staticmethod
    def _previous(initial, sid):
        return {(aid, band) for aid, bands in initial.get("contacts", {}).get(sid, {}).items()
                for band, leg in bands.items() if leg["idle_minutes"] == 0}

    def _contact(self, owner, sat, day, floor, available, resources):
        sid, model, initial = sat.id, owner.model, owner.initial_state
        key = sid, day
        first, stop = self.bounds[day]
        state = initial["satellites"][sid]
        started = day in initial.get("started_days", {}).get(sid, ())
        continuing = started and state["active"]
        prior = self._previous(initial, sid)
        locked = owner.locked_assignments.get(sid)
        target = owner.daily_requirements[key]
        high = owner.high_elevation_requirements.get(key, getattr(sat, "high_elevation_min_duration_s", 0) or 0)
        times = []
        if locked is not None:
            self.fixed.add(key)
            times = [t for t in range(first, stop) if locked[t]["y"]]
            if times:
                # Restrict the RF rows before making decision variables. A
                # missing minute on any required lane invalidates this lock.
                a, b = times[0], times[-1] + 1
                lanes = {tuple(x) for x in locked[a]["links"]}
                if (b - a != len(times) or sorted(x[1] for x in lanes) != ["Ka", "Ka", "S"]
                        or any({tuple(x) for x in locked[t]["links"]} != lanes for t in times)):
                    model.add(False)
                available = {lane: [t for t in available.get(lane, ()) if a <= t < b]
                             for lane in lanes}
        if (started and not continuing) or (locked is not None and not times):
            # A completed contact cannot restart later in the same local day.
            if target or high or (locked is not None and times):
                model.add(False)
            if continuing and state["elapsed_s"] < max(owner.min_station_dwell_s, owner.min_link_duration_s):
                model.add(False)
            self.empty.add(key)
            self.fixed.add(key)
            self.windows[key] = (model.new_int_var(first, first, ""), model.new_int_var(first, first, ""))
            self.run_edges[key] = set()
            owner.demand[key], owner.high_demand[key] = target, high
            owner.gap[key] = owner.coverage[key] = 0
            owner.continuity_required_days.add(key)
            owner.continuity_constrained_days.add(key)
            if owner.fairness is not None and owner.prepared.mode_opportunity.get(key, 0):
                model.add(owner.fairness == 0)
            return
        if continuing:
            available = {lane: available.get(lane, ()) for lane in prior}
            self.continuations.append(1)
        super()._contact(owner, sat, day, floor, available, resources, continuing=continuing)
        start, end = self.windows[key]
        if times:
            model.add(start == times[0])
            model.add(end == times[-1] + 1)
        self._freeze_guard(owner, sat, key, prior, state, start, first, stop)

    def _freeze_guard(self, owner, sat, key, prior, state, start, first, stop):
        p, model = owner.prepared, owner.model
        idle = state.get("idle_minutes")
        overhead = sat.link_teardown_s + sat.link_setup_s
        if idle is not None and (idle + first) * self.step < overhead:
            if state["active"] and first == 0:
                # At exactly midnight the next day may either carry over
                # unchanged or start later with full terminal overhead.
                if key[1] not in owner.initial_state.get("started_days", {}).get(sat.id, ()):
                    joined = model.new_bool_var("")
                    model.add(start == 0).only_enforce_if(joined)
                    model.add(start * self.step >= overhead).only_enforce_if(joined.Not())
                    for aid, band in prior:
                        model.add(self.receivers.get((key, aid, band), 0) == 1).only_enforce_if(joined)
                    self.continuations.append(joined)
            else:
                model.add((start + idle) * self.step >= overhead)
        for aid, history in owner.initial_state.get("antennas", {}).items():
            use = self.dishes.get(aid, {}).get(key)
            if use is None or history["satellite_id"] == sat.id:
                continue
            ant = p.antenna_by_id[aid]
            extra = history["teardown_s"] + sat.link_setup_s
            limit = self.max_guard(ant) + (extra + self.step - 1) // self.step
            bad = []
            for t in range(first, min(stop, limit)):
                source = history.get("pointing")
                remaining = history["remaining_prep_s"]
                if source is not None:
                    target = p.angles[sat.id, ant.station_id][t]
                    remaining = self.switch_seconds(ant, source, target) - history["idle_s"]
                if t * self.step < remaining + extra:
                    bad.append((1, t))
            if bad:
                model.add_forbidden_assignments([use, start], bad)
