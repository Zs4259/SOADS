"""Direct schedule-gene NSGA-II/III prototype.

This path is intentionally limited to a 24-hour, single-day, fixed-receiver
interval plan. The evolutionary evaluation uses precomputed link availability
and interval resources; CP-SAT is used only to seed the initial population,
materialise final frontier plans and verify those plans.
"""
from __future__ import annotations

from collections import defaultdict
from math import ceil
from time import monotonic

import numpy as np
from ortools.sat.python import cp_model


def _direct_eligible(owner) -> bool:
    return bool(
        owner.relay is None
        and owner.hours == 24
        and owner.single_daily_contact
        and owner.intervals is not None
        and type(owner.intervals).__name__ == "DailyIntervals"
        and len(owner.prepared.days) == 1
        and owner.seed_solver is not None
        and not owner.initial_state
        and not owner.locked_assignments
        and owner.coverage_phase is not None
    )


def _priority_weights(sat) -> tuple[float, float]:
    priority = getattr(sat, "link_priority", None)
    if priority is None:
        ka1 = ka2 = 2
        s = 1
    else:
        ka1, ka2, s = int(priority.ka1), int(priority.ka2), int(priority.s)
    ka = (ka1 + ka2) / 2.0
    total = 2.0 * ka + s
    if total <= 0:
        return 0.4, 0.2
    return ka / total, s / total


def _switch_seconds(antenna, source, target) -> int:
    delta = abs(source[1] - target[1])
    if antenna.azimuth_min_deg == 0 and antenna.azimuth_max_deg == 360:
        delta = min(delta, 360 - delta)
    return ceil(
        max(
            antenna.prep_time_s,
            delta / antenna.az_slew_deg_s,
            abs(source[0] - target[0]) / antenna.el_slew_deg_s,
        )
        + antenna.settle_time_s
    )


