"""Fixed-receiver day plans. Retain the original 60-second RF samples.

An interval is exact when the satellite is allowed only one run and changing
any receiver requires downtime. All receivers share its start and end.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from itertools import accumulate, groupby
from time import monotonic

from ortools.sat.python import cp_model


class DailyIntervals:
    def __init__(self, owner, step, floor, switch_seconds, band_weights, max_guard, *, day=None, availability=None):
        self.step = step
        self.switch_seconds = switch_seconds
        self.band_weights = band_weights
        self.windows = {}
        self.empty = set()
        self.fixed = set()
        self.run_edges = {}
        self.receivers = {}
        self.dishes = defaultdict(dict)
        self.complete_times = False
        self.cuts = 0
        self.projections = 0
        p, model = owner.prepared, owner.model
        self.floor = floor
        self.max_guard = max_guard
        self.upper_by_day = {}
        days = p.days if day is None else [day]
        if availability is None:
            availability = defaultdict(lambda: defaultdict(list))
            for sid, aid, band, t in p.options:
                availability[sid, p.minute_day[t]][aid, band].append(t)
        self.availability = availability
        resources = defaultdict(list)
        owner.worst = model.new_constant(1000)
        if owner.fairness_enabled:
            owner.fairness = model.new_int_var(0, 1000, "fairness")
        self.continuations = []
        self.bounds = {}
        first = p.minute_day.index(days[0])
        for day in days:
            stop = first + p.day_minutes[day]
            self.bounds[day] = first, stop
            for sat in p.satellites:
                self._contact(owner, sat, day, floor, availability[sat.id, day], resources)
            first = stop
        for intervals in resources.values():
            model.add_no_overlap(intervals)
        for before, after in zip(days, days[1:]):
            self._midnight(owner, before, after)
        owner.start_expr = len(self.windows) - len(self.empty) - sum(self.continuations)
        owner.antenna_assignment_expr = 3 * owner.start_expr

    def _duration_key(self, owner):
        # The API already scopes the cache to the orbit, stations, satellite
        # configuration, weather snapshot and radio options. Include all
        # remaining feasibility settings; method and weights are secondary.
        return (owner.hours, owner.min_link_duration_s, owner.min_station_dwell_s,
                owner.allow_cross_station, owner.max_station_switches_per_satellite_day,
                owner.fairness_enabled, owner.continuity_enabled)

    def remember_duration(self, owner, solver):
        if owner.duration_cache is None:
            return
        endpoints = {k: tuple(solver.value(v) for v in pair) for k, pair in self.windows.items()}
        choices = {k: solver.value(v) for k, v in self.receivers.items()}
        owner.duration_cache["proof"] = (self._duration_key(owner), solver.value(owner.coverage_expr),
                                         endpoints, choices, dict(self.upper_by_day))

    def restore_duration(self, owner):
        proof = (owner.duration_cache or {}).get("proof")
        if proof is None or proof[0] != self._duration_key(owner):
            return None
        _, duration, endpoints, choices, bounds = proof
        solver = self._check_assignment(owner, duration, endpoints, choices)
        if solver is not None:
            self.upper_by_day = bounds
            owner.model.add(owner.coverage_expr <= duration)
        return solver

    def _check_assignment(self, owner, duration, endpoints, choices):
        # Fix just the witness in a disposable copy. All subsequent
        # objectives are free to choose different endpoints and receivers.
        check = copy(owner)
        check.model = owner.model.clone()
        for key, pair in self.windows.items():
            for var, value in zip(pair, endpoints[key]):
                check.model.add(var == value)
        for key, flag in self.receivers.items():
            check.model.add(flag == choices[key])
        check.model.add(owner.coverage_expr == duration)
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        status = self.optimize(check, solver, max(.001, min(.5, owner.deadline - monotonic())))
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return None
        return solver

    def _subproblem(self, owner, *, day=None, conservative=False):
        local = copy(owner)
        local.model = cp_model.CpModel()
        local.fixed_reference = conservative or owner.fixed_reference
        local.fairness = None
        local.coverage_expr = 0
        for name in ("demand", "coverage", "gap", "high_demand", "high_coverage", "high_gap"):
            setattr(local, name, {})
        local.continuity_required_days = set()
        local.continuity_constrained_days = set()
        local.intervals = DailyIntervals(local, self.step, self.floor, self.switch_seconds,
                                         self.band_weights, self.max_guard, day=day,
                                         availability=self.availability)
        return local

    def conservative_seed(self, owner):
        """Obtain a witness only. Neither bounds nor infeasibility transfer."""
        remaining = owner.deadline - monotonic()
        if remaining < 1:
            return None
        days = len(owner.prepared.days)
        deadline = monotonic() + min(remaining * .30, 1.8 * days)
        ref = self._subproblem(owner, conservative=True)
        ref.deadline = deadline
        witness = ref.intervals.day_bounds(ref) if days > 1 else None
        if witness is None:
            if monotonic() >= deadline:
                return None
            witness, status = ref._run("coverage")
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return None
        # Model indices may differ. Validate by key, including midnight turns.
        endpoints = {k: tuple(witness.value(v) for v in pair)
                     for k, pair in ref.intervals.windows.items()}
        choices = {k: witness.value(v) for k, v in ref.intervals.receivers.items()}
        return self._check_assignment(owner, witness.value(ref.coverage_expr), endpoints, choices)

    def day_bounds(self, owner, seed=None):
        """Relax midnight coupling only to derive upper bounds and hints.

        Each subproblem uses global minute indices. Its solution never becomes
        a plan by itself: both suggested endpoints and dishes may move in the
        joint model. Only proven objective upper bounds carry over as limits.
        """
        p = owner.prepared
        end_by = min(owner.deadline, monotonic() + min(6.0, owner.max_solver_seconds * .4))
        if owner.fixed_reference:
            # Reserve time for the joint midnight check and repair.
            end_by = monotonic() + .70 * max(0, owner.deadline - monotonic())
        def solve_day(day):
            local = self._subproblem(owner, day=day)
            part = local.intervals
            if seed is not None:
                # A jointly verified schedule is also feasible on each
                # independent day. These floors stay in the relaxed copies.
                daily = sum(seed.value(owner.coverage[k]) for k in part.windows)
                local.model.add(local.coverage_expr >= daily)
                for key, pair in part.windows.items():
                    for var, original in zip(pair, self.windows[key]):
                        local.model.add_hint(var, seed.value(original))
                for key, flag in part.receivers.items():
                    local.model.add_hint(flag, seed.value(self.receivers[key]))
            local.model.maximize(local.coverage_expr)
            solver = cp_model.CpSolver()
            solver.parameters.num_search_workers = 2
            solver.parameters.random_seed = owner.random_seed
            status = part.optimize(local, solver, max(.001, end_by - monotonic()))
            return day, part, solver, status

        with ThreadPoolExecutor(max_workers=min(3, len(p.days))) as pool:
            for day, part, solver, status in pool.map(solve_day, p.days):
                if status == cp_model.INFEASIBLE:
                    owner.model.add(False)
                if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    continue
                upper = round(solver.best_objective_bound)
                self.upper_by_day[day] = upper
                owner.model.add(sum(owner.coverage[k] for k in part.windows) <= upper)
                for key, pair in part.windows.items():
                    for dest, src in zip(self.windows[key], pair):
                        owner.model.add_hint(dest, solver.value(src))
                for key, flag in part.receivers.items():
                    owner.model.add_hint(self.receivers[key], solver.value(flag))

        if len(self.upper_by_day) != len(p.days) or monotonic() >= owner.deadline:
            return
        # Repair midnight clashes cheaply by allowing contact endpoints to
        # move with the daily receivers held fixed in a disposable model.
        candidate = copy(owner)
        candidate.model = owner.model.clone()
        hint = candidate.model.proto.solution_hint
        values = dict(zip(hint.vars, hint.values))
        for receiver in self.receivers.values():
            candidate.model.add(receiver == values[receiver.index])
        candidate.model.maximize(owner.coverage_expr)
        check = cp_model.CpSolver()
        check.parameters.num_search_workers = 1
        status = self.optimize(candidate, check, max(.001, min(.4, owner.deadline - monotonic())))
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if not owner.pareto_losses[-1] and (owner.method != "epsilon" or not owner.epsilon):
                owner.model.add(owner.coverage_expr >= check.value(owner.coverage_expr))
            owner._set_hint(check)
            return check

    def _contact(self, owner, sat, day, floor, available, resources, *, continuing=False):
        p, model, step = owner.prepared, owner.model, self.step
        first, stop = self.bounds[day]
        sid = sat.id
        key = sid, day
        owner.continuity_required_days.add(key)
        owner.continuity_constrained_days.add(key)
        target = owner.daily_requirements.get(key, max(floor, sat.daily_min_link_s))
        owner.demand[key] = target
        high = owner.high_elevation_requirements.get(key, getattr(sat, "high_elevation_min_duration_s", 0) or 0)
        elapsed = owner.initial_state["satellites"][sid]["elapsed_s"] if continuing else 0
        required = max(target, high, owner.min_link_duration_s - elapsed, owner.min_station_dwell_s - elapsed)
        optional = continuing and not required
        minimum = (required + step - 1) // step
        if minimum > stop - first:
            model.add(False)
            minimum = stop - first
        label = sid + "_" + day
        start = model.new_int_var(first, stop - minimum, "s_" + label)
        end = model.new_int_var(first + minimum, stop, "e_" + label)
        length = model.new_int_var(minimum, stop - first, "n_" + label)
        model.add(end == start + length)
        self.windows[key] = (start, end)
        present = 1
        if continuing:
            model.add(start == 0)
        if optional:
            # Already satisfied before the freeze. The same receivers may
            # extend the contact, or it can finish right at the cutoff.
            present = model.new_bool_var("")
            model.add(length >= 1).only_enforce_if(present)
            model.add(length == 0).only_enforce_if(present.Not())
        owner.coverage[key] = length * step
        owner.gap[key] = 0
        owner.coverage_expr += length * step
        opportunity = p.mode_opportunity.get(key, 0)
        if owner.fairness is not None and opportunity:
            model.add(owner.fairness * opportunity <= length * 1000)

        per_band, per_dish, per_site = defaultdict(list), defaultdict(list), defaultdict(list)
        runs = []
        for (aid, band), times in available.items():
            pieces = []
            for _, group in groupby(enumerate(sorted(times)), key=lambda item: item[1] - item[0]):
                run = [t for _, t in group]
                if len(run) < minimum:
                    continue
                runs.append((run[0], run[-1] + 1, band))
                flag = model.new_bool_var("")
                model.add(start >= run[0]).only_enforce_if(flag)
                model.add(end <= run[-1] + 1).only_enforce_if(flag)
                pieces.append(flag)
            if not pieces:
                continue
            active = pieces[0]
            if len(pieces) > 1:
                active = model.new_bool_var("")
                model.add(sum(pieces) == active)
            self.receivers[key, aid, band] = active
            per_band[band].append(active)
            per_dish[aid].append(active)
            per_site[p.antenna_by_id[aid].station_id].append(active)
        self.run_edges[key] = {(left, right) for left, right, _ in runs}
        # A fixed triple can extend at most to the second latest Ka end
        # and the latest S end at its chosen start. Bound each daily duration
        # before branching on individual receivers.
        if len(p.days) > 1 and not optional:
            ranges = []
            for t in sorted({a for a, _, _ in runs}):
                ka = sorted((b for a, b, band in runs if a <= t and band == "Ka"), reverse=True)
                s_end = max((b for a, b, band in runs if a <= t and band == "S"), default=t)
                if len(ka) >= 2 and min(ka[1], s_end) >= t + minimum:
                    ranges.append((t, min(ka[1], s_end)))
            if ranges:
                model.add(start >= ranges[0][0])
                model.add(end <= max(b for _, b in ranges))
                model.add(length <= max(b-a for a, b in ranges))
            else:
                model.add(False)
        model.add(sum(per_band["Ka"]) == 2 * present)
        model.add(sum(per_band["S"]) == present)
        for aid, flags in per_dish.items():
            use = model.new_bool_var("")
            model.add_max_equality(use, flags)
            self.dishes[aid][key] = use
            ant = p.antenna_by_id[aid]
            setup = sat.link_setup_s
            guard = (self.max_guard(ant) * step if getattr(owner, "fixed_reference", False)
                     else int(ant.prep_time_s + ant.settle_time_s))
            release = sat.link_teardown_s + guard
            resources[aid, day].append(model.new_optional_interval_var(
                start * step - setup, length * step + release + setup,
                end * step + release, use, ""
            ))
        owner.high_demand[key] = high
        if high or not owner.allow_cross_station:
            sites = {}
            for site, flags in per_site.items():
                sites[site] = model.new_bool_var("")
                model.add_max_equality(sites[site], flags)
            if not owner.allow_cross_station:
                model.add(sum(sites.values()) == present)
            if high:
                self._high_minutes(owner, sat, key, sites, high)

    def _midnight(self, owner, before, after):
        # A physical contact may straddle midnight only with the same three
        # receivers. Otherwise the terminal must tear down and reacquire.
        p, model = owner.prepared, owner.model
        for sat in p.satellites:
            a, b = (sat.id, before), (sat.id, after)
            if a in self.empty or b in self.empty:
                continue
            gap = self.windows[b][0] - self.windows[a][1]
            joined = model.new_bool_var("")
            self.continuations.append(joined)
            model.add(gap == 0).only_enforce_if(joined)
            model.add(gap * self.step >= sat.link_teardown_s + sat.link_setup_s).only_enforce_if(joined.Not())
            for (key, aid, band), used in self.receivers.items():
                if key == a:
                    model.add(used == self.receivers.get((b, aid, band), 0)).only_enforce_if(joined)
        # Only near-midnight endpoints can conflict. Tabulate short turns
        # here so moving both times by one minute cannot trigger the same
        # slew violation repeatedly. Longer guards keep the lazy validator.
        midnight = self.bounds[after][0]
        for aid, flags in self.dishes.items():
            ant = p.antenna_by_id[aid]
            for a, left in flags.items():
                if a[1] != before:
                    continue
                for b, right in flags.items():
                    if b[1] != after or a[0] == b[0]:
                        continue
                    old, new = p.satellite_by_id[a[0]], p.satellite_by_id[b[0]]
                    overhead = old.link_teardown_s + new.link_setup_s
                    lo = (overhead + int(ant.prep_time_s + ant.settle_time_s) + self.step - 1) // self.step
                    hi = self.max_guard(ant) + (overhead + self.step - 1) // self.step
                    end, start = self.windows[a][1], self.windows[b][0]
                    if getattr(owner, "fixed_reference", False):
                        model.add(start - end >= hi).only_enforce_if([left, right])
                        continue
                    if hi > 30:
                        model.add(start - end >= lo).only_enforce_if([left, right])
                        continue
                    def available(sid, minute):
                        return ((sid, aid, "Ka", minute) in p.options or
                                (sid, aid, "S", minute) in p.options)
                    earliest = hi
                    forbidden = []
                    for stop in range(midnight - hi + 1, midnight + 1):
                        if not available(a[0], stop - 1):
                            continue
                        for begin in range(max(midnight, stop + lo), stop + hi):
                            if not available(b[0], begin):
                                continue
                            required = overhead + self.switch_seconds(
                                ant, p.angles[a[0], ant.station_id][stop],
                                p.angles[b[0], ant.station_id][begin])
                            if (begin - stop) * self.step >= required:
                                earliest = min(earliest, begin - stop)
                            else:
                                forbidden.append((1, 1, stop, begin))
                    model.add(start - end >= earliest).only_enforce_if([left, right])
                    exceptions = [row for row in forbidden if row[3] - row[2] >= earliest]
                    if exceptions:
                        model.add_forbidden_assignments([left, right, end, start], exceptions)

    def _high_minutes(self, owner, sat, key, sites, target):
        # All receivers at a site have the same elevation. Split only when
        # the set of low sites changes, then measure overlap with the contact.
        p, model = owner.prepared, owner.model
        start, end = self.windows[key]
        first, horizon = self.bounds[key[1]]
        threshold = owner.high_elevation_threshold(sat, key[1])
        def low(t):
            return tuple(site for site in sites if
                         round(p.angles[sat.id, site][t][0], 3) < threshold)
        terms = []
        for below, group in groupby(range(first, horizon), low):
            run = list(group)
            if len(below) == len(sites):
                continue
            left = model.new_int_var(0, horizon, "")
            right = model.new_int_var(0, horizon, "")
            model.add_max_equality(left, [start, run[0]])
            model.add_min_equality(right, [end, run[-1] + 1])
            overlap = model.new_int_var(0, len(run), "")
            model.add_max_equality(overlap, [0, right - left])
            counted = model.new_int_var(0, len(run), "")
            model.add(counted == overlap).only_enforce_if([sites[s].Not() for s in below])
            for site in below:
                model.add(counted == 0).only_enforce_if(sites[site])
            terms.append(counted)
        owner.high_coverage[key] = sum(terms) * self.step
        owner.high_gap[key] = 0
        model.add(owner.high_coverage[key] >= target)

    def optimize(self, owner, solver, seconds):
        """Reject impossible turns and solve again within the same budget."""
        deadline = monotonic() + seconds
        while True:
            solver.parameters.max_time_in_seconds = max(.001, deadline - monotonic())
            status = solver.solve(owner.model)
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return status
            if not self._exclude_bad_turns(owner, solver):
                return status
            if monotonic() >= deadline:
                return cp_model.UNKNOWN

    def _exclude_bad_turns(self, owner, solver):
        p = owner.prepared
        previous_cuts = self.cuts
        for aid, flags in self.dishes.items():
            ant = p.antenna_by_id[aid]
            used = sorted((solver.value(self.windows[s][0]), solver.value(self.windows[s][1]), s)
                          for s, flag in flags.items() if solver.value(flag))
            for (_, stop, a), (begin, _, b) in zip(used, used[1:]):
                if a[0] == b[0]:
                    continue
                required = (p.satellite_by_id[a[0]].link_teardown_s + p.satellite_by_id[b[0]].link_setup_s
                            + self.switch_seconds(ant, p.angles[a[0], ant.station_id][stop],
                                                  p.angles[b[0], ant.station_id][begin]))
                if (begin - stop) * self.step < required:
                    # No third contact can fit in this short gap (eligibility
                    # check in the caller). Moving both endpoints by a minute
                    # often repeats the violation. Check the entire gap class.
                    if a[1] == b[1] and not owner.initial_state:
                        self._cut_slew_gap(owner, aid, a, b, begin - stop)
                    else:
                        owner.model.add_forbidden_assignments(
                            [flags[a], flags[b], self.windows[a][1], self.windows[b][0]],
                            [(1, 1, stop, begin)])
                    self.cuts += 1
        return self.cuts != previous_cuts

    def _cut_slew_gap(self, owner, aid, a, b, gap):
        """Allow this short gap only at endpoints with enough real slew time."""
        p, model = owner.prepared, owner.model
        ant = p.antenna_by_id[aid]
        old, new = p.angles[a[0], ant.station_id], p.angles[b[0], ant.station_id]
        overhead = p.satellite_by_id[a[0]].link_teardown_s + p.satellite_by_id[b[0]].link_setup_s
        first, last = self.bounds[a[1]]
        valid = [
            t for t in range(first + 1, last - gap)
            if ((a[0], aid, "Ka", t-1) in p.options or (a[0], aid, "S", t-1) in p.options)
            and ((b[0], aid, "Ka", t+gap) in p.options or (b[0], aid, "S", t+gap) in p.options)
            and overhead + self.switch_seconds(ant, old[t], new[t+gap]) <= gap * self.step
        ]
        end, start = self.windows[a][1], self.windows[b][0]
        conditions = [self.dishes[aid][a], self.dishes[aid][b]]
        if valid:
            allowed = model.new_bool_var("")
            model.add_linear_expression_in_domain(
                end, cp_model.Domain.from_values(valid)).only_enforce_if(allowed)
            conditions.append(allowed.Not())
        model.add(start - end != gap).only_enforce_if(conditions)

    def selections(self, solver):
        for (key, aid, band), active in self.receivers.items():
            if solver.value(active):
                start, end = self.windows[key]
                for t in range(solver.value(start), solver.value(end)):
                    yield key[0], aid, band, t

    def _edge_domains(self, owner, incumbent, domains):
        """Suggest short edge trims from the lowest-quality active minutes.

        Preserve every original endpoint. The joint solver can reject any
        suggested trim, reassign dishes and recheck the cross-day guards.
        """
        p = owner.prepared
        edges, samples, minimum, high_left = {}, {}, {}, {}
        selected = defaultdict(list)
        for (key, aid, band), flag in self.receivers.items():
            if incumbent.value(flag):
                selected[key].append((aid, band))
        total = count = 0
        for key, (start, end) in self.windows.items():
            a, b = incumbent.value(start), incumbent.value(end)
            edges[key] = [a, b]
            sat = p.satellite_by_id[key[0]]
            ka, s = self.band_weights(sat)
            minimum[key] = (max(owner.demand[key], owner.min_link_duration_s,
                                owner.min_station_dwell_s) + self.step - 1) // self.step
            high_left[key] = -((owner.high_demand[key] + self.step - 1) // self.step)
            for t in range(a, b):
                links = [p.options[key[0], aid, band, t] for aid, band in selected[key]]
                threshold = owner.high_elevation_threshold(sat, key[1])
                high = int(bool(owner.high_demand[key]) and
                           min(v.elevation_deg for v in links) >= threshold)
                q = sum(round(v.optimization_quality * 1000 * (ka if v.band == "Ka" else s))
                        for v in links)
                samples[key, t] = q, high
                total += q
                count += 1
                high_left[key] += high
        # Keep a validated candidate at each loss level, not just at 5%.
        total_minutes = count
        self.trim_candidates = {}
        stops = {count * bps // 10000 for bps in owner.pareto_losses if bps}
        for _ in range(owner.epsilon_slack):
            best = None
            for key, (a, b) in edges.items():
                if key in self.fixed or b - a <= minimum[key]:
                    continue
                for side, t in enumerate((a, b-1)):
                    if side == 0 and a == 0 and key[0] in owner.initial_state.get("active_satellites", []):
                        continue
                    q, high = samples[key, t]
                    if high <= high_left[key] and q * count < total and (best is None or q < best[0]):
                        best = q, high, key, side
            if best is None:
                break
            q, high, key, side = best
            edges[key][side] += -1 if side else 1
            high_left[key] -= high
            total -= q
            count -= 1
            if total_minutes - count in stops:
                snapshot = {key: tuple(pair) for key, pair in edges.items()}
                self.trim_candidates[count * self.step] = snapshot
                for key, pair in self.windows.items():
                    for var, value in zip(pair, snapshot[key]):
                        domains[var.index].add(value)
        self.trimmed_edges = edges
        for key, pair in self.windows.items():
            for v, value in zip(pair, edges[key]):
                domains[v.index].add(value)

    def add_scores(self, owner, incumbent, deadline):
        """Project the best duration onto endpoint domains before scoring.

        A small probe excludes already-seen time vectors, not receiver choices.
        A timeout leaves a feasible subset. Never claim secondary optimality
        unless the probe proves that the projection is exhaustive.
        """
        p, model = owner.prepared, owner.model
        times = [x for pair in self.windows.values() for x in pair]
        probe = model.clone()
        probe.clear_objective()
        probe.clear_hints()
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        domains = {v.index: set() for v in times}
        witness = incumbent
        layered = owner.pareto_losses[-1] > 0 and owner.epsilon_slack > 0
        large_epsilon = owner.epsilon_slack and (len(self.windows) > 4 or layered)
        if layered:
            # Retain alternatives at the maximum duration before adding trims.
            probe.add(owner.coverage_expr == incumbent.value(owner.coverage_expr))
        for _ in range(32):
            values = [witness.value(v) for v in times]
            for var, value in zip(times, values):
                domains[var.index].add(value)
            self.projections += 1
            if (large_epsilon and not layered) or monotonic() >= deadline:
                break
            probe.add_forbidden_assignments(times, [values])
            solver.parameters.max_time_in_seconds = max(.001, deadline - monotonic())
            status = solver.solve(probe)
            if status == cp_model.INFEASIBLE:
                self.complete_times = True
                break
            if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                break
            witness = solver
        if layered:
            self.baseline_complete_times = self.complete_times
            self.complete_times = False  # relaxed endpoint sets are sampled
        if owner.epsilon_slack and not self.complete_times:
            # Projection may spend all its samples shifting one long run by
            # minutes. Include the boundaries of alternative visibility runs.
            for key, (start, end) in self.windows.items():
                a, b = incumbent.value(start), incumbent.value(end)
                for left, right in self.run_edges[key]:
                    if not large_epsilon or right <= a or left >= b:
                        domains[start.index].add(left)
                        domains[end.index].add(right)
        if large_epsilon:
            self._edge_domains(owner, incumbent, domains)
            if layered and len(self.windows) <= 4:
                # Small models can also explore both ends independently.
                total = incumbent.value(owner.coverage_expr) // self.step
                trims = {1, *(total * bps // 10000 for bps in owner.pareto_losses)}
                for start, end in self.windows.values():
                    a, b = incumbent.value(start), incumbent.value(end)
                    for trim in trims:
                        if a + trim < b:
                            domains[start.index].add(a + trim)
                            domains[end.index].add(b - trim)
        elif owner.epsilon_slack and not self.complete_times:
            # Include minute-scale edge trims even when projection times out.
            # All endpoints still pass the original resource and daily constraints.
            slack = owner.epsilon_slack
            bins = 5
            offsets = {1, slack, *(round(i * slack / bins) for i in range(1, bins))}
            for (sid, day), (start, end) in self.windows.items():
                a, b = incumbent.value(start), incumbent.value(end)
                for delta in offsets:
                    if a + delta < b:
                        domains[start.index].add(a + delta)
                        domains[end.index].add(b - delta)
        for var in times:
            model.add_linear_expression_in_domain(var, cp_model.Domain.from_values(sorted(domains[var.index])))

        def endpoint(var, prefix):
            values = [(t, prefix[t]) for t in sorted(domains[var.index])]
            if len(values) == 1:
                return values[0][1]
            result = model.new_int_var(values[0][1], values[-1][1], "")
            model.add_allowed_assignments([var, result], values)
            return result

        def score(active, start, end, amounts):
            prefix = list(accumulate(amounts, initial=0))
            if not prefix[-1]:
                return 0
            delta = endpoint(end, prefix) - endpoint(start, prefix)
            if isinstance(delta, int):
                return delta * active
            result = model.new_int_var(0, prefix[-1], "")
            model.add(result == delta).only_enforce_if(active)
            model.add(result == 0).only_enforce_if(active.Not())
            return result

        # Same per-minute coefficients as the general model, using prefix sums.
        for (key, aid, band), active in self.receivers.items():
            sid, day = key
            _, horizon = self.bounds[day]
            start, end = self.windows[key]
            ka, s = self.band_weights(p.satellite_by_id[sid])
            weight = ka if band == "Ka" else s
            quality, data = [0] * horizon, [0] * horizon
            for t in range(min(domains[start.index]), max(domains[end.index])):
                opt = p.options.get((sid, aid, band, t))
                if opt is not None:
                    quality[t] = round(opt.optimization_quality * 1000 * weight)
                    data[t] = round(opt.rate_mbps * self.step / 8)
            owner.quality_expr += score(active, start, end, quality)
            owner.data_expr += score(active, start, end, data)

        if large_epsilon and not layered:
            # Validate edge suggestions with the original dishes and all hard
            # constraints. This gives the ratio solver a strong initial value.
            trimmed = copy(owner)
            trimmed.model = model.clone()
            trimmed.model.clear_hints()
            trimmed.model.clear_objective()
            for key, pair in self.windows.items():
                for v, value in zip(pair, self.trimmed_edges[key]):
                    trimmed.model.add(v == value)
            for active in self.receivers.values():
                trimmed.model.add(active == incumbent.value(active))
            seed = cp_model.CpSolver()
            seed.parameters.num_search_workers = 1
            status = self.optimize(trimmed, seed, max(.001, min(.5, owner.deadline - monotonic())))
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                owner.ratio_seed = seed
                owner._set_hint(seed)
