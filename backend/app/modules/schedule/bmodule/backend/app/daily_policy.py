"""Full Beijing-day schedules. Keep execution constraints separate from service targets."""
from collections import defaultdict
from time import monotonic

from .weather_sources import parse_utc

from .link_coverage_engine import CoverageModel, MIN_DAILY_CONTACT_S, STEP_S, _solve_intervals


def solve_daily(prepared, settings, cache, strategy, gain_s):
    started = monotonic()
    request = settings["relay"]
    policy = strategy or ("relay" if request else "auto")
    if policy not in ("fixed", "auto", "relay"):
        raise ValueError("invalid link strategy")
    rules = dict(max_per_link=2, overlap_s=60) | (request or {})
    rules.update(strategy=policy, gain_s=gain_s if policy == "auto" else 0)
    if policy == "fixed":
        rules["max_per_link"] = 0
    # With zero terminal overhead the legacy minute solver permits instant
    # receiver changes. Use the zero-edge graph for an explicit fixed policy.
    zero_switch = any(s.link_setup_s+s.link_teardown_s==0 for s in prepared.satellites)
    settings = dict(settings, relay=rules if policy != "fixed" or zero_switch else None)
    budget = settings["baseline_max_solver_seconds"]
    targets = settings.get("daily_requirements") or {}
    impossible = any(prepared.mode_max_run.get((s.id, day), 0)*STEP_S <
                     max(MIN_DAILY_CONTACT_S, targets.get((s.id, day), s.daily_min_link_s))
                     for s in prepared.satellites for day in prepared.days)
    if settings["method"] in ("nsga2", "nsga3"):
        from .direct_population import solve_independent
        plan = solve_independent(CoverageModel(prepared, independent=True, **settings))
    else:
        plan = None
        if not impossible:
            # Leave time for the optional-path model if no complete plan is found.
            strict = dict(settings, max_solver_seconds=max(1, budget*.75),
                          baseline_max_solver_seconds=max(1, budget*.75))
            plan = _solve_intervals(prepared, strict, cache, started, started)
            if (plan["solver"].get("relay_fallback") and settings["method"]=="pareto_scan"
                    and not plan["solver"].get("pareto_summary")):
                # A fixed witness is a valid ε anchor, not a finished scan.
                left = max(1, budget-(monotonic()-started))
                fixed = dict(settings, relay=None, max_solver_seconds=left, baseline_max_solver_seconds=left)
                scanned = _solve_intervals(prepared, fixed, cache, started, started)
                if scanned["solver"].get("pareto_summary"):
                    plan = scanned
                    for item in plan.get("_frontier_plans", [plan]):
                        item["solver"]["relay_fallback"] = True
        if (not plan or (plan.get("error") and
                        plan["solver"]["status"] in ("UNKNOWN", "INFEASIBLE"))):
            cause = plan["solver"]["status"] if plan else "WINDOW_BOUND"
            left = max(1, budget - (monotonic()-started))
            partial = dict(settings, best_effort=True, relay=rules, max_solver_seconds=left,
                           baseline_max_solver_seconds=left)
            plan = _solve_intervals(prepared, partial, None, started, started)
            if plan.get("error") and plan["solver"]["status"]=="UNKNOWN":
                from .direct_population import greedy_rescue
                plan = greedy_rescue(CoverageModel(prepared,independent=True,**settings))
            for item in plan.get("_frontier_plans", [plan]):
                item["solver"]["strict_status"] = cause
                item["solver"]["best_effort"] = True
    if plan.get("error"):
        return plan
    for item in plan.get("_frontier_plans", [plan]):
        item["link_strategy"] = policy
        item["relay_gain_s"] = rules["gain_s"]
        item["max_solver_seconds"] = budget
        item["optimizer_parameters"].update(link_strategy=policy, max_solver_seconds=budget,
                                            relay_gain_s=rules["gain_s"])
        if policy == "fixed":
            item.pop("relay", None)
        else:
            item["relay"] = rules
        item.setdefault("relay_events", [])
        item["metrics"]["relay_count"] = len(item["relay_events"])
        describe_shortfalls(item, prepared)
    return plan


