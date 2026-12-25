"""Conjunction screening: altitude shell filter -> 60 s grid + KD-tree coarse
search -> bounded TCA refinement -> de-duplication -> event list.

This is TLE/SGP4 miss-distance screening (接近事件预测), NOT operational
collision risk assessment (Pc needs real covariance / CDM).
"""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import timedelta

import numpy as np
from sgp4.api import SatrecArray
from scipy.optimize import minimize_scalar

from . import pc as pcmod
from . import propagate as pg
from .util import iso_z, parse_utc

LEVEL_LABELS = {"red": "严重", "orange": "警告", "yellow": "关注", "blue": "监测"}
LEVEL_ORDER = {"red": 0, "orange": 1, "yellow": 2, "blue": 3}

# 3D 态势/复盘需要的最小 OMM 字段集
_OMM_CACHE_KEYS = (
    "OBJECT_NAME", "OBJECT_ID", "OBJECT_TYPE", "EPOCH", "NORAD_CAT_ID", "MEAN_MOTION",
    "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE", "ARG_OF_PERICENTER", "MEAN_ANOMALY",
    "BSTAR", "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT",
)


def classify(miss_km: float, levels: dict, rel_speed_km_s: float | None = None,
             speed_cfg: dict | None = None) -> str:
    """按最小距离分级；可配置的高速接近规则把 监测级 升级为 关注级。"""
    if miss_km < float(levels["red"]):
        level = "red"
    elif miss_km < float(levels["orange"]):
        level = "orange"
    elif miss_km <= float(levels["yellow"]):
        level = "yellow"
    else:
        level = "blue"
    if (level == "blue" and rel_speed_km_s is not None and speed_cfg
            and speed_cfg.get("enabled", False)
            and miss_km <= float(speed_cfg.get("max_miss_distance_km", 10.0))
            and rel_speed_km_s >= float(speed_cfg.get("min_rel_speed_km_s", 10.0))):
        return "yellow"
    return level


def _rtn_components(r1, v1, drel) -> dict:
    """相对位置（主星−次星）在主星 RTN 系（径向/沿迹/法向）的分量 km。"""
    r1 = np.asarray(r1, float)
    v1 = np.asarray(v1, float)
    d = np.asarray(drel, float)
    r_hat = r1 / np.linalg.norm(r1)
    h = np.cross(r1, v1)
    n_hat = h / np.linalg.norm(h)
    t_hat = np.cross(n_hat, r_hat)
    return {"radial": round(float(np.dot(d, r_hat)), 3),
            "in_track": round(float(np.dot(d, t_hat)), 3),
            "cross_track": round(float(np.dot(d, n_hat)), 3)}


def _slim_omm(o: dict) -> dict:
    return {k: o[k] for k in _OMM_CACHE_KEYS if k in o and o[k] is not None}


def _pc_demo(r1, v1, r2, v2, age_p: float, age_s: float, pc_cfg: dict):
    growth = float(pc_cfg.get("along_track_growth_km_per_day", 0.0))
    s1 = pc_cfg["primary_sigma_km"]
    s2 = pc_cfg["secondary_sigma_km"]
    cov1 = pcmod.assumed_covariance(r1, v1, s1[0], s1[1] + growth * max(age_p, 0.0), s1[2])
    cov2 = pcmod.assumed_covariance(r2, v2, s2[0], s2[1] + growth * max(age_s, 0.0), s2[2])
    try:
        res = pcmod.pc2d_foster(r1, v1, cov1, r2, v2, cov2,
                                float(pc_cfg.get("hbr_km", 0.02)), 1e-8, "circle")
        return res["pc"]
    except Exception:
        return None


