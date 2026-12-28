"""Standalone experiment. Only RF preparation and physical checks are shared with SatOps."""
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
from pymoo.util.nds.non_dominated_sorting import NonDominatedSorting

from .link_coverage_engine import _switch_seconds, link_priority_values, MIN_DAILY_CONTACT_S
from .path_candidates import path_genes
from .relay_intervals import relay_event


@dataclass(frozen=True, slots=True)
class Gene:
    i: int
    start: int
    end: int
    lanes: tuple
    mask: int
    qsum: float
    gb: float
    high: int = 0
    parts: tuple = ()
    events: tuple = ()
    blocks: tuple = ()

    def reservations(self):
        return self.blocks or tuple((aid,self.start,self.end) for aid in dict.fromkeys(x[0] for x in self.lanes))

    def payload(self):
        return self.parts or tuple((aid,band,self.start,self.end) for aid,band in self.lanes)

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
    def __init__(self, owner, partial=False, compact=False):
        self.shortlist = []
        self.partial = partial
        self.penalty = ceil((owner.relay or {}).get("gain_s", 0)/60)
        self.owner = owner
        p = owner.prepared
        self.p = p
        self.keys = [(s.id, d) for d in p.days for s in p.satellites]
        self.n = len(p.satellites)
        self.sids = [sid for sid, _ in self.keys]
        self.bits = {aid: 1 << k for k, aid in enumerate(p.antenna_by_id)}
        if len(self.bits) > 63:
            raise RuntimeError("实验版本最多支持 63 面天线")
        self.rows, self.limits, self.arrays, self.neighbors = [], [], [], []
        self.opp = [p.mode_opportunity.get(k,0) for k in self.keys]
        self.by_dish, self.fixed_bits = [], []
        lanes = defaultdict(dict)
        for (sid, aid, band, t), opt in p.options.items():
            key = (sid, p.minute_day[t])
            lane = (aid, band)
            if lane not in lanes[key]:
                lanes[key][lane] = np.zeros((4, 1440))
            lanes[key][lane][:, t % 1440] = (1, opt.elevation_deg, round(opt.quality, 4),
                                             opt.data_gb_per_minute)
        for i, key in enumerate(self.keys):
            sat = p.satellite_by_id[key[0]]
            target = max(MIN_DAILY_CONTACT_S, owner.daily_requirements.get(key, sat.daily_min_link_s))
            minimum = ceil(max(0 if partial else target, owner.min_link_duration_s, owner.min_station_dwell_s)/60)
            high_s = owner.high_elevation_requirements.get(key, sat.high_elevation_min_duration_s or 0)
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
                        if not partial and h[-1] < high:
                            continue
                        q = np.r_[0., np.cumsum(bands_quality(sat, x[2,w], y[2,w], z[2,w]))]
                        gb = np.r_[0., np.cumsum(x[3,w]+y[3,w]+z[3,w])]
                        cuts = list(endpoints(l,r,minimum))
                        if compact:
                            cuts = [(l,r)]
                        if partial and r-l >= ceil(target/60):
                            if compact:
                                cuts.extend([(l,l+ceil(target/60)),(r-ceil(target/60),r)])
                            else:
                                cuts.extend(endpoints(l,r,ceil(target/60)))
                        if partial:
                            for half in ([(r-l)//2-2] if compact else range((r-l)//2-5, (r-l)//2+1)):
                                if half >= minimum:
                                    cuts.extend([(l,l+half),(r-half,r)])
                        for start, end in dict.fromkeys(cuts):
                            if not partial and h[end-l]-h[start-l] < high:
                                continue
                            genes.append(Gene(i, offset+start, offset+end, (a,b,c), mask,
                                              float(q[end-l]-q[start-l]), float(gb[end-l]-gb[start-l]),
                                              int(h[end-l]-h[start-l])))
            genes.extend(path_genes(owner,lanes[key],i,key,offset,minimum,angle,self.bits,Gene,bands_quality,partial))
            if partial:
                genes.append(Gene(i, offset, offset, (), 0, 0., 0.))
            if not genes:
                raise NoPopulation()
            genes.sort(key=lambda g: (max(0,target-g.length*60),max(0,high-g.high),
                                      self.penalty*len(g.events)-g.length, len(g.events),
                                      -g.qsum,g.mask.bit_count(),g.lanes))
            if compact:
                eligible = [k for k,g in enumerate(genes) if g.length*60>=target]
                self.shortlist.append(sorted(eligible,key=lambda k:
                    (max(0,high-genes[k].high),genes[k].length+self.penalty*len(genes[k].events)))[:128])
            intervals = {}
            for j,g in enumerate(genes):
                for aid,a,b in g.reservations():
                    if aid not in intervals:
                        intervals[aid] = (np.full(len(genes),100000),np.full(len(genes),-100000))
                    intervals[aid][0][j],intervals[aid][1][j] = a,b
            self.by_dish.append(intervals)
            flags = np.array([not g.events for g in genes], dtype=bool)
            self.fixed_bits.append(int.from_bytes(np.packbits(flags,bitorder="little").tobytes(),"little"))
            self.rows.append(genes)
            self.arrays.append(tuple(np.array([getattr(g,k) for g in genes],dtype=np.int64)
                                     for k in ("start", "end", "mask")))
        self.safety = ceil((max(s.link_setup_s for s in p.satellites) +
                            max(s.link_teardown_s for s in p.satellites) +
                            max((max(a.prep_time_s, 360/a.az_slew_deg_s, 90/a.el_slew_deg_s)
                                + a.settle_time_s for a in p.antenna_by_id.values()),default=0))/60)
        self.safety = max(1,self.safety)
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
        if not a.length or not b.length:
            return True
        if b.start < a.start:
            a, b = b, a
        sid, other = self.sids[a.i], self.sids[b.i]
        gap = b.start - a.end
        if sid == other:
            sat = self.p.satellite_by_id[sid]
            if gap == 0:
                return {(x,y) for x,y,_,t in a.payload() if t==a.end} == {
                    (x,y) for x,y,t,_ in b.payload() if t==b.start}
            return gap*60 >= sat.link_teardown_s+sat.link_setup_s
        if not a.mask & b.mask or gap>=self.safety:
            return True
        right = {aid:(l,r) for aid,l,r in b.reservations()}
        for aid,l,r in a.reservations():
            if aid not in right:
                continue
            u,v = right[aid]
            if u>=r:
                if not self.turn_ok(sid,other,r,u,self.bits[aid]):
                    return False
            elif l<v or not self.turn_ok(other,sid,v,l,self.bits[aid]):
                return False
        return True

    def _allowed(self, i, j, index):
        # One bit per complete contact. Only close turns need angle lookups.
        g = self.rows[j][index]
        start, end, masks = self.arrays[i]
        close = (start < g.end+self.safety) & (end > g.start-self.safety)
        if not g.length:
            return (1<<len(start))-1
        if self.sids[i] != self.sids[j]:
            good = np.ones(len(start),dtype=bool)
            boundary = np.zeros(len(start),dtype=bool)
            for aid,l,r in g.reservations():
                if aid not in self.by_dish[i]:
                    continue
                a,b = self.by_dish[i][aid]
                good &= (a>=r)|(b<=l)
                boundary |= (a<r+self.safety)&(b>l-self.safety)
            boundary &= good
        else:
            good = ~close | (masks==0)
            boundary = close & (masks!=0)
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
            if self.opp[i]:
                fair = min(fair,g.length/self.opp[i])
        return (sum(mins), round(sum(round(a/b,4) if b else 0 for a,b in zip(quality,mins))/self.n,7),
                round(fair,7), round(data,3))

    def service(self, plan):
        gap, weakest, missed, high, cost = 0, 10000, 0, 0, 0
        for i,index in enumerate(plan):
            g, key = self.rows[i][index], self.keys[i]
            target = self.owner.demand[key]
            gap += max(0,target-60*g.length)
            if len(self.rows[i]) > 1 and self.opp[i]:
                weakest = min(weakest, g.length*600000//target)
            missed += g.length*60 < target
            high += max(0,self.limits[i][1]-g.high)
            cost += len(g.events)
        return (gap,10000-weakest,missed,high), cost


class NoPopulation(Exception):
    pass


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
    for trial in range(size*100):
        if perf_counter() >= deadline and trial > 0:
            break
        plan = [-1]*len(cat.keys)
        order = sorted(range(len(plan)), key=lambda i: len(cat.rows[i])*rng.uniform(.15,1.5))
        for i in order:
            bits = cat.choices(i, plan)
            if cat.penalty and trial%6==1:
                bits &= cat.fixed_bits[i]
            if not bits:
                break
            plan[i] = (bits & -bits).bit_length()-1 if trial==0 else draw(bits,rng,rng.choice([1,4,16,40]))
        else:
            population[tuple(plan)] = None
            if len(population) == size:
                return np.array(list(population), dtype=int)
    if population:
        return np.array(list(population), dtype=int)
    if cat.partial:
        return np.zeros((1,len(cat.keys)),dtype=int) if all(len(row)==1 for row in cat.rows) else np.array(
            [[len(row)-1 for row in cat.rows]],dtype=int)
    raise NoPopulation()


def reference_directions(n_obj, size):
    # Small simplex lattice, then max-min subsampling including all axes.
    # Avoid pymoo energy's quadratic 10,000-point temporary distance matrix.
    from math import comb
    partitions = 1
    while comb(partitions+n_obj-1,n_obj-1) < size:
        partitions += 1
    grid = get_reference_directions("das-dennis", n_obj, n_partitions=partitions)
    if len(grid) == size:
        return grid
    chosen = list(np.argmax(grid,axis=0))
    distance = np.full(len(grid),np.inf)
    for j in chosen:
        distance = np.minimum(distance,np.sum((grid-grid[j])**2,axis=1))
    while len(chosen)<size:
        j = int(np.argmax(distance))
        chosen.append(j)
        distance = np.minimum(distance,np.sum((grid-grid[j])**2,axis=1))
    return grid[chosen]


def evolve(cat, population, method, generations, seed, deadline, active):
    rng = random.Random(seed)
    size, count = population.shape
    history, scores, service = [], {}, {}
    cross_stats = dict(pairs=0, mixed=0, changed=0)

    class Contacts(Crossover):
        def __init__(self):
            super().__init__(2, 2, prob=1.)

        def _do(self, problem, X, **kwargs):
            children = X.copy()
            for pair in range(X.shape[1]):
                x, y = X[:, pair, :].tolist()
                if rng.random() < .5:
                    left = rng.randrange(count//cat.n)*cat.n
                    block = list(range(left, left+cat.n))
                else:
                    block = rng.sample(range(count), min(count, rng.randint(2, max(2, count//2))))
                for side, (base, donor) in enumerate(((x,y),(y,x))):
                    cross_stats["pairs"] += 1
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
                    if any(a != b and c == a for a,b,c in zip(base,donor,child)) and any(
                            a != b and c == b for a,b,c in zip(base,donor,child)):
                        cross_stats["mixed"] += 1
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
                if child != original:
                    cross_stats["changed"] += 1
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
                service[key] = cat.service(key)
            (gap,weak,miss,high), switches = service[key]
            # One unit of an earlier deficit outranks any later objective.
            penalty = (((gap*10001+weak)*(count+1)+miss)*(1440*count+1)+high)
            v = list(scores[key])
            v[0] = (v[0]-cat.penalty*switches-switches/(12*count+1))/(1440*count+1)
            out["F"] = [2*penalty-v[i] for i in active]

    def capture(alg):
        keys = [tuple(row) for row in alg.pop.get("X").tolist()]
        windows = {tuple((cat.rows[i][j].start,cat.rows[i][j].end)
                         for i,j in enumerate(k)) for k in keys}
        links = {tuple(cat.rows[i][j].lanes for i,j in enumerate(k)) for k in keys}
        points = [scores[k][:3] for k in keys]
        rank0 = NonDominatedSorting().do(alg.pop.get("F"), only_non_dominated_front=True)
        if perf_counter() >= deadline:
            alg.termination.terminate()
        history.append(dict(generation=len(history)+1, evaluated=int(alg.evaluator.n_eval),
                            unique=len(scores), surviving=len(set(keys)), timings=len(windows),
                            bundles=len(links), front=len(rank0), members=keys,
                            points=points, best=max(p[0] for p in points), **cross_stats))

    if size < 3:
        # With one possible chromosome there is no population to evolve.
        points = [(cat.metrics(k),k) for k in map(tuple,population.tolist())]
        priority = min(cat.service(k)[0] for _,k in points)
        points = sorted([(m,k) for m,k in points if cat.service(k)[0]==priority],
                        key=lambda x:x[0][0]-cat.penalty*cat.service(x[1])[1], reverse=True)
        return [dict(generation=1,evaluated=size,unique=size,members=[k for _,k in points],
                     points=[m[:3] for m,_ in points],best=points[0][0][0],front=len(points),
                     surviving=len(points),timings=len(points),bundles=len(points),**cross_stats)], points[:1],0.
    kwargs = dict(pop_size=size, sampling=population.copy(), crossover=Contacts(),
                  mutation=Variation(), eliminate_duplicates=True)
    if method == "nsga2":
        algo = NSGA2(**kwargs)
    elif method == "nsga3":
        directions = reference_directions(len(active),size)
        algo = NSGA3(ref_dirs=directions, **kwargs)
    else:
        raise ValueError(method)
    start = perf_counter()
    minimize(Planning(), algo, ("n_gen",generations), seed=seed, callback=capture,
             copy_algorithm=False, verbose=False)
    elapsed = perf_counter()-start
    # Archive all distinct non-dominated objective vectors across all generations.
    front = []
    priority = min(x[0] for x in service.values())
    candidates = [(k,v) for k,v in scores.items() if service[k][0]==priority]
    def order(item):
        k, v = item
        return (v[0]-cat.penalty*service[k][1],-service[k][1],*(v[idx] for idx in active[1:]))
    # In automatic mode a candidate must earn its extra reservations relative
    # to a fixed witness of the same service rank, if one was found.
    base = max((v[0] for k,v in candidates if not service[k][1]),default=None)
    for k, scores_k in sorted(candidates, key=order, reverse=True):
        if base is not None and cat.penalty and scores_k[0]-cat.penalty*service[k][1] < base and service[k][1]:
            continue
        if any(all(prev[idx] >= scores_k[idx] for idx in active[1:]) for prev,_ in front):
            continue
        front.append((scores_k,k))
    return history, front, elapsed

def _decode(owner, cat, metrics, chromosome, phase):
    owner.continuity_required_days = owner.continuity_constrained_days = set(cat.keys)
    selections, handoffs = {}, []
    for i, k in enumerate(chromosome):
        key = cat.keys[i]
        g = cat.rows[i][k]
        minimum, high, angle = cat.limits[i]
        if g.length and (g.length < minimum or g.start//1440 != i//cat.n or (g.end-1)//1440 != i//cat.n):
            raise RuntimeError("候选计划时段复核失败")
        rows = g.payload()
        for t in range(g.start,g.end):
            samples = [(key[0],aid,band,t) for aid,band,a,b in rows if a<=t<b]
            if sorted(s[2] for s in samples) != ["Ka","Ka","S"]:
                raise RuntimeError("候选路径缺少有效接收天线")
            selections.update(dict.fromkeys(samples,True))
        for old,new,band,t in g.events:
            handoffs.append(relay_event(cat.p,owner.start,key[0],old,new,band,t*60,
                                        ceil(owner.relay["overlap_s"]/60)*60))
        owner.coverage[key] = 60*g.length
        owner.gap[key] = max(0,owner.demand[key]-60*g.length)
        owner.high_coverage[key] = 60*g.high if high else 0
        owner.high_gap[key] = max(0,owner.high_demand[key]-60*g.high)
    plan = owner._build_plan(None, [phase], contacts=selections, status_override="FEASIBLE",
                             complete_override=False)
    if (plan["boundary_validation"]["violations"]
            or plan["metrics"]["total_coverage_s"] != metrics[0]*60
            or any(d["coverage_s"] != d["longest_chain_s"] or
                   (not cat.partial and (d["gap_s"] or d["high_elevation_gap_s"])) for d in plan["days"])):
        raise RuntimeError("候选计划未通过独立建链复核")
    plan["relay_events"] = sorted(handoffs,key=lambda x:x["switch_utc"])
    return plan


def greedy_rescue(owner):
    """Construct a physical witness when the interval solver ran out of time."""
    start = perf_counter()
    cat = Catalogue(owner,partial=True,compact=True)
    owner.nsga_population = owner.nsga_generations = 0
    rng = random.Random(owner.random_seed)
    choices = []
    for trial in range(16):
        plan = [-1]*len(cat.keys)
        order = sorted(range(len(plan)),key=lambda i:len(cat.rows[i])*rng.uniform(.2,1.5))
        for i in order:
            allowed = cat.choices(i, plan)
            if trial%2:
                # Reserve room for other satellites by first filling demand.
                target = owner.demand[cat.keys[i]]
                for k in cat.shortlist[i]:
                    if (allowed>>k)&1 and cat.rows[i][k].length*60>=target:
                        allowed = 1<<k
                        break
            plan[i] = (allowed & -allowed).bit_length()-1
        rank,switches = cat.service(plan)
        metrics = cat.metrics(plan)
        choices.append((rank,cat.penalty*switches-metrics[0],switches,-metrics[1],plan,metrics))
    *_,chromosome,metrics = min(choices)
    phase = dict(objective="path_rescue",status="FEASIBLE",time_s=round(perf_counter()-start,3))
    plan = _decode(owner,cat,metrics,chromosome,phase)
    plan["solver"].update(formulation="greedy_paths",timeout_witness=True,optimizer_mode="recovery")
    plan["optimizer_parameters"]["optimizer_mode"] = "recovery"
    cat.allowed.cache_clear()
    cat.turn_ok.cache_clear()
    return plan


def solve_independent(owner):
    """Run the population directly. No CP model, CP seed, weighted solve or fallback."""
    start = perf_counter()
    deadline = start + owner.baseline_max_solver_seconds
    try:
        cat = Catalogue(owner)
        built = perf_counter()
        pop = initial_population(cat, owner.nsga_population, owner.random_seed, start+.45*(deadline-start))
    except NoPopulation:
        cat = Catalogue(owner, partial=True)
        built = perf_counter()
        pop = initial_population(cat, owner.nsga_population, owner.random_seed, deadline)
    init = perf_counter()
    active = [0]
    if owner.quality_enabled:
        active.append(1)
    if owner.fairness_enabled:
        active.append(2)
    if len(active) < 2:
        raise RuntimeError("独立 NSGA 需要至少两个目标，请开启链路质量或资源均衡。")
    hist, front, evolve_s = evolve(cat, pop, owner.method, owner.nsga_generations,
                                   owner.random_seed, deadline, active)
    last = hist[-1]
    # Retain each survivor's actual schedule once per distinct gene. The UI
    # can inspect any generation without reconstructing or re-solving it.
    genes = {}
    for row in hist:
        row["members"] = [[genes.setdefault((i,k), len(genes)) for i,k in enumerate(key)]
                          for key in row["members"]]
    lookup = []
    for i,k in genes:
        g = cat.rows[i][k]
        routes = [(band,[aid]) for aid,band,a,b in g.payload() if a==g.start]
        for old,new,band,t in g.events:
            for channel,route in routes:
                if channel==band and route[-1]==old:
                    route.append(new)
                    break
        lookup.append([g.start,g.end,*[" → ".join(cat.p.antenna_by_id[x].code for x in path)
                                       for _,path in routes]])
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
        completed_generations=len(hist), completed=len(hist) == owner.nsga_generations,
        evaluations=last["evaluated"], feasible_evaluations=last["evaluated"],
        distinct_plans=last["unique"], reference_directions=len(pop) if owner.method=="nsga3" else 0,
        genotype="relay_paths" if owner.relay else "fixed_contacts", decoder="direct", cp_sat_calls=0,
        path_genes=sum(bool(g.parts) for row in cat.rows for g in row),
        objectives=[("duration","quality","fairness")[i] for i in active],
        frontier_size=len(front), trace=hist, genes=lookup,
        slots=[[cat.p.satellite_by_id[sid].code, day] for sid,day in cat.keys],
        catalogue_size=sum(map(len,cat.rows)), catalogue_s=round(built-start,3),
        initialization_s=round(init-built,3), evolution_s=round(evolve_s,3),
        archive=[s[:3] for s,_ in front],
        representatives=[s[:3] for s,_ in chosen])
    plans = []
    for metrics, chromosome in chosen:
        phase = dict(objective="direct_population", status="FEASIBLE", time_s=round(evolve_s,3),
                     evaluations=last["evaluated"], frontier=len(front))
        plan = _decode(owner,cat,metrics,chromosome,phase)
        plan["solver"].update(formulation="direct_nsga", fairness_value=metrics[2], best_effort=cat.partial,
                              optimizer_mode="direct", variables=len(cat.keys))
        plan["optimizer_parameters"]["optimizer_mode"] = "direct"
        plans.append(plan)
    cat.allowed.cache_clear()
    cat.turn_ok.cache_clear()
    plans[0]["_frontier_plans"] = plans
    return plans[0]