def describe_shortfalls(plan, prepared):
    """Only RF upper bounds certify impossibility. Search results are witnesses."""
    unmet = []
    for row in plan["days"]:
        sid, day = row["satellite_id"], row["date"]
        bound = prepared.mode_max_run.get((sid, day), 0)*STEP_S
        row["continuous_upper_s"] = bound
        gap, high_gap = row["gap_s"], row["high_elevation_gap_s"]
        if not (gap or high_gap):
            continue
        row["status"] = "部分满足" if row["coverage_s"] else "未排入"
        reasons = []
        if gap:
            if not row["geometry_opportunity_s"]:
                reasons.append("几何条件下没有同时满足 2Ka+1S 的时段")
            elif not bound:
                reasons.append("设备、气象或建拆链限制后没有可用的三路链路" if plan["weather_enabled"]
                               else "设备或建拆链限制后没有可用的三路链路")
            elif bound < max(plan["min_station_dwell_s"], plan["min_link_duration_s"]):
                reasons.append("最长连续窗口短于最短驻留或最短建链要求")
            elif bound < row["required_s"]:
                reasons.append("连续可用窗口不足，分散时段不能拼接")
            elif plan["link_strategy"] == "fixed":
                reasons.append("固定天线组合或资源竞争限制，可尝试必要时接力")
            else:
                reasons.append("当前方案受资源分配、驻留或接力条件限制，尚未证明无法达标")
        if high_gap:
            reasons.append("三路同时达到指定仰角的时长不足")
        row["shortfall_basis"] = "window_bound" if bound < row["required_s"] else "current_plan"
        if plan["solver"].get("timeout_witness"):
            reasons.append("已达到限时，显示通过校验的备用排程")
        elif plan["solver"].get("strict_status") == "UNKNOWN":
            reasons.append("严格求解达到时限")
        row["reason"] = "。".join(reasons)
        unmet.append(row)
    plan["unmet"] = unmet
    plan["partial"] = bool(unmet)
    plan["metrics"]["total_high_elevation_gap_s"] = sum(r["high_elevation_gap_s"] for r in unmet)
    plan["metrics"]["unserved_days"] = sum(not r["coverage_s"] for r in unmet)
    for sat in plan["satellites"]:
        if any(d["gap_s"] or d["high_elevation_gap_s"] for d in sat["days"]):
            sat["status"] = "部分满足" if sat["coverage_s"] else "未排入"
    if unmet:
        plan["solver"]["stage"] = "partial_service"


def check_handoffs(plan, prepared):
    """Rebuild payload and standby occupancy independently of the optimizer."""
    from .link_coverage_engine import _handover_validation
    start = parse_utc(plan["start_utc"])
    payload, reserved, dishes = {}, {}, {}
    expected, actual = set(), set()
    rules = plan.get("relay") or {}
    step = STEP_S

    def reserve(sid, lane, t):
        aid, band = lane
        key = sid, aid, band, t
        if key not in prepared.options or dishes.setdefault((aid, t), sid) != sid:
            raise RuntimeError("接力或业务占用了不可用的天线时段")
        reserved[key] = True

    for bar in plan["coverage_segments"]:
        sid = bar["satellite_id"]
        for sample in bar["samples"]:
            t = sample["minute"]
            lanes = {(x["antenna_id"], x["band"]) for x in sample["links"]}
            if (len(lanes) != 3 or (sid,t) in payload or
                    (parse_utc(sample["at_utc"])-start).total_seconds() != step*t):
                raise RuntimeError("三路链路重复或采样时间不一致")
            payload[sid,t] = lanes
            for lane in lanes:
                reserve(sid, lane, t)
    counts, depth = defaultdict(int), {}
    for (sid,t), current in payload.items():
        prev = payload.get((sid,t-1), set())
        if prev:
            for lane in current-prev:
                expected.add((sid,t,lane))
    for e in sorted(plan.get("relay_events", []), key=lambda e:e["switch_utc"]):
        sid, band = e["satellite_id"], e["band"]
        sat = prepared.satellite_by_id[sid]
        a, b = (e["from_antenna_id"], band), (e["to_antenna_id"], band)
        setup, ready, switch, release = [(parse_utc(e[k])-start).total_seconds() for k in
                                        ("setup_utc","ready_utc","switch_utc","release_utc")]
        t = int(switch//step)
        before, after = payload.get((sid,t-1), set()), payload.get((sid,t), set())
        retained = e in plan.get("retained_relay_events",())
        if (not rules or a not in before-after or b not in after-before or switch % step or ready % step
                or ready-setup != sat.link_setup_s or release-switch != sat.link_teardown_s
                or (not retained and switch-ready < rules["overlap_s"]) or switch-ready != e["overlap_s"]
                or (sid,t,b) in actual or (sid,t,a) in actual):
            raise RuntimeError("接力时序或接收天线不一致")
        actual.update([(sid,t,a),(sid,t,b)])
        day = prepared.minute_day[t]
        depth[sid,day,b] = depth.get((sid,day,a), 0)+1
        if not retained and depth[sid,day,b] > rules["max_per_link"]:
            raise RuntimeError("单路接力次数超限")
        if prepared.antenna_by_id[a[0]].station_id != prepared.antenna_by_id[b[0]].station_id:
            counts[sid,day] += 1
        cap = plan["max_station_switches_per_satellite_day"]
        if not retained and counts[sid,day] > 0 and (not plan["allow_cross_station"] or
                                    (cap is not None and counts[sid,day] > cap)):
            raise RuntimeError("跨站接力超出限制")
        for j in range(int(ready//step), t):
            if a not in payload.get((sid,j), set()) or b in payload[sid,j]:
                raise RuntimeError("接力重叠期间缺少原链路或接收天线重复")
            reserve(sid,b,j)
    if not expected.issubset(actual) or len(actual) != 2*len(expected):
        raise RuntimeError("存在未经先建后拆验证的链路切换")
    check = _handover_validation(reserved, prepared)
    if check["violations"]:
        raise RuntimeError("包含接力预占的天线换星时间不足")
    plan["boundary_validation"] = check
    check["standby_checked"] = True