def run(cfg: dict, primary_omms: list[dict], catalog: list[dict],
        catalog_status: list[dict] | None = None, *, now) -> dict:
    """接近事件初筛（纯计算，不落盘）；now 必须由调用方传入平台时钟。"""
    from datetime import datetime as _dt
    if not isinstance(now, _dt) or now.tzinfo is None:
        raise ValueError("now 必须是带时区的 datetime（平台时钟）")
    t_start = time.time()
    sc = cfg["screening"]
    cat_cfg = cfg.get("catalog", {})
    pc_cfg = cfg.get("pc_demo", {})
    levels = sc["levels_km"]
    threshold = float(sc["threshold_km"])
    watch_r = float(sc.get("watch_radius_km", threshold))
    step = float(sc["step_seconds"])
    horizon_h = float(sc["horizon_days"]) * 24.0
    horizon_days = horizon_h / 24.0
    merge_min = float(sc.get("merge_window_minutes", 10.0))
    max_age = float(cat_cfg.get("max_epoch_age_days", 30.0))
    shell_margin = float(cat_cfg.get("shell_margin_km", 80.0))
    stale_days = float(sc.get("epoch_stale_days", 7.0))
    speed_cfg = sc.get("speed_escalation") or {}

    start = now.replace(second=0, microsecond=0)
    jd, fr = pg.make_grid(start, horizon_h, step)
    n_t = len(jd)
    jd0, fr0 = pg.utc_to_jd(start)
    t_rel = (jd - jd0) + (fr - fr0)  # days from start

    # ---- primary objects ----
    p_sats, p_epochs = [], []
    for o in primary_omms:
        s, ejd = pg.omm_to_satrec(o)
        p_sats.append(s)
        p_epochs.append(ejd)
    n_p = len(p_sats)
    e_p, r_p, v_p = SatrecArray(p_sats).sgp4(jd, fr)
    e_p = np.asarray(e_p).reshape(n_p, n_t)
    r_p = np.asarray(r_p).reshape(n_p, n_t, 3)
    v_p = np.asarray(v_p).reshape(n_p, n_t, 3)
    p_valid = (e_p == 0) & np.isfinite(r_p).all(axis=2)
    p_alt = np.linalg.norm(r_p, axis=2) - pg.RE
    prim_alt_min = float(np.min(p_alt[p_valid])) if p_valid.any() else 0.0
    prim_alt_max = float(np.max(p_alt[p_valid])) if p_valid.any() else 0.0

    # ---- primary orbit summary + mutual closest approach ----
    primary_pred = []
    for pi, o in enumerate(primary_omms):
        me = pg.mean_elements(o)
        age_now = float((jd0 + fr0) - p_epochs[pi])
        alts = p_alt[pi][p_valid[pi]]
        primary_pred.append({
            "norad": int(o["NORAD_CAT_ID"]), "name": o.get("OBJECT_NAME"),
            "label": o.get("_label"), "object_id": o.get("OBJECT_ID"),
            "gp_source": o.get("_gp_source"),
            "epoch_utc": iso_z(pg.parse_epoch(o["EPOCH"])),
            "epoch_age_days_now": round(age_now, 3),
            "epoch_stale": bool(age_now > stale_days),
            "period_min": round(1440.0 / float(o["MEAN_MOTION"]), 2),
            "inclination_deg": round(float(o["INCLINATION"]), 3),
            "eccentricity": float(o["ECCENTRICITY"]),
            "semi_major_axis_km": round(me["a_km"], 2),
            "perigee_alt_km": round(me["perigee_alt_km"], 1),
            "apogee_alt_km": round(me["apogee_alt_km"], 1),
            "pred_alt_min_km": round(float(alts.min()), 1) if alts.size else None,
            "pred_alt_max_km": round(float(alts.max()), 1) if alts.size else None,
        })
    mutual = []
    for i in range(n_p):
        for j in range(i + 1, n_p):
            d_all = np.linalg.norm(r_p[i] - r_p[j], axis=1)
            k = int(np.argmin(d_all))
            k_lo, k_hi = max(0, k - 1), min(n_t - 1, k + 1)
            x_lo, x_hi = float(t_rel[k_lo]), float(t_rel[k_hi])
            if x_hi <= x_lo:
                x_hi = x_lo + step / pg.DAY

            def pair_d2(x: float) -> float:
                ft = fr0 + x
                carry = np.floor(ft)
                jdx, frx = jd0 + carry, ft - carry
                e1, p1, _ = p_sats[i].sgp4(jdx, frx)
                e2, p2, _ = p_sats[j].sgp4(jdx, frx)
                if e1 != 0 or e2 != 0:
                    return 1e12
                q = (p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2 + (p1[2] - p2[2]) ** 2
                return float(q)

            res = minimize_scalar(pair_d2, bounds=(x_lo, x_hi), method="bounded",
                                  options={"xatol": 1e-7, "maxiter": 60})
            ft = fr0 + float(res.x)
            carry = np.floor(ft)
            _e1, p1, v1 = p_sats[i].sgp4(jd0 + carry, ft - carry)
            _e2, p2, v2 = p_sats[j].sgp4(jd0 + carry, ft - carry)
            mutual.append({
                "a": {"norad": int(primary_omms[i]["NORAD_CAT_ID"]), "name": primary_omms[i].get("OBJECT_NAME")},
                "b": {"norad": int(primary_omms[j]["NORAD_CAT_ID"]), "name": primary_omms[j].get("OBJECT_NAME")},
                "tca_utc": iso_z(start + timedelta(days=float(res.x))),
                "min_distance_km": round(float(np.sqrt(max(0.0, pair_d2(float(res.x))))), 2),
                "max_distance_km": round(float(d_all.max()), 1),
                "relative_speed_kms": round(float(np.linalg.norm(np.asarray(v1) - np.asarray(v2))), 4),
            })
    primary_prediction = {"satellites": primary_pred, "mutual_approaches": mutual}
    primary_omm_map = {str(int(o["NORAD_CAT_ID"])): _slim_omm(o) for o in primary_omms}

    # ---- catalog shell + epoch-age filter ----
    prim_norads = {int(o["NORAD_CAT_ID"]) for o in primary_omms}
    stats = {"catalog_total": len(catalog), "excluded_primary": 0,
             "excluded_stale_epoch": 0, "excluded_shell": 0, "shell_kept": 0,
             "primary_propagation_errors": int((~p_valid).sum()), "secondary_prop_errors": 0}
    secs = []
    for o in catalog:
        try:
            nid = int(o["NORAD_CAT_ID"])
        except (KeyError, TypeError, ValueError):
            continue
        if nid in prim_norads:
            stats["excluded_primary"] += 1
            continue
        try:
            ep = pg.parse_epoch(o["EPOCH"])
        except Exception:
            stats["excluded_stale_epoch"] += 1
            continue
        age_now = (now - ep).total_seconds() / 86400.0
        if abs(age_now) > max_age:
            stats["excluded_stale_epoch"] += 1
            continue
        try:
            me = pg.mean_elements(o)
        except Exception:
            continue
        if not (me["perigee_alt_km"] <= prim_alt_max + shell_margin and
                me["apogee_alt_km"] >= prim_alt_min - shell_margin):
            stats["excluded_shell"] += 1
            continue
        try:
            s, ejd = pg.omm_to_satrec(o)
        except Exception:
            continue
        secs.append({"omm": o, "sat": s, "epoch_jd": ejd, "norad": nid,
                     "age_now": age_now,
                     "object_type": str(o.get("_object_type") or o.get("OBJECT_TYPE") or "PAYLOAD")})
    stats["shell_kept"] = len(secs)
    type_counts: dict[str, int] = defaultdict(int)
    for x in secs:
        type_counts[x["object_type"]] += 1
    stats["shell_kept_by_type"] = dict(type_counts)
    stats["shell_debris_like"] = int(sum(v for k, v in type_counts.items() if k in ("DEBRIS", "ROCKET BODY")))
    n_s = len(secs)

    # ---- coarse search: 60 s grid, same-time distance filter ----
    search_r = threshold + float(sc.get("max_rel_speed_km_s", 16.0)) * step / 2.0
    hits: dict[tuple[int, int], list[tuple[int, float, float]]] = defaultdict(list)
    stats["refine_calls"] = 0
    stats["clusters_pruned"] = 0
    if n_s > 0:
        sec_sats = [x["sat"] for x in secs]
        chunk = max(16, min(256, 400_000 // max(1, n_s)))
        r2_search = search_r * search_r
        for i0, e, r, v in pg.propagate_chunks(sec_sats, jd, fr, chunk=chunk):
            e = np.asarray(e)
            r = np.asarray(r)
            v = np.asarray(v)
            nc = r.shape[1]
            valid_sec = (e == 0) & np.isfinite(r).all(axis=2)
            stats["secondary_prop_errors"] += int((~valid_sec).sum())
            r_valid = np.where(valid_sec[:, :, None], r, 1e9)
            for pi in range(n_p):
                ppos = r_p[pi, i0:i0 + nc]          # (nc, 3)
                ok_p = p_valid[pi, i0:i0 + nc]      # (nc,)
                diff = r_valid - ppos[None, :, :]   # (n_s, nc, 3)
                d2 = np.einsum("ijk,ijk->ij", diff, diff)
                mask = (d2 <= r2_search) & valid_sec & ok_p[None, :]
                si_idx, tl_idx = np.nonzero(mask)
                if len(si_idx) == 0:
                    continue
                dist = np.sqrt(d2[si_idx, tl_idx])
                vrel = np.linalg.norm(v[si_idx, tl_idx] - v_p[pi, i0 + tl_idx], axis=1)
                for si, tl, dd, vr in zip(si_idx, tl_idx, dist, vrel):
                    hits[(pi, int(si))].append((i0 + int(tl), float(dd), float(vr)))
    stats["candidate_pairs"] = len(hits)
    stats["candidate_hits"] = int(sum(len(v) for v in hits.values()))
    stats["grid_steps"] = n_t
    stats["search_radius_km"] = round(search_r, 1)

    # ---- refine each candidate window to TCA ----
    gap_steps = max(1, int(round(merge_min * 60.0 / step)))
    edge = 0.5 * step / pg.DAY  # ignore TCA pinned to the window boundary
    events = []
    refine_calls = 0
    for (pi, si), hlist in hits.items():
        hlist.sort(key=lambda x: x[0])
        clusters: list[list[tuple[int, float, float]]] = []
        for h in hlist:
            if clusters and h[0] - clusters[-1][-1][0] <= gap_steps:
                clusters[-1].append(h)
            else:
                clusters.append([h])
        s1 = p_sats[pi]
        s2 = secs[si]["sat"]
        for cl in clusters:
            # exact lower bound on miss from the nearest grid sample:
            # d(tca) >= d_grid - (v_rel_grid + 0.5 km/s) * step/2
            hbest = min(cl, key=lambda h: h[1])
            lower = hbest[1] - (hbest[2] + 0.5) * (step / 2.0)
            if lower > watch_r + 1e-6:
                stats["clusters_pruned"] += 1
                continue
            i_lo = max(0, cl[0][0] - 1)
            i_hi = min(n_t - 1, cl[-1][0] + 1)
            x_lo, x_hi = float(t_rel[i_lo]), float(t_rel[i_hi])
            if x_hi <= x_lo:
                x_hi = x_lo + step / pg.DAY

            def rel_d2(x: float) -> float:
                ft = fr0 + x
                carry = np.floor(ft)
                jdx = jd0 + carry
                frx = ft - carry
                e1, r1, _ = s1.sgp4(jdx, frx)
                e2, r2, _ = s2.sgp4(jdx, frx)
                if e1 != 0 or e2 != 0:
                    return 1e12
                d0 = r1[0] - r2[0]
                d1 = r1[1] - r2[1]
                d2 = r1[2] - r2[2]
                return float(d0 * d0 + d1 * d1 + d2 * d2)

            res = minimize_scalar(rel_d2, bounds=(x_lo, x_hi), method="bounded",
                                  options={"xatol": 1e-7, "maxiter": 80})
            refine_calls += 1
            # TCA 对齐到整秒（输出契约 tca_utc 为整秒 UTC），并在该整秒重新计算距离/速度/分量，
            # 保证「报告的最小距离/速度/RTN 与报告的 TCA 时刻」严格自洽（可用同一 SGP4 复现）。
            x_tca = round(float(res.x) * 86400.0) / 86400.0
            if x_tca < edge or x_tca > horizon_days - edge:
                continue
            ft = fr0 + x_tca
            carry = np.floor(ft)
            jdx = jd0 + carry
            frx = ft - carry
            e1, r1, v1 = s1.sgp4(jdx, frx)
            e2, r2, v2 = s2.sgp4(jdx, frx)
            if e1 != 0 or e2 != 0:
                continue
            r1 = np.asarray(r1, float)
            r2 = np.asarray(r2, float)
            v1 = np.asarray(v1, float)
            v2 = np.asarray(v2, float)
            drel = r1 - r2
            miss = float(np.linalg.norm(drel))
            if miss > watch_r + 1e-6:
                continue
            rel_speed = float(np.linalg.norm(v1 - v2))
            age_p = float((jd0 + fr0 + x_tca) - p_epochs[pi])
            age_s = float((jd0 + fr0 + x_tca) - secs[si]["epoch_jd"])
            lv = classify(miss, levels, rel_speed, speed_cfg)
            fast_approach = bool(rel_speed >= float(speed_cfg.get("min_rel_speed_km_s", 10.0))) if speed_cfg else False
            po = primary_omms[pi]
            so = secs[si]["omm"]
            obj_type = secs[si]["object_type"]
            pc_val, pc_basis = None, "not_computed"
            if pc_cfg.get("enabled", True):
                pc_val = _pc_demo(r1, v1, r2, v2, age_p, age_s, pc_cfg)
                pc_basis = "assumed_covariance_demo"
            ev = {
                "primary": {"norad": int(po["NORAD_CAT_ID"]), "name": po.get("OBJECT_NAME"),
                            "label": po.get("_label")},
                "secondary": {"norad": int(so["NORAD_CAT_ID"]), "name": so.get("OBJECT_NAME"),
                              "object_id": so.get("OBJECT_ID"), "group": so.get("_group"),
                              "object_type": obj_type},
                "tca_utc": iso_z(start + timedelta(days=x_tca)),
                "tca_in_hours": round(x_tca * 24.0, 3),
                "miss_distance_km": round(miss, 4),
                "relative_speed_kms": round(rel_speed, 4),
                "relative_position_teme_km": [round(float(z), 3) for z in drel],
                "components_rtn_km": _rtn_components(r1, v1, drel),
                "primary_altitude_km": round(float(np.linalg.norm(r1) - pg.RE), 2),
                "secondary_altitude_km": round(float(np.linalg.norm(r2) - pg.RE), 2),
                "primary_epoch_age_days": round(age_p, 3),
                "secondary_epoch_age_days": round(age_s, 3),
                "primary_epoch_stale": bool(age_p > stale_days),
                "secondary_epoch_stale": bool(age_s > stale_days or secs[si]["age_now"] > stale_days),
                "fast_approach": fast_approach,
                "threshold_km": threshold,
                "level": lv,
                "level_label": LEVEL_LABELS[lv],
                "pc_demo_foster_2d": pc_val,
                "pc_basis": pc_basis,
                "primary_position_teme_km": [round(float(z), 2) for z in r1],
                "_secondary_omm": _slim_omm(so),
            }
            events.append(ev)
    stats["refine_calls"] = refine_calls

    # ---- de-duplicate: same pair within merge_window_minutes keeps min miss ----
    events.sort(key=lambda e: (e["primary"]["norad"], e["secondary"]["norad"], e["tca_utc"]))
    merged = []
    for e in events:
        if merged and merged[-1]["primary"]["norad"] == e["primary"]["norad"] and \
                merged[-1]["secondary"]["norad"] == e["secondary"]["norad"]:
            dt_min = abs((parse_utc(e["tca_utc"]) - parse_utc(merged[-1]["tca_utc"])).total_seconds()) / 60.0
            if dt_min <= merge_min:
                if e["miss_distance_km"] < merged[-1]["miss_distance_km"]:
                    merged[-1] = e
                continue
        merged.append(e)
    merged.sort(key=lambda e: (LEVEL_ORDER[e["level"]], e["tca_utc"]))
    for i, e in enumerate(merged, 1):
        e["event_id"] = f"CJ-{e['tca_utc'][:10].replace('-', '')}-{i:03d}"
    stats["events_before_dedup"] = len(events)
    stats["events_total"] = len(merged)
    counts = {k: sum(1 for e in merged if e["level"] == k) for k in ("red", "orange", "yellow", "blue")}
    stats["counts"] = counts
    stats["alert_events"] = counts["red"] + counts["orange"] + counts["yellow"]
    stats["min_miss_km"] = min((e["miss_distance_km"] for e in merged), default=None)

    end = start + timedelta(hours=horizon_h)
    result = {
        "generated_at": iso_z(now),
        "window": {"start_utc": iso_z(start), "end_utc": iso_z(end),
                   "horizon_days": horizon_days, "step_seconds": step,
                   "threshold_km": threshold, "watch_radius_km": watch_r,
                   "merge_window_minutes": merge_min,
                   "epoch_stale_days": stale_days,
                   "speed_escalation": speed_cfg,
                   "levels_km": levels},
        "primary_satellites": [{"norad": int(o["NORAD_CAT_ID"]), "name": o.get("OBJECT_NAME"),
                                "label": o.get("_label")} for o in primary_omms],
        "primary_omm": primary_omm_map,
        "primary_prediction": primary_prediction,
        "catalog": {"groups": cat_cfg.get("groups", []), "statuses": catalog_status or [],
                    "stats": stats},
        "events": merged,
        "disclaimer": ("本清单为基于公开 TLE/GP 与 SGP4 的接近事件（conjunction）初筛，"
                       "非碰撞概率/业务级避碰预警。TLE 不含协方差，3-7 天外推误差可达数十至数百公里；"
                       "pc_demo_foster_2d 为采用 NASA CARA Foster 2D 算法 + 假设协方差的演示值，"
                       "不可用于真实避碰决策。"),
        "runtime_seconds": round(time.time() - t_start, 2),
    }
    return result
