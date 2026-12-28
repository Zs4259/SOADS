"""Budgeted ε-constraint sampling over duration, mean quality and fairness."""
from dataclasses import dataclass
from time import monotonic

from ortools.sat.python import cp_model

from .epsilon_grid import duration_layers, grid, scan_order


@dataclass
class Point:
    solver: object
    seconds: int
    integral: int          # weighted quality in thousandths, summed over minutes
    fairness: int          # minimum opportunity ratio, thousandths
    mb: int
    phase: dict

    @property
    def ppm(self):
        return self.integral * 60000 // max(1, self.seconds)


def measure(m, solver, phase):
    seconds = solver.value(m.coverage_expr)
    if solver is m.seed_solver and m.intervals:
        # The duration witness predates the prefix-sum variables. Looking
        # those up in its CpSolver response would access nonexistent values.
        weights = {s.id: m.intervals.band_weights(s) for s in m.prepared.satellites}
        integral = mb = 0
        for key in m.intervals.selections(solver):
            opt = m.prepared.options[key]
            integral += round(opt.optimization_quality * 1000 * weights[key[0]][key[2] == "S"])
            mb += round(opt.rate_mbps * 60 / 8)
    else:
        integral, mb = solver.value(m.quality_expr), solver.value(m.data_expr)
    return Point(solver, seconds, integral, m._attained_fairness(solver), mb, phase)


def representative_indices(vectors, limit=7):
    """Retain the ideal-distance recommendation and all four extreme points.
    Then fill remaining UI slots by max-min distance on normalized objectives.
    """
    if len(vectors) <= limit:
        return list(range(len(vectors)))
    columns = list(zip(*vectors))
    normalized = [tuple((v-min(c))/(max(c)-min(c)) if max(c)>min(c) else 1.
                        for v,c in zip(row,columns)) for row in vectors]

    def dist(a,b):
        return sum((x-y)**2 for x,y in zip(a,b))

    remaining = range(len(vectors))
    chosen = {min(remaining, key=lambda i: dist(normalized[i], (1.,)*4))}
    for c in columns:
        chosen.add(c.index(max(c)))
    while len(chosen) < limit:
        chosen.add(max((i for i in remaining if i not in chosen),
                       key=lambda i: min(dist(normalized[i],normalized[j]) for j in chosen)))
    return sorted(chosen)


