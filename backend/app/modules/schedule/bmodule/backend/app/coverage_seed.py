"""Small interval model for initialising the minute-by-minute coverage solve.

Only proposes a start point. The full CP model must certify it before use.
"""
from collections import defaultdict
from itertools import groupby

from ortools.sat.python import cp_model


def interval_seed(coverage, step_s, guard_minutes, *, upper_bound=False):
    prepared = coverage.prepared
    by_minute = defaultdict(lambda: defaultdict(list))
    locked = set()
    reserved = defaultdict(set)
    for sat, rows in coverage.locked_assignments.items():
        for minute, row in enumerate(rows):
            for antenna, band in (row or {}).get("links", []):
                locked.add((sat, antenna, band, minute))
                pad = guard_minutes[antenna]
                reserved[antenna].update(range(minute - pad, minute + pad + 1))

    for key, option in prepared.options.items():
        sat, antenna, band, minute = key
        if sat in coverage.locked_assignments or minute in reserved[antenna]:
            continue
        state = coverage.initial_state.get("antennas", {}).get(antenna)
        if state and state.get("satellite_id") != sat and minute < guard_minutes[antenna]:
            continue
        by_minute[sat, minute][option.station_id].append((antenna, band))

    if coverage.single_daily_contact:
        return _daily_seed(coverage, step_s, guard_minutes, by_minute, locked, upper_bound)

    # Keep one stable 2Ka+1S combination per station. Where necessary
    # consider a cross-station combination too. Only the seed is restricted.
    windows = defaultdict(list)
    for (sat, minute), stations in by_minute.items():
        groups = list(stations.values())
        if coverage.allow_cross_station and len(groups) > 1:
            groups.append([link for group in groups for link in group])
        for links in groups:
            ka = sorted(link for link in links if link[1] == "Ka")
            s = sorted(link for link in links if link[1] == "S")
            if len(ka) < 2 or not s:
                continue
            # Prefer a dual-band antenna already pointing at this satellite.
            ttc = min(s, key=lambda link: (link[0] not in (ka[0][0], ka[1][0]), link))
            bundle = (ka[0], ka[1], ttc)
            windows[sat, prepared.minute_day[minute], bundle].append(minute)

    model = cp_model.CpModel()
    minimum = (max(coverage.min_link_duration_s, coverage.min_station_dwell_s) + step_s - 1) // step_s
    resources, daily, candidates = defaultdict(list), defaultdict(list), []
    for (sat, day, bundle), minutes in windows.items():
        for _, group in groupby(enumerate(sorted(set(minutes))), key=lambda v: v[1] - v[0]):
            run = [v for _, v in group]
            if len(run) < minimum:
                continue
            first, end = run[0], run[-1] + 1
            use = model.new_bool_var("")
            start = model.new_int_var(first, end - minimum, "")
            size = model.new_int_var(0, len(run), "")
            model.add(size >= minimum * use)
            model.add(size <= len(run) * use)
            finish = model.new_int_var(first, end, "")
            model.add(finish == start + size)
            terminal = prepared.satellite_by_id[sat]
            gap = (terminal.link_setup_s + terminal.link_teardown_s + step_s - 1) // step_s
            resources["sat", sat].append(
                model.new_optional_interval_var(start, size + gap, finish + gap, use, "")
            )
            for antenna in {link[0] for link in bundle}:
                guard = guard_minutes[antenna]
                resources["ant", antenna].append(model.new_optional_interval_var(
                    start, size + guard, finish + guard, use, ""
                ))
            daily[sat, day].append((use, size))
            candidates.append((sat, bundle, use, start, size))
    if not candidates:
        return locked

    for intervals in resources.values():
        model.add_no_overlap(intervals)
    covered, fulfilled, runs = [], [], []
    for key, pairs in daily.items():
        count = sum(use for use, _ in pairs)
        total = sum(size for _, size in pairs)
        cap = coverage.max_station_switches_per_satellite_day
        if cap is not None:
            model.add(count <= cap + 1)
        target = (coverage.demand[key] + step_s - 1) // step_s
        if key in coverage.continuity_constrained_days:
            longest = model.new_int_var(target, prepared.day_minutes[key[1]], "")
            model.add_max_equality(longest, [size for _, size in pairs])
        served = model.new_int_var(0, target, "")
        model.add_min_equality(served, [target, total])
        fulfilled.append(served)
        covered.append(total)
        runs.append(count)

    # First get each satellite its share, then fill spare contact time.
    weight = 1 + len(prepared.minute_day) * len(prepared.satellites)
    model.maximize((weight * sum(fulfilled) + sum(covered)) * 10 - sum(runs))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = min(2.0, coverage.max_solver_seconds / 3)
    solver.parameters.num_search_workers = 2
    solver.parameters.random_seed = 13
    result = solver.solve(model)
    if result not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return set()
    selected = locked.copy()
    for sat, bundle, use, start, size in candidates:
        if solver.value(use):
            left = solver.value(start)
            for minute in range(left, left + solver.value(size)):
                selected.update((sat, antenna, band, minute) for antenna, band in bundle)
    return selected