class ScheduleEvaluator:
    def __init__(self, owner):
        self.owner = owner
        self.prepared = owner.prepared
        self.intervals = owner.intervals
        self.keys = [
            (sat.id, day)
            for sat in self.prepared.satellites
            for day in self.prepared.days
        ]
        self.first = {}
        self.span = {}
        for sid, day in self.keys:
            a, b = self.intervals.bounds[day]
            self.first[sid, day] = a
            self.span[sid, day] = b - a
        self.lane = {}
        self.high_required = {
            key: int(owner.high_demand.get(key, 0) or 0)
            for key in self.keys
        }
        self.min_seconds = {
            key: max(
                int(owner.demand.get(key, 0) or 0),
                int(owner.min_link_duration_s),
                int(owner.min_station_dwell_s),
                self.high_required[key],
            )
            for key in self.keys
        }
        self.opportunity = {
            key: float(self.prepared.mode_opportunity.get(key, 0) or 0) * 60.0
            for key in self.keys
        }
        self.coverage_floor = (
            int(owner.coverage_phase.get("value", 0))
            if owner.coverage_phase
            else 0
        )

    def add_bundle_lanes(self, bundle):
        for key, lanes in bundle.items():
            for aid, band in lanes:
                self._lane_data(key, aid, band)

    def _lane_data(self, key, aid, band):
        cache_key = (key, aid, band)
        if cache_key in self.lane:
            return self.lane[cache_key]
        sid, day = key
        sat = self.prepared.satellite_by_id[sid]
        first = self.first[key]
        span = self.span[key]
        qweight = _priority_weights(sat)[0 if band == "Ka" else 1]
        times = self.intervals.availability.get(key, {}).get((aid, band), ())
        mask = 0
        high_mask = 0
        qvals = [0] * span
        dvals = [0] * span
        threshold = self.owner.high_elevation_threshold(sat, day)
        for t in times:
            local = t - first
            if not 0 <= local < span:
                continue
            option = self.prepared.options.get((sid, aid, band, t))
            if option is None:
                continue
            mask |= 1 << local
            qvals[local] = option.optimization_quality * qweight
            dvals[local] = option.data_gb_per_minute
            if option.elevation_deg >= threshold:
                high_mask |= 1 << local
        q, d = [0], [0]
        for i in range(span):
            q.append(q[-1] + qvals[i])
            d.append(d[-1] + dvals[i])
        value = (mask, high_mask, q, d)
        self.lane[cache_key] = value
        return value

    def _bundle_info(self, key, bundle):
        info = []
        for aid, band in bundle:
            info.append((aid, band, *self._lane_data(key, aid, band)))
        return info

    def evaluate(self, x, bundles):
        """Return (F, violation, metrics) for a direct schedule chromosome."""
        n_days = len(self.keys)
        scheduled_minutes = 0
        coverage_s = 0
        quality_sum = 0.0
        data_sum = 0.0
        violation = 0
        antenna_records = defaultdict(list)
        fairness_values = []
        first, span = {k: self.first[k] for k in self.keys}, {k: self.span[k] for k in self.keys}
        for i, key in enumerate(self.keys):
            local_start = int(round(float(x[3 * i])))
            local_end = int(round(float(x[3 * i + 1])))
            bundle_index = int(float(x[3 * i + 2]) * len(bundles[key]))
            bundle_index = max(0, min(len(bundles[key]) - 1, bundle_index))
            bundle = bundles[key][bundle_index]
            length = local_end - local_start
            scheduled_minutes += max(0, length)
            coverage_s += max(0, length) * 60
            if length < 0 or local_start < 0 or local_end > span[key]:
                violation += 1
                continue
            min_seconds = self.min_seconds[key]
            if length * 60 < min_seconds:
                violation += 1
            first_global = first[key]
            range_mask = ((1 << length) - 1) << local_start if length > 0 else 0
            info = self._bundle_info(key, bundle)
            valid_mask = (1 << span[key]) - 1
            high_mask = valid_mask
            for _, _, lmask, lhigh, _, _ in info:
                valid_mask &= lmask
                high_mask &= lhigh
            if range_mask & ~valid_mask:
                violation += 1
            if self.high_required[key]:
                required = ceil(self.high_required[key] / 60)
                if (range_mask & high_mask).bit_count() < required:
                    violation += 1
            if not self.owner.allow_cross_station:
                stations = {
                    self.prepared.antenna_by_id[aid].station_id
                    for aid, _ in bundle
                }
                if len(stations) > 1:
                    violation += 1
            sid = key[0]
            sat = self.prepared.satellite_by_id[sid]
            for aid, band, _, _, qprefix, dprefix in info:
                quality_sum += qprefix[local_end] - qprefix[local_start]
                data_sum += dprefix[local_end] - dprefix[local_start]
            for aid in {aid for aid, _ in bundle}:
                antenna = self.prepared.antenna_by_id[aid]
                service_start = (first_global + local_start) * 60
                service_end = (first_global + local_end) * 60
                pad = sat.link_teardown_s + int(antenna.prep_time_s + antenna.settle_time_s)
                antenna_records[aid].append(
                    (
                        service_start,
                        service_end,
                        service_start - sat.link_setup_s,
                        service_end + pad,
                        sid,
                    )
                )
            opportunity = self.opportunity[key]
            if opportunity > 0:
                fairness_values.append(min(1.0, length * 60 / opportunity))
        if coverage_s < self.coverage_floor:
            violation += 1
        # antenna interval exclusivity and exact inter-satellite turning time
        for aid, rows in antenna_records.items():
            ant = self.prepared.antenna_by_id[aid]
            ordered = sorted(rows, key=lambda row: row[2])
            for left, right in zip(ordered, ordered[1:]):
                if right[2] < left[3]:
                    violation += 1
                if left[4] == right[4]:
                    continue
                required = (
                    self.prepared.satellite_by_id[left[4]].link_teardown_s
                    + self.prepared.satellite_by_id[right[4]].link_setup_s
                    + _switch_seconds(
                        ant,
                        self.prepared.angles[left[4], ant.station_id][left[1] // 60],
                        self.prepared.angles[right[4], ant.station_id][right[0] // 60],
                    )
                )
                if right[0] - left[1] < required:
                    violation += 1
        avg_quality = quality_sum / scheduled_minutes if scheduled_minutes else 0.0
        fairness = min(fairness_values) if fairness_values else 1.0
        if self.owner.fairness_enabled:
            fairness = fairness if fairness_values else 0.0
        else:
            fairness = 0.5
        values = {
            2: -avg_quality if self.owner.quality_enabled else 0.0,
            3: -fairness,
            4: -data_sum,
        }
        return [values[index] for index in self._active], violation, {
            "coverage_s": coverage_s,
            "average_quality": avg_quality,
            "fairness": fairness,
            "data_volume_gb": data_sum,
        }

    def set_active(self, active):
        self._active = list(active)


def solve_schedule_nsga(owner, method: str):
    if not _direct_eligible(owner):
        return None
    if owner.nsga_population <= 0 or owner.nsga_generations <= 0:
        return None
    from pymoo.algorithms.moo.nsga2 import NSGA2
    from pymoo.algorithms.moo.nsga3 import NSGA3
    from pymoo.core.population import Population
    from pymoo.core.problem import ElementwiseProblem
    from pymoo.core.sampling import Sampling
    from pymoo.optimize import minimize
    from pymoo.util.ref_dirs import get_reference_directions

    intervals = owner.intervals
    keys = [(sat.id, day) for sat in owner.prepared.satellites for day in owner.prepared.days]
    active = [4]
    if owner.quality_enabled:
        active.append(2)
    if owner.fairness_enabled:
        active.append(3)
    active.sort()

    def extract(solver):
        gene = []
        for key in keys:
            start_var, end_var = intervals.windows[key]
            start, end = int(solver.value(start_var)), int(solver.value(end_var))
            first = intervals.bounds[key[1]][0]
            lanes = []
            for (owner_key, aid, band), flag in intervals.receivers.items():
                if owner_key == key and solver.value(flag):
                    lanes.append((aid, band))
            if sorted(band for _, band in lanes) != ["Ka", "Ka", "S"]:
                return None
            gene.append((start - first, end - first, tuple(sorted(lanes))))
        return tuple(gene)

    # Initial population: the CP-SAT coverage solution plus preference seeds.
    # These are seeding only; all evolutionary evaluations are direct.
    seed_solvers = [owner.seed_solver]
    seed_limit = min(owner.nsga_population, 12)
    rng = np.random.default_rng(owner.random_seed)
    for _ in range(1, seed_limit):
        weights = {
            "demand": 0.05 + 1.95 * float(rng.random()),
            "coverage": 0.05 + 1.95 * float(rng.random()),
            "fairness": 0.05 + 1.95 * float(rng.random()),
            "quality": 0.05 + 1.95 * float(rng.random()),
            "stability": 0.05 + 1.95 * float(rng.random()),
            "data": 0.05 + 1.95 * float(rng.random()),
        }
        remaining = (owner.deadline - monotonic()) if owner.deadline else 1.0
        if remaining <= .02:
            break
        solver, phase = owner._solve_weighted(weights, max_time=min(.35, remaining * .1))
        if owner.last_status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            seed_solvers.append(solver)

    seed_genes = []
    bundles = defaultdict(list)
    for solver in seed_solvers:
        gene = extract(solver)
        if gene is None:
            continue
        seed_genes.append(gene)
        for key, (_, _, bundle) in zip(keys, gene):
            if bundle not in bundles[key]:
                bundles[key].append(bundle)
    if not seed_genes:
        return None
    # Also retain the selected bundle of the CP-SAT coverage solution.
    evaluator = ScheduleEvaluator(owner)
    for key in keys:
        for bundle in bundles[key]:
            evaluator.add_bundle_lanes({key: bundle})
    evaluator.set_active(active)
    coverage_min = evaluator.coverage_floor

    def gene_to_x(gene):
        values = []
        for key, (start, end, bundle) in zip(keys, gene):
            index = bundles[key].index(bundle)
            n = len(bundles[key])
            values.extend([
                float(start),
                float(end),
                (index + 0.5) / n if n else 0.0,
            ])
        return np.asarray(values, dtype=float)

    def decode(x):
        gene = []
        for i, key in enumerate(keys):
            start = int(round(float(x[3 * i])))
            end = int(round(float(x[3 * i + 1])))
            n = len(bundles[key])
            index = int(float(x[3 * i + 2]) * n)
            index = max(0, min(n - 1, index))
            gene.append((start, end, bundles[key][index]))
        return tuple(gene)

    seed_x = [gene_to_x(gene) for gene in seed_genes]
    while len(seed_x) < owner.nsga_population:
        seed_x.append(seed_x[len(seed_x) % len(seed_genes)].copy())

    class ScheduleSampling(Sampling):
        def do(self, problem, n_samples, **kwargs):
            return Population.new("X", np.asarray(seed_x[:n_samples], dtype=float))

    bounds = []
    for key in keys:
        span = intervals.bounds[key[1]][1] - intervals.bounds[key[1]][0]
        bounds.extend([(0.0, float(span)), (0.0, float(span)), (0.0, 1.0)])
    xl = np.asarray([item[0] for item in bounds])
    xu = np.asarray([item[1] for item in bounds])
    owner.evolution = {
        "population": owner.nsga_population,
        "generations": owner.nsga_generations,
        "completed_generations": 0,
        "evaluations": 0,
        "feasible_evaluations": 0,
        "completed": False,
        "reference_directions": owner.nsga_population if method == "nsga3" else 0,
        "genotype": "schedule_genes",
        "decoder": "direct",
        "objectives": [["gap", "duration", "quality", "fairness", "data", "starts"][i] for i in active],
        "trace": [],
    }
    archive = {}
    feasible_found = []

    def dominates(left, right):
        return all(a <= b for a, b in zip(left, right)) and any(a < b for a, b in zip(left, right))

    class ScheduleProblem(ElementwiseProblem):
        def __init__(self):
            super().__init__(n_var=3 * len(keys), n_obj=len(active), n_ieq_constr=1, xl=xl, xu=xu)

        def _evaluate(self, x, out, *args, **kwargs):
            if owner.deadline and monotonic() >= owner.deadline:
                raise BudgetExpired()
            owner.evolution["evaluations"] += 1
            gene = decode(x)
            F, violation, _ = evaluator.evaluate(x, bundles)
            out["F"] = np.asarray(F, dtype=float)
            out["G"] = np.asarray([float(violation)])
            if violation == 0:
                owner.evolution["feasible_evaluations"] += 1
                key = tuple(round(float(v), 6) for v in F)
                if key not in archive:
                    archive[key] = {"gene": gene, "F": tuple(F)}

    class BudgetExpired(Exception):
        pass

    def completed_generation(algo):
        owner.evolution["completed_generations"] = int(algo.n_gen)
        if owner.optimizer_mode == "research":
            best = list(archive.values())
            owner.evolution["trace"].append({
                "generation": int(algo.n_gen),
                "evaluations": owner.evolution["evaluations"],
                "frontier_size": len(best),
                "best_quality": max((-v["F"][active.index(2)] for v in best), default=None)
                if 2 in active else None,
                "best_fairness": max((-v["F"][active.index(3)] for v in best), default=None)
                if 3 in active else None,
                "best_data_gb": max((-v["F"][active.index(4)] for v in best), default=None)
                if 4 in active else None,
            })

    if method == "nsga3":
        n = len(active)
        partitions = 2
        from math import comb
        while comb(partitions + n - 1, n - 1) < owner.nsga_population:
            partitions += 1
        ref_dirs = get_reference_directions("das-dennis", n, n_partitions=partitions)
        if len(ref_dirs) > owner.nsga_population:
            keep = np.linspace(0, len(ref_dirs) - 1, num=owner.nsga_population).round().astype(int)
            ref_dirs = ref_dirs[keep]
        elif len(ref_dirs) < owner.nsga_population:
            extra = rng.dirichlet(np.ones(n), size=owner.nsga_population - len(ref_dirs))
            ref_dirs = np.vstack([ref_dirs, extra])
        owner.evolution["reference_directions"] = len(ref_dirs)
        algorithm = NSGA3(pop_size=owner.nsga_population, ref_dirs=ref_dirs,
                          sampling=ScheduleSampling())
    else:
        algorithm = NSGA2(pop_size=owner.nsga_population, sampling=ScheduleSampling())
    try:
        minimize(ScheduleProblem(), algorithm, ("n_gen", owner.nsga_generations),
                 seed=owner.random_seed, callback=completed_generation,
                 verbose=False, save_history=False)
    except BudgetExpired:
        pass
    owner.evolution["completed"] = (
        owner.evolution["completed_generations"] == owner.nsga_generations
    )
    if not archive:
        return None
    front = list(archive.values())
    front = [
        item for item in front
        if not any(dominates(other["F"], item["F"]) and other["F"] != item["F"] for other in front)
    ]
    front.sort(key=lambda item: item["F"])
    front = front[:24]

    def materialise(gene):
        clone = owner.model.Clone()
        clone.ClearObjective()
        for key, (start, end, bundle) in zip(keys, gene):
            first = intervals.bounds[key[1]][0]
            start_var, end_var = intervals.windows[key]
            clone.Add(start_var == first + start)
            clone.Add(end_var == first + end)
            selected = set(bundle)
            for (owner_key, aid, band), flag in intervals.receivers.items():
                if owner_key == key:
                    clone.Add(flag == (1 if (aid, band) in selected else 0))
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.max_time_in_seconds = 2.0
        status = solver.solve(clone)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return None
        return solver

    owner.frontier_entries = []
    last_solver = None
    for item in front:
        solver = materialise(item["gene"])
        if solver is None:
            continue
        last_solver = solver
        owner.frontier_entries.append({
            "solver": solver,
            "status": "FEASIBLE",
            "complete": False,
            "phase": {
                "objective": "nsga_schedule",
                "method": method,
                "population": owner.nsga_population,
                "generations": owner.nsga_generations,
                "evaluations": owner.evolution["evaluations"],
                "frontier": 1,
                "status": "FEASIBLE",
            },
            "weights": None,
            "coefficients": None,
            "objective_scale": None,
        })
    if not owner.frontier_entries:
        return None
    owner.last_status = cp_model.FEASIBLE
    owner.good_status = cp_model.FEASIBLE
    return last_solver, [{
        "objective": "nsga_schedule",
        "method": method,
        "population": owner.nsga_population,
        "generations": owner.nsga_generations,
        "evaluations": owner.evolution["evaluations"],
        "frontier": len(owner.frontier_entries),
        "status": "FEASIBLE",
    }]
