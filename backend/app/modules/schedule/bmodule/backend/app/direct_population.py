"""Direct NSGA-II/III for fixed daily contacts, with no CP-SAT seeding or decoding."""
from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from math import ceil
from time import perf_counter

import numpy as np
from pymoo.algorithms.moo.nsga2 import NSGA2
from pymoo.algorithms.moo.nsga3 import NSGA3
from pymoo.core.crossover import Crossover
from pymoo.core.mutation import Mutation
from pymoo.core.problem import ElementwiseProblem
from pymoo.optimize import minimize
from pymoo.util.ref_dirs import get_reference_directions

from .link_coverage_engine import _switch_seconds, link_priority_values, MIN_DAILY_CONTACT_S


@dataclass(frozen=True, slots=True)
class Gene:
    i: int
    start: int
    end: int
    lanes: tuple
    mask: int
    qsum: float
    gb: float

    @property
    def length(self):
        return self.end - self.start


def bands_quality(sat, qa, qb, qs):
    a, b, s = link_priority_values(sat)
    if a+b+s == 0:
        return np.zeros_like(qa)
    return (np.maximum(qa, qb)*max(a, b) + np.minimum(qa, qb)*min(a, b) + s*qs)/(a+b+s)


def endpoints(first, last, minimum):
    # Discrete catalogue, not an exhaustive enumeration of minute pairs.
    yield first, last
    spare = last - first - minimum
    for trim in sorted({1, 3, 6, 12, 25, 45, 60, spare//2, spare}):
        if 0 < trim <= spare:
            yield first + trim, last
            yield first, last - trim
            if trim > 1:
                yield first + trim//2, last - (trim-trim//2)


class Catalogue:
    def __init__(self, owner):
        p = owner.prepared
        self.p = p
        self.keys = [(s.id, d) for d in p.days for s in p.satellites]
        self.n = len(p.satellites)
        self.sids = [sid for sid, _ in self.keys]
        self.bits = {aid: 1 << k for k, aid in enumerate(p.antenna_by_id)}
        if len(self.bits) > 63:
            raise RuntimeError("固定天线独立 NSGA 最多支持 63 面天线")
        self.rows, self.limits, self.arrays, self.neighbors = [], [], [], []
        # Missing entries mean no 2Ka+1S opportunity for that satellite-day.
        # Let the window check below report the affected satellite and date.
        self.opp = [p.mode_opportunity.get(k, 0) for k in self.keys]
        lanes = defaultdict(dict)
        for (sid, aid, band, t), opt in p.options.items():
            key = (sid, p.minute_day[t])
            lane = (aid, band)
            if lane not in lanes[key]:
                lanes[key][lane] = np.zeros((4, 1440))
            lanes[key][lane][:, t % 1440] = (1, opt.elevation_deg, round(opt.quality if owner.high_elevation_enabled else opt.optimization_quality, 4),
                                             opt.data_gb_per_minute)
        for i, key in enumerate(self.keys):
            sat = p.satellite_by_id[key[0]]
            target = max(MIN_DAILY_CONTACT_S, owner.daily_requirements.get(key, sat.daily_min_link_s))
            minimum = ceil(max(target, owner.min_link_duration_s, owner.min_station_dwell_s)/60)
            high_s = owner.high_elevation_requirements.get(key, getattr(sat, "high_elevation_min_duration_s", 0) or 0)
            angle = owner.high_elevation_threshold(sat, key[1])
            owner.demand[key] = target
            owner.high_demand[key] = high_s
            high = ceil(high_s/60)
            self.limits.append((minimum, high, angle))
            genes = []
            offset = (i//self.n)*1440
            valid = {k: v for k, v in lanes[key].items() if v[0].sum() >= minimum}
            ka = sorted(k for k in valid if k[1] == "Ka")
            for a, b in combinations(ka, 2):
                for c in sorted(k for k in valid if k[1] == "S"):
                    if not owner.allow_cross_station and len({
                            p.antenna_by_id[lane[0]].station_id for lane in (a,b,c)}) > 1:
                        continue
                    x, y, z = valid[a], valid[b], valid[c]
                    ok = (x[0]*y[0]*z[0]).astype(bool)
                    edges = np.flatnonzero(np.diff(np.r_[False, ok, False])).reshape(-1, 2)
                    mask = self.bits[a[0]] | self.bits[b[0]] | self.bits[c[0]]
                    for l, r in edges.tolist():
                        if r-l < minimum:
                            continue
                        w = slice(l, r)
                        h = np.r_[0, np.cumsum(np.minimum(np.minimum(x[1,w], y[1,w]), z[1,w]) >= angle)]
                        if h[-1] < high:
                            continue
                        q = np.r_[0., np.cumsum(bands_quality(sat, x[2,w], y[2,w], z[2,w]))]
                        gb = np.r_[0., np.cumsum(x[3,w]+y[3,w]+z[3,w])]
                        for start, end in endpoints(l, r, minimum):
                            if h[end-l]-h[start-l] < high:
                                continue
                            genes.append(Gene(i, offset+start, offset+end, (a,b,c), mask,
                                              float(q[end-l]-q[start-l]), float(gb[end-l]-gb[start-l])))
            if not genes:
                raise RuntimeError(f"{sat.code} 在 {key[1]} 没有符合建链时长和高仰角要求的固定天线组合")
            genes.sort(key=lambda g: (-g.length, -g.qsum, g.mask.bit_count(), g.lanes))
            self.rows.append(genes)
            self.arrays.append(tuple(np.array([getattr(g,k) for g in genes],dtype=np.int64)
                                     for k in ("start", "end", "mask")))
        self.safety = ceil((max(s.link_setup_s for s in p.satellites) +
                            max(s.link_teardown_s for s in p.satellites) +
                            max(max(a.prep_time_s, 360/a.az_slew_deg_s, 90/a.el_slew_deg_s)
                                + a.settle_time_s for a in p.antenna_by_id.values()))/60)
        # If a third contact fits inside a guard, pairwise checks are too restrictive.
        if self.safety >= min(row[0] for row in self.limits):
            raise RuntimeError("换星保护时间过长，超出独立 NSGA 支持范围。")
        bounds = [(int(s.min()), int(e.max())) for s,e,_ in self.arrays]
        for i,(s,e) in enumerate(bounds):
            self.neighbors.append([j for j,(u,v) in enumerate(bounds)
                                   if i != j and u < e+self.safety and v > s-self.safety])
        self.allowed = lru_cache(maxsize=64000)(self._allowed)
        self.turn_ok = lru_cache(maxsize=64000)(self._turn_ok)

    def _turn_ok(self, src, dst, stop, start, common):
        p = self.p
        overhead = p.satellite_by_id[src].link_teardown_s + p.satellite_by_id[dst].link_setup_s
        for aid, bit in self.bits.items():
            if not (common & bit):
                continue
            ant = p.antenna_by_id[aid]
            turn = _switch_seconds(ant, p.angles[src,ant.station_id][stop],
                                   p.angles[dst,ant.station_id][start])
            if (start-stop)*60 < overhead + turn:
                return False
        return True

    def compatible(self, a, b):
        if b.start < a.start:
            a, b = b, a
        sid, other = self.sids[a.i], self.sids[b.i]
        gap = b.start - a.end
        if sid == other:
            sat = self.p.satellite_by_id[sid]
            return a.lanes == b.lanes if gap == 0 else gap*60 >= sat.link_teardown_s+sat.link_setup_s
        common = a.mask & b.mask
        return not common or gap >= self.safety or (gap >= 0 and
            self.turn_ok(sid, other, a.end, b.start, common))

    def _allowed(self, i, j, index):
        # One bit per complete contact. Only close turns need angle lookups.
        g = self.rows[j][index]
        start, end, masks = self.arrays[i]
        close = (start < g.end+self.safety) & (end > g.start-self.safety)
        if self.sids[i] != self.sids[j]:
            close &= (masks & g.mask) != 0
        good = ~close
        boundary = close & ((end <= g.start) | (start >= g.end))
        for k in np.flatnonzero(boundary).tolist():
            good[k] = self.compatible(self.rows[i][k], g)
        return int.from_bytes(np.packbits(good, bitorder="little").tobytes(), "little")

    def choices(self, i, plan):
        bits = (1 << len(self.rows[i])) - 1
        for j in self.neighbors[i]:
            if plan[j] >= 0:
                bits &= self.allowed(i, j, plan[j])
                if not bits:
                    break
        return bits

    def metrics(self, plan):
        mins = [0]*self.n
        quality = [0.]*self.n
        fair = 1.
        data = 0.
        for i, index in enumerate(plan):
            g = self.rows[i][index]
            mins[i%self.n] += g.length
            quality[i%self.n] += g.qsum
            data += g.gb
            fair = min(fair, g.length/self.opp[i])
        return (sum(mins), round(sum(round(a/b,4) for a,b in zip(quality,mins))/self.n,7),
                round(fair,7), round(data,3))


def draw(bits, rng, breadth):
    if rng.random() < .07:
        # Sample throughout the catalogue, including shorter, higher quality links.
        tail = bits >> rng.randrange(bits.bit_length())
        offset = bits.bit_length()-tail.bit_length()
        return offset + (tail & -tail).bit_length()-1
    for _ in range(rng.randrange(breadth)):
        if not bits & (bits-1):
            break
        bits &= bits-1
    return (bits & -bits).bit_length()-1


def initial_population(cat, size, seed, deadline):
    rng = random.Random(seed)
    population = {}
    for _ in range(size*100):
        if perf_counter() >= deadline:
            break
        plan = [-1]*len(cat.keys)
        order = sorted(range(len(plan)), key=lambda i: len(cat.rows[i])*rng.uniform(.15,1.5))
        for i in order:
            bits = cat.choices(i, plan)
            if not bits:
                break
            plan[i] = draw(bits, rng, rng.choice([1,4,16,40]))
        else:
            population[tuple(plan)] = None
            if len(population) == size:
                return np.array(list(population), dtype=int)
    raise RuntimeError(f"初始种群只构造出 {len(population)} 个不同计划，目标 {size} 个。请减小种群或增加时限。")


def evolve(cat, population, method, generations, seed, deadline, active):
    rng = random.Random(seed)
    size, count = population.shape
    scores = {}
    stats = {"completed_generations": 0, "evaluations": 0}

    class Contacts(Crossover):
        def __init__(self):
            super().__init__(2, 2, prob=1.)

        def _do(self, problem, X, **kwargs):
            children = X.copy()
            for pair in range(X.shape[1]):
                x, y = X[:, pair, :].tolist()
                if rng.random() < .5 or count == 1:
                    left = rng.randrange(count//cat.n)*cat.n
                    block = list(range(left, left+cat.n))
                else:
                    block = rng.sample(range(count), rng.randint(2, max(2, count//2)))
                for side, (base, donor) in enumerate(((x,y),(y,x))):
                    child = base.copy()
                    for i in block:
                        child[i] = -1
                    # Copy real genes when compatible. Repair conflicting slots
                    # without shifting or discarding already accepted contacts.
                    for i in block:
                        if all(child[j] < 0 or cat.compatible(cat.rows[i][donor[i]],cat.rows[j][child[j]])
                               for j in cat.neighbors[i]):
                            child[i] = donor[i]
                    for i in block:
                        if child[i] < 0:
                            bits = cat.choices(i, child)
                            if not bits:
                                child = base
                                break
                            child[i] = draw(bits, rng, 5)
                    children[side,pair] = child
            return children

    class Variation(Mutation):
        def __init__(self):
            super().__init__(prob=1.)

        def _do(self, problem, X, **kwargs):
            out = X.copy()
            for row, original in enumerate(X.tolist()):
                child = original.copy()
                first = rng.randrange(count)
                others = cat.neighbors[first]
                block = [first]+rng.sample(others, min(len(others),rng.randrange(4)))
                for i in block:
                    child[i] = -1
                for i in block:
                    bits = cat.choices(i, child)
                    if not bits:
                        child = original
                        break
                    alt = bits & ~(1 << original[i])
                    if i == first and alt and rng.random() < .55:
                        bits = alt
                    child[i] = draw(bits, rng, rng.choice([1,1,1,4,12,32]))
                out[row] = child
            return out

    class Planning(ElementwiseProblem):
        def __init__(self):
            super().__init__(n_var=count, n_obj=len(active), vtype=int, xl=np.zeros(count),
                             xu=np.array([len(row)-1 for row in cat.rows]))

        def _evaluate(self, x, out, *args, **kwargs):
            key = tuple(x.tolist())
            if key not in scores:
                if any(not cat.compatible(cat.rows[i][key[i]], cat.rows[j][key[j]])
                       for i in range(count) for j in cat.neighbors[i] if j < i):
                    raise RuntimeError("个体存在天线冲突，已停止本次求解。")
                scores[key] = cat.metrics(key)
            out["F"] = [-scores[key][i] for i in active]

    def capture(alg):
        stats["completed_generations"] = int(alg.n_gen)
        stats["evaluations"] = int(alg.evaluator.n_eval)
        if perf_counter() >= deadline:
            alg.termination.terminate()

    kwargs = dict(pop_size=size, sampling=population.copy(), crossover=Contacts(),
                  mutation=Variation(), eliminate_duplicates=True)
    if method == "nsga2":
        algo = NSGA2(**kwargs)
    elif method == "nsga3":
        directions = (get_reference_directions("das-dennis", 3, n_partitions=10)
                      if len(active) == 3 and size == 66 else
                      get_reference_directions("energy", len(active), size, seed=seed))
        algo = NSGA3(ref_dirs=directions, **kwargs)
    else:
        raise ValueError(method)
    start = perf_counter()
    minimize(Planning(), algo, ("n_gen",generations), seed=seed, callback=capture,
             copy_algorithm=False, verbose=False)
    elapsed = perf_counter()-start
    # Archive all distinct non-dominated objective vectors across all generations.
    front = []
    for k, scores_k in sorted(scores.items(), key=lambda item:tuple(item[1][idx] for idx in active), reverse=True):
        if any(all(prev[idx] >= scores_k[idx] for idx in active[1:]) for prev,_ in front):
            continue
        front.append((scores_k,k))
    stats["distinct_plans"] = len(scores)
    return stats, front, elapsed


def solve_independent(owner):
    """Run the population directly. No CP model, CP seed, weighted solve or fallback."""
    start = perf_counter()
    deadline = start + owner.baseline_max_solver_seconds
    active = [0]
    if owner.quality_enabled:
        active.append(1)
    if owner.fairness_enabled:
        active.append(2)
    if len(active) < 2:
        raise RuntimeError("独立 NSGA 需要至少两个目标，请开启链路质量或资源均衡。")
    cat = Catalogue(owner)
    built = perf_counter()
    pop = initial_population(cat, owner.nsga_population, owner.random_seed, deadline)
    init = perf_counter()
    try:
        stats, front, evolve_s = evolve(cat, pop, owner.method, owner.nsga_generations,
                                        owner.random_seed, deadline, active)
    finally:
        cat.allowed.cache_clear()
        cat.turn_ok.cache_clear()
    # Keep the best observed duration, plus diverse quality and fairness choices.
    chosen = [front[0]]
    for col in active[1:]:
        point = max(front, key=lambda pair: (pair[0][col], pair[0][0]))
        if point not in chosen:
            chosen.append(point)
    if len(chosen) < 3 and len(front) > len(chosen):
        mid = front[len(front)//2]
        if mid not in chosen:
            chosen.append(mid)
    owner.evolution = dict(
        population=len(pop), generations=owner.nsga_generations,
        **stats, completed=stats["completed_generations"] == owner.nsga_generations,
        feasible_evaluations=stats["evaluations"],
        reference_directions=len(pop) if owner.method=="nsga3" else 0,
        genotype="fixed_contacts", decoder="direct", cp_sat_calls=0,
        objectives=[("duration","quality","fairness")[i] for i in active],
        frontier_size=len(front),
        catalogue_size=sum(map(len,cat.rows)), catalogue_s=round(built-start,3),
        initialization_s=round(init-built,3), evolution_s=round(evolve_s,3),
        representatives=[s[:3] for s,_ in chosen])
    plans = []
    owner.continuity_required_days = set(cat.keys)
    owner.continuity_constrained_days = set(cat.keys)
    for metrics, chromosome in chosen:
        selections = {}
        for i, k in enumerate(chromosome):
            key = cat.keys[i]
            g = cat.rows[i][k]
            minimum, high, angle = cat.limits[i]
            if g.length < minimum or g.start//1440 != i//cat.n or (g.end-1)//1440 != i//cat.n:
                raise RuntimeError("候选计划时段复核失败")
            high_count = 0
            for t in range(g.start, g.end):
                samples = [(key[0], aid, band, t) for aid,band in g.lanes]
                high_count += min(cat.p.options[s].elevation_deg for s in samples) >= angle
                selections.update(dict.fromkeys(samples, True))
            if high_count < high:
                raise RuntimeError("候选计划高仰角时长不足")
            owner.coverage[key] = 60*g.length
            owner.gap[key] = 0
            owner.high_coverage[key] = 60*high_count if high else 0
            owner.high_gap[key] = 0
        phase = dict(objective="direct_population", status="FEASIBLE", time_s=round(evolve_s,3),
                     evaluations=stats["evaluations"], frontier=len(front))
        plan = owner._build_plan(None, [phase], contacts=selections, status_override="FEASIBLE",
                                 complete_override=False)
        if (plan["boundary_validation"]["violations"]
                or plan["metrics"]["total_coverage_s"] != metrics[0]*60
                or any(d["coverage_s"] != d["longest_chain_s"] or d["gap_s"]
                       or d["high_elevation_gap_s"] for d in plan["days"])):
            raise RuntimeError("候选计划未通过独立建链复核")
        plan["solver"].update(formulation="direct_nsga", fairness_value=metrics[2],
                              optimizer_mode="direct", variables=len(cat.keys))
        plan["optimizer_parameters"]["optimizer_mode"] = "direct"
        plans.append(plan)
    plans[0]["_frontier_plans"] = plans
    return plans[0]
