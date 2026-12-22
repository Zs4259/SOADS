"""轨道高度衰减分析（区间级）：历史 TLE 快照 + GFZ 日值空间天气。

返回纯数据结构，不落盘；网络缓存写 cache_dir。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time

import numpy as np
from scipy import stats

from . import ephemeris as ep
from . import propagate as pg
from .util import iso_z

RE = pg.RE


def _weather_window(daily: list[dict], d0: str, d1: str) -> dict:
    sel = [r for r in daily if d0 <= r["date"] <= d1]
    def mean(key):
        vals = [r[key] for r in sel if r.get(key) is not None]
        return round(float(np.mean(vals)), 2) if vals else None
    kp_vals = [r["kp_max"] for r in sel if r.get("kp_max") is not None]
    storm_days = sum(1 for r in sel if r.get("kp_max") is not None and r["kp_max"] >= 5)
    return {
        "f107_adj_mean": mean("f107_adj"), "f107_81d_mean": mean("f107_81d"),
        "Ap_mean": mean("Ap"), "kp_max": round(max(kp_vals), 3) if kp_vals else None,
        "storm_days": storm_days,
    }


def _derive_storms(daily: list[dict]) -> list[dict]:
    storms, cur = [], []
    for r in daily:
        if r.get("kp_max") is not None and r["kp_max"] >= 5:
            cur.append(r)
        elif cur:
            storms.append(cur)
            cur = []
    if cur:
        storms.append(cur)
    out = []
    for g in storms:
        peak = max(g, key=lambda x: (x.get("Ap") or 0))
        kp_pk = max((x["kp_max"] or 0) for x in g)
        out.append({"start_date": g[0]["date"], "end_date": g[-1]["date"], "days": len(g),
                    "peak_kp": round(kp_pk, 3),
                    "scale": f"G{min(5, max(1, int(kp_pk) - 4))}",
                    "peak_Ap": peak.get("Ap"), "peak_Ap_day": peak["date"]})
    return out


def _safe_corr(x, y) -> dict:
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    m = np.isfinite(x) & np.isfinite(y)
    x, y = x[m], y[m]
    n = int(len(x))
    if n < 3 or np.std(x) == 0 or np.std(y) == 0:
        return {"n": n, "pearson_r": None, "pearson_p": None,
                "spearman_rho": None, "spearman_p": None}
    pr = stats.pearsonr(x, y)
    sr = stats.spearmanr(x, y)
    return {"n": n, "pearson_r": round(float(pr[0]), 4), "pearson_p": round(float(pr[1]), 5),
            "spearman_rho": round(float(sr[0]), 4), "spearman_p": round(float(sr[1]), 5)}


def _snapshot_record(o: dict) -> dict:
    me = pg.mean_elements(o)
    ep_dt = pg.parse_epoch(o["EPOCH"])
    return {"norad": int(o["NORAD_CAT_ID"]), "epoch": ep_dt, "epoch_utc": iso_z(ep_dt),
            "a_km": round(me["a_km"], 4), "e": me["e"],
            "perigee_alt_km": round(me["perigee_alt_km"], 3),
            "apogee_alt_km": round(me["apogee_alt_km"], 3),
            "mean_motion_rev_day": float(o["MEAN_MOTION"])}


def run(cfg: dict, daily: list[dict], cache_dir, now: datetime) -> dict:
    targets = cfg.get("targets", [])
    target_norads = {int(t["norad"]) for t in targets}
    provenance = []
    snaps_by_target: dict[int, list[dict]] = {int(t["norad"]): [] for t in targets}
    ok_snapshots = 0
    # 历史快照源可能被墙/不可达：总预算内最多容忍连续 2 次失败，之后跳过剩余快照，避免页面被拖死
    budget_s = float(cfg.get("snapshot_budget_s", 15.0))
    t0 = time.monotonic()
    consecutive_failures = 0
    for dstr in cfg.get("snapshot_dates", []):
        if consecutive_failures >= 2 or (time.monotonic() - t0) > budget_s:
            provenance.append({"name": f"TLE快照 {dstr}", "status": "skipped",
                               "error": "历史快照源不可达或超出时间预算，已跳过"})
            continue
        try:
            text, _src = ep.fetch_snapshot_text(cache_dir, dstr)
            recs = ep.parse_snapshot_for_targets(text, target_norads)
            ok_snapshots += 1
            consecutive_failures = 0
            for nid, rec in recs.items():
                snaps_by_target[nid].append({"norad": nid, "epoch": rec["epoch"],
                                             "epoch_utc": rec["epoch_utc"],
                                             "a_km": round(rec["a_km"], 4),
                                             "e": rec["eccentricity"],
                                             "perigee_alt_km": rec["perigee_alt_km"],
                                             "apogee_alt_km": rec["apogee_alt_km"]})
        except Exception as exc:
            consecutive_failures += 1
            provenance.append({"name": f"TLE快照 {dstr}", "status": "failed", "error": type(exc).__name__})
    provenance.insert(0, {"name": "Bill-Gray/tles 历史快照", "status": "ok" if ok_snapshots else "failed",
                          "rows": ok_snapshots, "fetched_at": iso_z(now)})
    cache_hours = 2.0
    for t in targets:
        nid = int(t["norad"])
        try:
            o = ep.fetch_omm_catnr(nid, cache_dir, cache_hours)
            rec = _snapshot_record(o)
            snaps_by_target[nid].append(rec)
        except Exception as exc:
            provenance.append({"name": f"CelesTrak CATNR={nid}", "status": "failed", "error": type(exc).__name__})

    series_out = []
    pooled_all = []
    maneuver_threshold = float(cfg.get("maneuver_threshold_km_per_day", -0.2))
    for t in targets:
        nid = int(t["norad"])
        snaps = sorted(snaps_by_target.get(nid, []), key=lambda x: x["epoch"])
        clean = []
        for s in snaps:
            if clean and abs((s["epoch"] - clean[-1]["epoch"]).total_seconds()) < 6 * 3600:
                continue
            clean.append(s)
        intervals = []
        for a, b in zip(clean, clean[1:]):
            days = (b["epoch"] - a["epoch"]).total_seconds() / 86400.0
            if days <= 1.0:
                continue
            da = b["a_km"] - a["a_km"]
            decay_rate = -da / days
            w = _weather_window(daily, a["epoch"].date().isoformat(), b["epoch"].date().isoformat())
            maneuver = bool(decay_rate < maneuver_threshold)
            row = {"start_utc": a["epoch_utc"], "end_utc": b["epoch_utc"],
                   "interval_days": round(days, 2), "a_start_km": a["a_km"], "a_end_km": b["a_km"],
                   "alt_start_km": round(a["a_km"] - RE, 2), "alt_end_km": round(b["a_km"] - RE, 2),
                   "decay_rate_km_per_day": round(decay_rate, 4),
                   "maneuver_suspected": maneuver, "used_for_correlation": not maneuver, **w}
            intervals.append(row)
            pooled_all.append(row)
        series_out.append({
            "norad": nid, "name": t.get("name", str(nid)),
            "snapshots": [{"epoch_utc": s["epoch_utc"], "a_km": s["a_km"],
                           "altitude_km": round(s["a_km"] - RE, 2),
                           "perigee_alt_km": s["perigee_alt_km"],
                           "apogee_alt_km": s["apogee_alt_km"]} for s in clean],
            "intervals": intervals,
        })

    def corr_block(rows):
        dec = [r for r in rows if r["used_for_correlation"] and r["decay_rate_km_per_day"] > 0]
        y = [r["decay_rate_km_per_day"] for r in dec]
        return {"n_intervals_used": len(dec),
                "vs_f107_adj_mean": _safe_corr([r["f107_adj_mean"] for r in dec], y),
                "vs_f107_81d_mean": _safe_corr([r["f107_81d_mean"] for r in dec], y),
                "vs_Ap_mean": _safe_corr([r["Ap_mean"] for r in dec], y)}

    corr = {"pooled": corr_block(pooled_all),
            "per_target": {t.get("name", str(t["norad"])): corr_block(
                [r for r in pooled_all if r["start_utc"] and r is not None and r in series_out[i]["intervals"]])
                for i, t in enumerate(targets)},
            "caveats": [
                "历史 TLE 快照约周-月间隔，无法分辨小时-天级滞后；日分辨率需 Space-Track gp_history。",
                "采用 TLE 平均运动换算半长轴，含 TLE 拟合噪声与机动；净升轨区间标记疑似机动并排除出相关统计。",
                "结果仅说明统计相关性，不构成因果结论。",
            ]}

    storms = _derive_storms(daily)
    storm_cases = []
    for st in storms:
        if st["peak_kp"] < 6:
            continue
        per_target = {}
        for ser in series_out:
            hits = [r for r in ser["intervals"]
                    if not (r["end_utc"][:10] < st["start_date"] or r["start_utc"][:10] > st["end_date"])]
            if not hits:
                continue
            r = hits[0]
            dec = [q for q in ser["intervals"] if q["used_for_correlation"] and q["decay_rate_km_per_day"] > 0]
            ap_med = float(np.median([q["Ap_mean"] for q in dec if q["Ap_mean"] is not None])) if dec else None
            quiet = [q["decay_rate_km_per_day"] for q in dec
                     if ap_med is not None and q["Ap_mean"] is not None and q["Ap_mean"] <= ap_med]
            quiet_med = float(np.median(quiet)) if quiet else None
            valid = bool(r["decay_rate_km_per_day"] > 0 and not r["maneuver_suspected"])
            per_target[ser["name"]] = {
                "decay_rate_km_per_day": r["decay_rate_km_per_day"],
                "maneuver_suspected": r["maneuver_suspected"], "valid_decay_interval": valid,
                "quiet_median_decay_km_per_day": round(quiet_med, 4) if quiet_med else None,
                "ratio_to_quiet": round(r["decay_rate_km_per_day"] / quiet_med, 2) if (valid and quiet_med) else None,
            }
        if per_target:
            storm_cases.append({**st, "per_target": per_target})
    storm_cases.sort(key=lambda x: (x["peak_kp"], x["peak_Ap"] or 0), reverse=True)
    return {"generated_at": iso_z(now), "series": series_out, "correlation": corr,
            "storm_cases": storm_cases[:8], "provenance": provenance}