class Scan:
    def __init__(self, m):
        self.m = m
        self.base = int(m.coverage_phase["value"])
        self.layers = duration_layers(self.base, m.pareto_losses)
        self.points = [measure(m, m.seed_solver, {"objective": "coverage_anchor",
                               "maximize": "coverage", "status": m.coverage_phase["status"]})]
        self.proofs = []
        # Two payload Ka receivers per minute, including in relay mode.
        # If a witness attains this bound it also proves the data optimum
        # for every cell it satisfies, across duration layers.
        if m.coverage_phase["status"] == "OPTIMAL":
            ceiling = 2 * m._max_rate_units * (self.base // 60)
            if self.points[0].mb == ceiling:
                self.proofs.append((0,0,0,self.points[0]))
        self.infeasible = []
        self.rows = []
        self.calls = 0
        self.trim_checks = 0
        self.end = m.deadline or monotonic() + m.max_solver_seconds

    def prepare_trims(self):
        # Fixing a proposed trim is only a cheap way to obtain an incumbent.
        # Every witness still passes the full CP model and the actual turn check.
        m = self.m
        candidates = getattr(m.intervals, "trim_candidates", {})
        if not candidates:
            return
        choices = {k:m.seed_solver.value(v) for k,v in m.intervals.receivers.items()}
        for duration, endpoints in candidates.items():
            if monotonic() >= self.end:
                break
            self.trim_checks += 1
            solver = m.intervals._check_assignment(m, duration, endpoints, choices)
            if solver is not None:
                self.points.append(measure(m, solver, {"objective":"edge_trim", "status":"FEASIBLE",
                                                       "coverage_floor_s":duration}))

    def pool(self, floor, q=0, f=0):
        return [p for p in self.points if p.seconds >= floor and p.ppm >= q and p.fairness >= f]

    def solve(self, row, name, expression, limit, q=0, f=0):
        m = self.m
        floor = row["floor_s"]
        solver, status = m._solve_interval_clone(
            expression, coverage_floor=floor, mean_floor_ppm=q, fairness_floor=f or None,
            seconds=limit)
        self.calls += 1
        row["calls"] += 1
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if status == cp_model.MODEL_INVALID:
                raise RuntimeError(solver.solution_info())
            if status == cp_model.INFEASIBLE:
                self.infeasible.append((floor, q, f))
            else:
                row["unknown"] += 1
            return None, status
        phase = dict(objective="pareto_epsilon", maximize=name, coverage_floor_s=floor,
                     quality_floor_ppm=q, fairness_floor_permille=f, status=m.status_name(status),
                     time_s=round(solver.wall_time, 3))
        p = measure(m, solver, phase)
        self.points.append(p)
        return p, status

    def quality(self, row, deadline):
        # Dinkelbach iteration. Maximize T0*Q - Q0*T on a fresh clone. Only
        # an OPTIMAL zero gain proves the ratio optimum in the sampled model.
        m = self.m
        best = max(self.pool(row["floor_s"]), key=lambda p: p.integral / max(1, p.seconds))
        for _ in range(5):
            left = deadline - monotonic()
            if left <= 0 or not best.seconds:
                break
            expr = best.seconds * m.quality_expr - best.integral * m.coverage_expr
            p, status = self.solve(row, "mean_quality", expr, min(left, .40))
            if p is None:
                break
            gain = p.integral * best.seconds - best.integral * p.seconds
            if gain > 0:
                best = p
            if gain <= 0 or status != cp_model.OPTIMAL:
                return best, gain == 0 and status == cp_model.OPTIMAL
        return best, False

    def data(self, row, q, f, deadline):
        floor = row["floor_s"]
        if any(floor >= t and q >= a and f >= b for t,a,b in self.infeasible):
            row["pruned"] += 1
            return None, False
        # A certificate transfers only from a superset of this feasible set,
        # and only if its actual witness satisfies *all* three new floors.
        for t,a,b,p in self.proofs:
            if (t <= floor <= p.seconds and a <= q <= p.ppm and b <= f <= p.fairness):
                row["reused"] += 1
                return p, True
        best = max(self.pool(floor,q,f), key=lambda p:p.mb, default=None)
        left = deadline - monotonic()
        if left <= 0:
            row["skipped"] += 1
            return best, False
        p, status = self.solve(row, "data", self.m.data_expr, min(left, .20), q, f)
        if status == cp_model.OPTIMAL:
            self.proofs.append((floor,q,f,p))
            return p, True
        return (p if p and (not best or p.mb > best.mb) else best), False

    def anchors(self, row, deadline):
        m = self.m
        floor = row["floor_s"]
        def part(fraction):
            now = monotonic()
            return now + max(0, deadline-now)*fraction
        anchors = []
        certified = True
        if m.quality_enabled:
            p, proven = self.quality(row, part(.55))
            anchors.append(p)
            certified &= proven
        if m.fairness is not None:
            best = max(self.pool(floor), key=lambda p:p.fairness)
            limit = part(.5) - monotonic()
            proven = False
            if limit > 0:
                p, status = self.solve(row, "fairness", m.fairness, min(.25, limit))
                if p and p.fairness >= best.fairness:
                    best = p
                    proven = status == cp_model.OPTIMAL
            anchors.append(best)
            certified &= proven
        p, proven = self.data(row,0,0,deadline)
        anchors.append(p)
        certified &= proven
        values = [(p.ppm if m.quality_enabled else 0, p.fairness, p.mb) for p in anchors if p]
        row["anchors_proven"] = certified
        row["anchor_min"] = [min(v[i] for v in values) for i in (0,1)]
        qs, fs = grid(values, 3, certified)
        row.update(quality_ppm=qs, fairness_permille=fs)
        return scan_order(qs,fs)

    @staticmethod
    def refine(samples, minima):
        """Bisect coarse edges whose feasible endpoints gave different trade-offs."""
        proposals = {}
        for (x,y), p in samples.items():
            if p is None:
                continue
            for axis in (0,1):
                adjacent = sorted(k for k in samples if k[1-axis] == (x,y)[1-axis]
                                  and k[axis] > (x,y)[axis])
                if not adjacent:
                    continue
                a,b = adjacent[0]
                other = samples[a,b]
                # Zero denotes an unrestricted edge, not the bottom of the
                # observed range. Split only the varying coordinate.
                mid = ((max(x,minima[0])+a)//2, y) if axis == 0 else (x, (max(y,minima[1])+b)//2)
                if mid in samples or other is None:
                    continue
                distance = max(abs(v-w)/max(1, v, w) for v,w in
                               ((p.seconds,other.seconds),(p.ppm,other.ppm),
                                (p.fairness,other.fairness),(p.mb,other.mb)))
                if distance > 0:
                    proposals[mid] = distance
        return sorted(proposals, key=proposals.get, reverse=True)[:4]

    def run(self):
        self.prepare_trims()
        jobs = []
        for floor,bps in self.layers:
            row = dict(floor_s=floor, loss_pct=bps/100, calls=0, unknown=0, pruned=0,
                       skipped=0, reused=0, refined=0)
            self.rows.append(row)
            if monotonic() >= self.end:
                row["skipped"] = 1
                continue
            left = len(self.layers) - len(self.rows) + 1
            now = monotonic()
            # Reserve time for every layer before spending it on finer cells.
            deadline = now + (self.end-now)*.60/left
            coarse = self.anchors(row, deadline)
            jobs.append((row,coarse,{(0,0): max(self.pool(floor), key=lambda p:p.mb)}))
        for stage in ("coarse","fine"):
            # Round robin prevents a difficult first floor starving the others.
            for index in range(max((len(cells) for _,cells,_ in jobs), default=0)):
                for row,cells,samples in jobs:
                    if index >= len(cells):
                        continue
                    q,f = cells[index]
                    left = sum(max(0,len(group)-index) for _,group,_ in jobs)
                    now = monotonic()
                    deadline = min(self.end, now + max(.08,(self.end-now)/max(1,left)))
                    samples[q,f], _ = self.data(row,q,f,deadline)
                    if stage == "fine":
                        row["refined"] += 1
            if stage == "coarse":
                jobs = [(row,self.refine(samples,row["anchor_min"]),samples) for row,_,samples in jobs]
        return self.finish()

    def finish(self):
        m = self.m
        # Discard duplicates and dominated objectives before materializing the
        # minute samples and Gantt bars. Only enabled objectives participate.
        def vector(p):
            return (p.seconds, p.ppm if m.quality_enabled else 0, p.fairness, p.mb)
        unique = {}
        for p in self.points:
            unique.setdefault(vector(p),p)
        front = [p for v,p in unique.items()
                 if not any(u != v and all(a >= b for a,b in zip(u,v)) for u in unique)]
        front.sort(key=lambda p: -p.seconds)
        m.frontier_entries = []
        chosen = representative_indices([vector(p) for p in front])
        for i in chosen:
            p = front[i]
            phase = dict(p.phase, coverage_s=p.seconds, quality_ppm=p.ppm,
                         fairness_permille=p.fairness, data_mb=p.mb)
            m.frontier_entries.append(dict(solver=p.solver, phase=phase,
                                           status="FEASIBLE", complete=False))
        m.pareto_summary = dict(method="epsilon_constraint", scope="duration-quality-fairness",
                                coverage_reference_s=self.base, coverage_floor_s=self.layers[-1][0],
                                coverage_proven=m.coverage_phase["status"]=="OPTIMAL",
                                baseline_endpoints_complete=getattr(m.intervals, "baseline_complete_times", False),
                                layers=self.rows, calls=self.calls, trim_checks=self.trim_checks,
                                entries=len(self.points),
                                frontier=len(front), displayed=len(chosen),
                                points=[dict(coverage_s=p.seconds, quality_ppm=p.ppm,
                                             fairness_permille=p.fairness, data_mb=p.mb,
                                             displayed=i in chosen) for i,p in enumerate(front)],
                                objective="maximize data under three floors",
                                quality_unit="per_linked_minute_ppm", approximate=True)
        m.good_status = cp_model.FEASIBLE
        return front[0].solver, [e["phase"] for e in m.frontier_entries]


def scan(owner):
    return Scan(owner).run()
