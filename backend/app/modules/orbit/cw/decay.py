"""轨道高度衰减分析：历史 TLE 快照（Bill-Gray）+ Space-Track 逐日 gp_history + GFZ 日值空间天气。

返回纯数据结构，不落盘；网络缓存写 cache_dir。
口径：a = (mu/n^2)^(1/3)，高度 = a - 6378.137 km（半长轴高度）；decay_rate = -(a2-a1)/(t2-t1) km/day，正值为衰减；
净升轨（da>阈值）或衰减率 < maneuver_threshold 判定疑似机动（轨道保持/机动），不计入自然衰减统计。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import time

import numpy as np
from scipy import stats

from . import ephemeris as ep
from . import propagate as pg
from .util import iso_z

RE = pg.RE
_FAST_OMM_KEYS = (
    "OBJECT_NAME", "OBJECT_ID", "OBJECT_TYPE", "EPOCH", "NORAD_CAT_ID", "MEAN_MOTION",
    "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE", "ARG_OF_PERICENTER", "MEAN_ANOMALY",
    "BSTAR", "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT",
)


def _fast_omm(o: dict) -> dict:
    return {k: o[k] for k in _FAST_OMM_KEYS if k in o and o[k] is not None}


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


def _theil_sen(x, y) -> dict | None:
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    m = np.isfinite(x) & np.isfinite(y)
    x, y = x[m], y[m]
    if len(x) < 3:
        return None
    try:
        res = stats.theilslopes(y, x)
    except Exception:  # noqa: BLE001
        return None
    return {"slope_per_unit": round(float(res[0]), 6), "intercept": round(float(res[1]), 4),
            "ci_low": round(float(res[2]), 6), "ci_high": round(float(res[3]), 6)}


def _snapshot_record(o: dict) -> dict:
    me = pg.mean_elements(o)
    ep_dt = pg.parse_epoch(o["EPOCH"])
    try:
        bstar = float(o.get("BSTAR")) if o.get("BSTAR") not in (None, "") else None
    except (TypeError, ValueError):
        bstar = None
    return {"norad": int(o["NORAD_CAT_ID"]), "epoch": ep_dt, "epoch_utc": iso_z(ep_dt),
            "a_km": round(me["a_km"], 4), "e": me["e"],
            "perigee_alt_km": round(me["perigee_alt_km"], 3),
            "apogee_alt_km": round(me["apogee_alt_km"], 3),
            "mean_motion_rev_day": float(o["MEAN_MOTION"]), "bstar": bstar}


def _day_utc(d: str) -> str:
    return f"{d}T00:00:00Z"


# --------------------------------------------------------------------------
# Space-Track gp_history → 逐日衰减率序列
# --------------------------------------------------------------------------

def _build_daily(records: list[dict], weather_map: dict[str, dict], dcfg: dict) -> list[dict]:
    """相邻 GP 求 da/dt；最小历元间隔过滤；按结束日聚合；标记疑似机动。"""
    min_gap_h = float(dcfg.get("min_interval_hours", 6.0))
    max_gap_d = float(dcfg.get("max_interval_days", 5.0))
    maneuver_threshold = float(dcfg.get("maneuver_threshold_km_per_day", -0.2))
    positive_da = float(dcfg.get("maneuver_positive_da_km", 0.05))
    clean: list[dict] = []
    for r in sorted(records, key=lambda x: x["epoch"]):
        if clean and (r["epoch"] - clean[-1]["epoch"]).total_seconds() < min_gap_h * 3600.0:
            continue
        clean.append(r)
    by_day: dict[str, dict] = {}
    for a, b in zip(clean, clean[1:]):
        days = (b["epoch"] - a["epoch"]).total_seconds() / 86400.0
        if days < min_gap_h / 24.0 or days > max_gap_d:
            continue
        da = b["a_km"] - a["a_km"]
        rate = -da / days
        maneuver = bool(da > positive_da or rate < maneuver_threshold)
        day = b["epoch"].date().isoformat()
        slot = by_day.setdefault(day, {"rates": [], "maneuver": False, "da_pos": 0.0,
                                       "a": [], "alt": [], "bstar": [], "n": 0})
        slot["n"] += 1
        if maneuver:
            slot["maneuver"] = True
            slot["da_pos"] = max(slot["da_pos"], da)
        else:
            slot["rates"].append(rate)
        slot["a"].append(b["a_km"])
        slot["alt"].append(b["a_km"] - RE)
        if b.get("bstar") is not None:
            slot["bstar"].append(float(b["bstar"]))
    out: list[dict] = []
    for day in sorted(by_day):
        s = by_day[day]
        rate = round(float(np.mean(s["rates"])), 4) if s["rates"] else None
        w = weather_map.get(day) or {}
        out.append({
            "day_utc": _day_utc(day),
            "decay_rate_km_per_day": rate if not s["maneuver"] or s["rates"] else None,
            "maneuver_suspected": bool(s["maneuver"]),
            "maneuver_da_km": round(s["da_pos"], 3) if s["maneuver"] else None,
            "altitude_km": round(float(np.mean(s["alt"])), 3),
            "a_km": round(float(np.mean(s["a"])), 4),
            "bstar": round(float(np.mean(s["bstar"])), 8) if s["bstar"] else None,
            "n_intervals": s["n"],
            "kp_max": w.get("kp_max"), "Ap": w.get("Ap"),
            "f107_adj": w.get("f107_adj"), "f107_81d": w.get("f107_81d"), "SN": w.get("SN"),
        })
    return out


def _corr_daily(rows: list[dict]) -> dict:
    valid = [r for r in rows if r.get("decay_rate_km_per_day") is not None and not r.get("maneuver_suspected")]
    y = [r["decay_rate_km_per_day"] for r in valid]
    out = {"n_days_used": len(valid)}
    for key in ("f107_adj", "f107_81d", "Ap", "kp_max", "SN"):
        out[f"vs_{key}"] = _safe_corr([r.get(key) for r in valid], y)
    return out


def _lag_scan(series_by_target: dict[str, list[dict]], weather_map: dict[str, dict],
              keys: tuple[str, ...], max_lag: int) -> tuple[dict, dict, dict]:
    """衰减率(日 t) 与滞后 lag 天的空间天气指数(日 t-lag) 的相关扫描（逐日分辨率）。"""
    points: dict[str, list[dict]] = {}
    best: dict[str, dict] = {}
    per_target_best: dict[str, dict] = {}
    for key in keys:
        pts = []
        for lag in range(0, max_lag + 1):
            xs, ys = [], []
            for rows in series_by_target.values():
                for r in rows:
                    if r.get("decay_rate_km_per_day") is None or r.get("maneuver_suspected"):
                        continue
                    day = r["day_utc"][:10]
                    wday = (date.fromisoformat(day) - timedelta(days=lag)).isoformat()
                    w = weather_map.get(wday)
                    if not w or w.get(key) is None:
                        continue
                    xs.append(w[key])
                    ys.append(r["decay_rate_km_per_day"])
            pts.append({"lag_days": lag, **_safe_corr(xs, ys)})
        points[key] = pts
        eligible = [p for p in pts if p.get("pearson_r") is not None and p["n"] >= 10] or pts
        best[key] = max(eligible, key=lambda p: (p.get("pearson_r") if p.get("pearson_r") is not None else -9, p["n"]))
    for name, rows in series_by_target.items():
        tb = {}
        for key in keys:
            best_p = None
            for lag in range(0, max_lag + 1):
                xs, ys = [], []
                for r in rows:
                    if r.get("decay_rate_km_per_day") is None or r.get("maneuver_suspected"):
                        continue
                    day = r["day_utc"][:10]
                    wday = (date.fromisoformat(day) - timedelta(days=lag)).isoformat()
                    w = weather_map.get(wday)
                    if not w or w.get(key) is None:
                        continue
                    xs.append(w[key])
                    ys.append(r["decay_rate_km_per_day"])
                c = _safe_corr(xs, ys)
                if c.get("pearson_r") is None or c["n"] < 10:
                    continue
                if best_p is None or c["pearson_r"] > best_p["pearson_r"]:
                    best_p = {"lag_days": lag, **c}
            tb[key] = best_p
        per_target_best[name] = tb
    return points, best, per_target_best


def _daily_storms(weather: list[dict], peak_min_kp: float = 6.0) -> list[dict]:
    storms = []
    cur: list[dict] = []
    for r in weather:
        if r.get("kp_max") is not None and r["kp_max"] >= 5:
            cur.append(r)
        elif cur:
            storms.append(cur)
            cur = []
    if cur:
        storms.append(cur)
    out = []
    for g in storms:
        kp_pk = max((x["kp_max"] or 0) for x in g)
        if kp_pk < peak_min_kp:
            continue
        out.append({"start_date": g[0]["date"], "end_date": g[-1]["date"], "days": len(g),
                    "peak_kp": round(kp_pk, 3),
                    "scale": f"G{min(5, max(1, int(kp_pk) - 4))}"})
    return out


def _superposed_epoch(series_by_target: dict[str, list[dict]], storms: list[dict],
                      offsets: range) -> tuple[list[dict], list[dict]]:
    """叠加历元分析：以磁暴主相起点（Kp≥5 首日）为 t=0，平均各单位置衰减率响应。"""
    used = []
    buckets: dict[int, list[float]] = {k: [] for k in offsets}
    for st in storms:
        start = date.fromisoformat(st["start_date"])
        has_data = False
        for rows in series_by_target.values():
            by_day = {r["day_utc"][:10]: r for r in rows}
            for k in offsets:
                d = (start + timedelta(days=k)).isoformat()
                r = by_day.get(d)
                if r and r.get("decay_rate_km_per_day") is not None and not r.get("maneuver_suspected"):
                    buckets[k].append(r["decay_rate_km_per_day"])
                    has_data = True
        if has_data:
            used.append({"start_utc": _day_utc(st["start_date"]), "end_utc": _day_utc(st["end_date"]),
                         "peak_kp": st["peak_kp"], "scale": st["scale"]})
    out = []
    for k in offsets:
        vals = buckets[k]
        out.append({
            "offset_days": k, "n": len(vals),
            "mean_decay_rate_km_per_day": round(float(np.mean(vals)), 4) if vals else None,
            "median_decay_rate_km_per_day": round(float(np.median(vals)), 4) if vals else None,
        })
    return out, used


def run(cfg: dict, daily: list[dict], cache_dir, now: datetime,
        spacetrack_creds: tuple[str, str] | None = None,
        primaries: list[dict] | None = None) -> dict:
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
    latest_omm: dict[str, dict] = {}
    for p in (primaries or []):
        if isinstance(p.get("omm"), dict) and p["omm"]:
            latest_omm[str(int(p["norad"]))] = _fast_omm(p["omm"])
    for t in targets:
        nid = int(t["norad"])
        try:
            o = ep.fetch_omm_catnr(nid, cache_dir, cache_hours, spacetrack_creds=spacetrack_creds)
            rec = _snapshot_record(o)
            snaps_by_target[nid].append(rec)
            latest_omm[str(nid)] = _fast_omm(o)
        except Exception as exc:
            provider = "Space-Track/CelesTrak" if spacetrack_creds else "CelesTrak"
            provenance.append({"name": f"{provider} CATNR={nid}", "status": "failed", "error": type(exc).__name__})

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
                "vs_Ap_mean": _safe_corr([r["Ap_mean"] for r in dec], y),
                "theil_sen_vs_f107": _theil_sen([r["f107_adj_mean"] for r in dec], y),
                "theil_sen_vs_Ap": _theil_sen([r["Ap_mean"] for r in dec], y)}

    corr = {"pooled": corr_block(pooled_all),
            "per_target": {t.get("name", str(t["norad"])): corr_block(
                [r for r in pooled_all if r["start_utc"] and r is not None and r in series_out[i]["intervals"]])
                for i, t in enumerate(targets)},
            "caveats": [
                "历史 TLE 快照约周-月间隔，无法分辨小时-天级滞后；逐日滞后分析见 daily_analysis（Space-Track gp_history）。",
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

    # ------------------------------------------------------------------
    # Space-Track gp_history：逐日衰减率、滞后相关、叠加历元、高度分组
    # ------------------------------------------------------------------
    history_targets: list[dict] = []
    for t in targets:
        history_targets.append({"norad": int(t["norad"]), "name": t.get("name", str(t["norad"])), "analysis": True})
    seen_h = {h["norad"] for h in history_targets}
    for p in (primaries or []):
        nid = int(p.get("norad") or p.get("NORAD_CAT_ID"))
        if nid in seen_h:
            continue
        seen_h.add(nid)
        history_targets.append({"norad": nid, "name": str(p.get("name") or p.get("OBJECT_NAME") or nid),
                                "analysis": False})
    weather_map = {r["date"]: r for r in daily}
    history_days = int(cfg.get("history_days", 400))
    history_cache_h = float(cfg.get("history_cache_hours", 168.0))
    start_date = (now.date() - timedelta(days=history_days)).isoformat()
    end_date = now.date().isoformat()
    daily_analysis: dict = {
        "available": False,
        "method": ("逐日衰减率来自 Space-Track gp_history：相邻 GP（间隔≥最小间隔）求 a 的差商，"
                   "按 UTC 日聚合；剔除疑似机动日；F10.7/Kp/Ap/SN 为 GFZ 同 UTC 日值。"),
        "targets": {}, "correlation": {}, "lag_scan": {}, "lag_best": {}, "lag_best_per_target": {},
        "superposed_epoch": [], "storm_events_used": [], "daily_storm_cases": [], "altitude_groups": [],
        "caveats": [
            "gp_history 为公开 TLE 衍生平均根数，非精密星历；逐日衰减率含 TLE 拟合噪声。",
            "日分辨率无法分辨 3 小时级 Kp 响应；滞后扫描步长 1 天。",
            "相关性为统计相关，不代表因果；样本量与显著性见各表。",
        ],
    }
    history_daily: dict[str, list[dict]] = {}

    def _load_history(spec: dict):
        try:
            rows, status = ep.fetch_gp_history_cached(
                spec["norad"], cache_dir, start_date, end_date,
                cache_hours=history_cache_h, spacetrack_creds=spacetrack_creds,
            )
            return spec, rows, status, None
        except Exception as exc:  # noqa: BLE001
            return spec, [], "failed", type(exc).__name__

    if spacetrack_creds and spacetrack_creds[0] and spacetrack_creds[1]:
        with ThreadPoolExecutor(max_workers=4) as ex:
            hist_results = list(ex.map(_load_history, history_targets))
    else:
        hist_results = [(spec, [], "disabled", None) for spec in history_targets]

    daily_maps: dict[str, list[dict]] = {}
    target_daily: dict[str, list[dict]] = {}
    for spec, rows, status, err in hist_results:
        nid = spec["norad"]
        if rows:
            recs = [_snapshot_record(o) for o in rows if o.get("EPOCH")]
            dl = _build_daily(recs, weather_map, cfg)
            history_daily[str(nid)] = dl
            if spec.get("analysis"):
                target_daily[spec["name"]] = dl
        provenance.append({
            "name": f"Space-Track gp_history CATNR={nid}", "status": status,
            **({"rows": len(rows)} if rows else {}),
            **({"error": err} if err else {}),
        })

    if target_daily:
        daily_analysis["available"] = True
        hist_dates = [r["day_utc"][:10] for rows in target_daily.values() for r in rows]
        first_day, last_day = (min(hist_dates), max(hist_dates)) if hist_dates else (None, None)
        # 目标统计（高度、衰减率均值/中位数/极值、B*、机动）
        alt_bands = cfg.get("altitude_bands_km") or [
            {"name": "低轨-低（≤450 km）", "max_altitude_km": 450},
            {"name": "低轨-中（450–800 km）", "max_altitude_km": 800},
            {"name": "低轨-高（>800 km）", "max_altitude_km": None},
        ]
        groups: dict[str, dict] = {b["name"]: {"name": b["name"], "targets": [], "rates": []} for b in alt_bands}
        for t in targets:
            name = t.get("name", str(t["norad"]))
            rows = target_daily.get(name) or []
            if not rows:
                continue
            valid = [r for r in rows if r.get("decay_rate_km_per_day") is not None and not r.get("maneuver_suspected")]
            rates = [r["decay_rate_km_per_day"] for r in valid]
            alt = float(np.mean([r["altitude_km"] for r in rows])) if rows else None
            bstars = [r["bstar"] for r in rows if r.get("bstar") is not None]
            maneuvers = [{"day_utc": r["day_utc"], "maneuver_da_km": r["maneuver_da_km"],
                          "decay_rate_km_per_day": r["decay_rate_km_per_day"]}
                         for r in rows if r.get("maneuver_suspected")][:30]
            daily_analysis["targets"][name] = {
                "norad": int(t["norad"]), "name": name, "altitude_km": round(alt, 1) if alt is not None else None,
                "n_days": len(rows), "n_valid_days": len(valid), "n_maneuver_days": sum(1 for r in rows if r.get("maneuver_suspected")),
                "mean_decay_rate_km_per_day": round(float(np.mean(rates)), 4) if rates else None,
                "median_decay_rate_km_per_day": round(float(np.median(rates)), 4) if rates else None,
                "max_decay_rate_km_per_day": round(float(np.max(rates)), 4) if rates else None,
                "min_decay_rate_km_per_day": round(float(np.min(rates)), 4) if rates else None,
                "bstar_latest": round(bstars[-1], 7) if bstars else None,
                "bstar_mean": round(float(np.mean(bstars)), 7) if bstars else None,
                "maneuvers": maneuvers,
                "first_day_utc": rows[0]["day_utc"] if rows else None,
                "last_day_utc": rows[-1]["day_utc"] if rows else None,
                "source": "Space-Track gp_history",
            }
            if alt is not None:
                band = None
                for b in alt_bands:
                    if b.get("max_altitude_km") is None or alt <= float(b["max_altitude_km"]):
                        band = b["name"]
                        break
                if band:
                    groups[band]["targets"].append(name)
                    groups[band]["rates"].extend(rates)
        daily_analysis["altitude_groups"] = [
            {"name": g["name"], "targets": g["targets"], "n_days": len(g["rates"]),
             "mean_decay_rate_km_per_day": round(float(np.mean(g["rates"])), 4) if g["rates"] else None,
             "median_decay_rate_km_per_day": round(float(np.median(g["rates"])), 4) if g["rates"] else None}
            for g in groups.values()
        ]
        daily_analysis["correlation"] = {
            "pooled": _corr_daily([r for rows in target_daily.values() for r in rows]),
            "per_target": {name: _corr_daily(rows) for name, rows in target_daily.items()},
        }
        max_lag = int(cfg.get("lag_max_days", 10))
        pts, best, per_best = _lag_scan(target_daily, weather_map, ("f107_adj", "Ap", "kp_max"), max_lag)
        daily_analysis["lag_scan"] = pts
        daily_analysis["lag_best"] = best
        daily_analysis["lag_best_per_target"] = per_best
        # 叠加历元（-3..+7 天）与逐日磁暴倍数
        d_storms = [s for s in _daily_storms(daily) if first_day and last_day and s["end_date"] >= first_day
                    and s["start_date"] <= last_day]
        se, used = _superposed_epoch(target_daily, d_storms, range(-3, 8))
        daily_analysis["superposed_epoch"] = se
        daily_analysis["storm_events_used"] = used
        daily_cases = []
        for st in d_storms[:8]:
            s0 = date.fromisoformat(st["start_date"])
            s1 = date.fromisoformat(st["end_date"])
            per_t = {}
            for name, rows in target_daily.items():
                by_day = {r["day_utc"][:10]: r for r in rows}
                storm_vals = [by_day[(s0 + timedelta(days=k)).isoformat()] for k in range(0, (s1 - s0).days + 1)
                              if (s0 + timedelta(days=k)).isoformat() in by_day]
                storm_rates = [r["decay_rate_km_per_day"] for r in storm_vals
                               if r.get("decay_rate_km_per_day") is not None and not r.get("maneuver_suspected")]
                valid_all = [r for r in rows if r.get("decay_rate_km_per_day") is not None
                             and not r.get("maneuver_suspected") and r.get("Ap") is not None]
                ap_med = float(np.median([r["Ap"] for r in valid_all])) if valid_all else None
                quiet = [r["decay_rate_km_per_day"] for r in valid_all if ap_med is not None and r["Ap"] <= ap_med]
                q_med = float(np.median(quiet)) if quiet else None
                s_mean = float(np.mean(storm_rates)) if storm_rates else None
                per_t[name] = {
                    "storm_mean_decay_km_per_day": round(s_mean, 4) if s_mean is not None else None,
                    "quiet_median_decay_km_per_day": round(q_med, 4) if q_med is not None else None,
                    "ratio_to_quiet": round(s_mean / q_med, 2) if (s_mean is not None and q_med) else None,
                    "n_storm_days": len(storm_rates), "n_quiet_days": len(quiet),
                }
            daily_cases.append({
                "start_utc": _day_utc(st["start_date"]), "end_utc": _day_utc(st["end_date"]),
                "peak_kp": st["peak_kp"], "scale": st["scale"], "per_target": per_t,
            })
        daily_analysis["daily_storm_cases"] = daily_cases
        daily_analysis["history_window"] = {"start_utc": _day_utc(first_day), "end_utc": _day_utc(last_day)}

    return {
        "generated_at": iso_z(now),
        "method": {
            "a_km": "a = (mu / n^2)^(1/3), n = MEAN_MOTION*2*pi/86400, mu=398600.4418 km^3/s^2",
            "altitude_reference_km": RE,
            "decay_rate": "decay_rate = -(a_end - a_start)/(t_end - t_start) [km/day]，正值为高度衰减",
            "maneuver_flag": (f"净升轨 da>{float(cfg.get('maneuver_positive_da_km', 0.05))} km 或 "
                              f"decay_rate<{maneuver_threshold} km/day 视为疑似机动，不纳入自然衰减统计"),
        },
        "series": series_out,
        "correlation": corr,
        "storm_cases": storm_cases[:8],
        "history_daily": history_daily,
        "latest_omm": latest_omm,
        "daily_analysis": daily_analysis,
        "provenance": provenance,
        "notes": [
            "轨道衰减率由公开 TLE/GP 平均运动换算，数值受 TLE 精度、未知机动与轨道寿命事件影响。",
            "F10.7/Ap/Kp 来自 GFZ 日值文件（CC BY 4.0）；地磁暴由 Kp_max>=5 判定，G 级按 NOAA 标准映射。",
        ],
    }