def _daily_seed(coverage, step_s, guards, by_minute, locked, upper_bound):
    """Maximise shared interval lengths, choosing the three receivers jointly.

    Each receiver must cover the entire interval. A dual-band dish occupies
    one physical resource. The full model checks every proposed minute, and
    can also use seamless handovers where the satellite permits them.
    """
    prepared = coverage.prepared
    windows = defaultdict(lambda: defaultdict(list))
    for (sid, t), stations in by_minute.items():
        for links in stations.values():
            for link in links:
                windows[sid, prepared.minute_day[t]][link].append(t)
    model = cp_model.CpModel()
    resources = defaultdict(list)
    intervals = []
    for (sid, day), seconds in coverage.demand.items():
        if sid in coverage.locked_assignments:
            continue
        started = day in coverage.initial_state.get("started_days", {}).get(sid, [])
        if started and not seconds:
            continue
        required = seconds if started else max(
            seconds, coverage.min_link_duration_s, coverage.min_station_dwell_s
        )
        length = max(1, (required + step_s - 1) // step_s)
        first = prepared.minute_day.index(day)
        end = first + prepared.day_minutes[day]
        if first + length > end:
            return None if upper_bound else set()
        start = model.new_int_var(first, end - length, "")
        finish = model.new_int_var(first + length, end, "")
        size = model.new_int_var(length, end - first, "")
        model.add(finish == start + size)
        if started:
            model.add(start == 0)
        terminal = prepared.satellite_by_id[sid]
        pad = (terminal.link_setup_s + terminal.link_teardown_s + step_s - 1) // step_s
        resources["terminal", sid].append(model.new_interval_var(start, size + pad, finish + pad, ""))
        choices = []
        by_antenna, by_station, by_band = defaultdict(list), defaultdict(list), defaultdict(list)
        for (aid, band), times in windows[sid, day].items():
            for _, group in groupby(enumerate(sorted(times)), key=lambda item: item[1] - item[0]):
                run = [t for _, t in group]
                if len(run) < length:
                    continue
                use = model.new_bool_var("")
                model.add(start >= run[0]).only_enforce_if(use)
                model.add(finish <= run[-1] + 1).only_enforce_if(use)
                by_band[band].append(use)
                by_antenna[aid].append(use)
                by_station[prepared.antenna_by_id[aid].station_id].append(use)
                choices.append((aid, band, use))
        model.add(sum(by_band["Ka"]) == 2)
        model.add(sum(by_band["S"]) == 1)
        if not coverage.allow_cross_station:
            sites = []
            for variables in by_station.values():
                site = model.new_bool_var("")
                model.add_max_equality(site, variables)
                sites.append(site)
            model.add_exactly_one(sites)
        for aid, variables in by_antenna.items():
            use = model.new_bool_var("")
            model.add_max_equality(use, variables)
            guard = guards[aid]
            resources["dish", aid].append(model.new_optional_interval_var(
                start, size + guard, finish + guard, use, ""
            ))
        intervals.append((sid, start, finish, size, choices))
    if not intervals:
        return None if upper_bound else locked
    for group in resources.values():
        model.add_no_overlap(group)
    model.maximize(sum(row[3] for row in intervals))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = min(4.0, max(1.0, coverage.max_solver_seconds / 3))
    solver.parameters.num_search_workers = 2
    solver.parameters.random_seed = 13
    if solver.solve(model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None if upper_bound else set()
    if upper_bound:
        # CP-SAT's proven maximisation bound, never just its incumbent.
        return round(solver.best_objective_bound) * step_s
    selected = locked.copy()
    for sid, start, finish, _, choices in intervals:
        for aid, band, use in choices:
            if solver.value(use):
                selected.update((sid, aid, band, t) for t in range(solver.value(start), solver.value(finish)))
    return selected
