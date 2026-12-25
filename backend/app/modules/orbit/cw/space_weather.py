"""空间天气接入与标准化（纯计算返回 bundle，不落盘）。

实时快照主源：SOADS 进程内空间天气适配器（NOAA SWPC / NASA DONKI，gateway_override 传入；保留 base_url 兼容旧调用）；
历史日值：GFZ Kp/ap/Ap/SN/F10.7；事件补充：NOAA SWPC GOES / NASA DONKI。
"""
from __future__ import annotations

import gzip
from datetime import date, datetime, timedelta, timezone

from .util import UpstreamError, cache_fresh, http_get, iso_z, parse_utc

GFZ_URL = "https://kp.gfz.de/fileadmin/files_for_gfz_cms/Kp_ap_Ap_SN_F107_since_1932.txt"
NOAA_F107_URL = "https://services.swpc.noaa.gov/json/f107_cm_flux.json"
NOAA_KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
NOAA_XRAY_URL = "https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json"
NOAA_FLARES_URL = "https://services.swpc.noaa.gov/json/goes/primary/xray-flares-7-day.json"
DONKI_BASE = "https://api.nasa.gov/DONKI"


def storm_level(kp_max: float | None) -> str:
    if kp_max is None or kp_max < 5:
        return "G0"
    return f"G{min(5, max(1, int(kp_max) - 4))}"


def xray_class(flux: float | None) -> str | None:
    if not flux or flux <= 0:
        return None
    for letter, base in (("X", 1e-4), ("M", 1e-5), ("C", 1e-6), ("B", 1e-7), ("A", 1e-8)):
        if flux >= base:
            return f"{letter}{flux / base:.1f}"
    return f"A{flux / 1e-8:.1f}"


def parse_gfz(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        p = line.split()
        if len(p) < 28:
            continue
        try:
            y, m, d = int(p[0]), int(p[1]), int(p[2])
            kp = [float(x) for x in p[7:15]]
            ap = [int(float(x)) for x in p[15:23]]
            ap_daily = int(float(p[23]))
            sn = int(float(p[24]))
            f107obs, f107adj = float(p[25]), float(p[26])
        except ValueError:
            continue
        kv = [k for k in kp if k >= 0]
        rows.append({
            "date": f"{y:04d}-{m:02d}-{d:02d}", "kp_max": round(max(kv), 3) if kv else None,
            "kp_mean": round(sum(kv) / len(kv), 3) if kv else None,
            "kp_3h": [round(k, 3) if k >= 0 else None for k in kp],
            "ap_3h": [a if a >= 0 else None for a in ap],
            "ap_max": max([a for a in ap if a >= 0], default=None),
            "Ap": ap_daily if ap_daily >= 0 else None, "SN": sn if sn >= 0 else None,
            "f107_obs": f107obs if f107obs > 0 else None,
            "f107_adj": f107adj if f107adj > 0 else None,
        })
    for i, r in enumerate(rows):
        r["storm_scale"] = storm_level(r["kp_max"])
        win = [x["f107_adj"] for x in rows[max(0, i - 40): i + 41] if x["f107_adj"]]
        r["f107_81d"] = round(sum(win) / len(win), 2) if len(win) >= 20 else None
    return rows


def parse_noaa_f107(data: list[dict]) -> dict:
    by_day: dict[str, dict] = {}
    latest = None
    latest_90d = None
    for rec in sorted(data, key=lambda x: x.get("time_tag", "")):
        tag = rec.get("time_tag", "")
        flux = rec.get("flux")
        if not tag or flux is None:
            continue
        day = tag[:10]
        d = {"time_tag": tag, "flux": flux, "schedule": rec.get("reporting_schedule")}
        if rec.get("ninety_day_mean") is not None:
            d["ninety_day_mean"] = rec["ninety_day_mean"]
            latest_90d = {"value": rec["ninety_day_mean"], "time_tag": tag}
        if rec.get("reporting_schedule") == "Noon" or day not in by_day:
            by_day[day] = d
        latest = {"time_tag": tag, "flux": flux}
    return {"by_day": by_day, "latest": latest, "latest_90d": latest_90d}


def parse_noaa_kp(data) -> list[dict]:
    out = []
    if not data:
        return out
    if isinstance(data[0], dict):
        for r in data:
            out.append({"time": r["time_tag"], "kp": float(r["Kp"])})
    else:
        idx = {k: i for i, k in enumerate(data[0])}
        for r in data[1:]:
            out.append({"time": r[idx["time_tag"]], "kp": float(r[idx["Kp"]])})
    return out


def parse_goes_flares(data: list[dict]) -> list[dict]:
    out = [{"begin_time": r.get("begin_time") or r.get("time_tag"),
            "max_time": r.get("max_time") or r.get("time_tag"),
            "end_time": r.get("end_time"),
            "max_class": r.get("max_class") or r.get("begin_class"),
            "peak_flux_wm2": r.get("max_xrlong"), "source": "NOAA SWPC GOES"} for r in data]
    out.sort(key=lambda x: x.get("max_time") or "", reverse=True)
    return out


def parse_donki_flr(items: list[dict]) -> list[dict]:
    out = [{"id": r.get("flrID"), "begin_time": r.get("beginTime"), "peak_time": r.get("peakTime"),
            "class": r.get("classType"), "source_location": r.get("sourceLocation"),
            "source": "NASA DONKI FLR"} for r in items]
    out.sort(key=lambda x: x.get("peak_time") or "", reverse=True)
    return out


def parse_donki_cme(items: list[dict]) -> list[dict]:
    out = []
    for r in items:
        analyses = r.get("cmeAnalyses") or []
        best = next((a for a in analyses if a.get("isMostAccurate")), analyses[0] if analyses else {})
        out.append({"id": r.get("activityID"), "start_time": r.get("startTime"),
                    "source_location": r.get("sourceLocation") or "",
                    "speed_km_s": best.get("speed"), "note": (r.get("note") or "")[:200],
                    "source": "NASA DONKI CME"})
    out.sort(key=lambda x: x.get("start_time") or "", reverse=True)
    return out


def derive_storms(daily_tail: list[dict]) -> list[dict]:
    storms, cur = [], []
    for r in daily_tail:
        if r["kp_max"] is not None and r["kp_max"] >= 5:
            cur.append(r)
        elif cur:
            storms.append(cur)
            cur = []
    if cur:
        storms.append(cur)
    out = []
    for grp in storms:
        peak = max(grp, key=lambda x: x["kp_max"] or 0)
        out.append({"id": f"GFZ-{grp[0]['date']}", "start_date": grp[0]["date"],
                    "end_date": grp[-1]["date"], "days": len(grp),
                    "peak_kp": peak["kp_max"], "scale": storm_level(peak["kp_max"]),
                    "source": "GFZ Kp (derived)"})
    out.reverse()
    return out


def dedupe_alerts(alerts: list[dict]) -> list[dict]:
    seen, out = set(), []
    for a in alerts:
        key = (a.get("product_id"), (a.get("summary") or "").strip())
        if key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out


def _gfz_text(cache_dir, now, cache_hours: float = 6.0) -> str:
    path = cache_dir / "gfz" / "Kp_ap_Ap_SN_F107_since_1932.txt"
    if cache_fresh(path, cache_hours):
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", errors="replace")
    r = http_get(GFZ_URL, timeout=120.0, retries=1)
    content = r.content
    if content[:2] == b"\x1f\x8b":
        content = gzip.decompress(content)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return content.decode("utf-8", errors="replace")


def fetch_gateway(base_url: str, now: datetime, timeout: float = 10.0) -> dict:
    base = base_url.rstrip("/")
    prov: dict = {"gateway": base}
    current = None
    events: list = []
    history: list = []
    try:
        r = http_get(f"{base}/api/v1/space-weather/current", timeout=timeout, retries=1)
        current = r.json()
        prov["current"] = {"status": "ok"}
    except Exception as exc:
        prov["current"] = {"status": "failed", "error": type(exc).__name__}
    try:
        r = http_get(f"{base}/api/v1/space-weather/events", params={"limit": 20},
                     timeout=timeout, retries=0)
        events = r.json().get("data") or []
        prov["events"] = {"status": "ok"}
    except Exception as exc:
        prov["events"] = {"status": "failed", "error": type(exc).__name__}
    try:
        r = http_get(f"{base}/api/v1/probe/space/timeseries",
                     params={"hours": 72, "source": "swpc", "limit": 5000},
                     timeout=timeout, retries=0)
        history = r.json().get("data", {}).get("points") or []
        prov["history"] = {"status": "ok"}
    except Exception as exc:
        prov["history"] = {"status": "failed", "error": type(exc).__name__}
    return {"current": current, "events": events, "history": history, "provenance": prov}


def run(cfg: dict, cache_dir, base_url: str, now: datetime,
        gateway_override: dict | None = None) -> dict:
    """获取并标准化空间天气；返回 bundle（含 daily_all 供衰减分析/缓存）。

    gateway_override: 进程内适配器传入的 {source_name, current:{data,meta}, events, history}。
    """
    cache_dir = cache_dir
    start = cfg.get("analysis_start_date", "2023-01-01")
    events_days = int(cfg.get("events_days", 30))
    if gateway_override is not None:
        gw = gateway_override
    else:
        gw = fetch_gateway(base_url, now, timeout=float(cfg.get("gateway_timeout_s", 10.0)))
    provenance = [{"name": gw.get("source_name") or "ENV Gateway",
                   "status": "ok" if (gw["current"] or {}).get("data") else "failed",
                   "fetched_at": iso_z(now)}]

    daily = [r for r in parse_gfz(_gfz_text(cache_dir, now)) if r["date"] >= start]
    provenance.append({"name": "GFZ Kp/ap/Ap/SN/F10.7", "status": "ok", "rows": len(daily),
                       "fetched_at": iso_z(now)})

    noaa_f107 = None
    try:
        noaa_f107 = parse_noaa_f107(http_get(NOAA_F107_URL, timeout=25.0, retries=1).json())
        provenance.append({"name": "NOAA SWPC F10.7", "status": "ok", "fetched_at": iso_z(now)})
    except Exception as exc:
        provenance.append({"name": "NOAA SWPC F10.7", "status": "failed", "error": type(exc).__name__})

    goes_flares = []
    try:
        goes_flares = parse_goes_flares(http_get(NOAA_FLARES_URL, timeout=25.0, retries=1).json())
        provenance.append({"name": "NOAA SWPC GOES flares", "status": "ok", "rows": len(goes_flares)})
    except Exception as exc:
        provenance.append({"name": "NOAA SWPC GOES flares", "status": "failed", "error": type(exc).__name__})

    if noaa_f107:
        by_date = {r["date"]: r for r in daily}
        for day, rec in noaa_f107["by_day"].items():
            if day in by_date:
                by_date[day]["f107_noaa"] = rec["flux"]
            elif day >= start:
                daily.append({"date": day, "kp_max": None, "kp_mean": None, "ap_max": None, "Ap": None,
                              "SN": None, "f107_obs": None, "f107_adj": None, "f107_81d": None,
                              "storm_scale": "G0", "f107_noaa": rec["flux"]})
        daily.sort(key=lambda r: r["date"])

    current: dict = {"observed_at": None, "fetched_at": iso_z(now), "degraded": False, "warnings": []}
    gcur = gw["current"]
    if gcur and gcur.get("data"):
        d = gcur["data"]
        for k in ("observed_at", "kp", "kp_observed_at", "dst_nt", "dst_observed_at",
                  "proton_flux_gt10mev_pfu", "proton_flux_gt100mev_pfu", "electron_flux_gt2mev_pfu",
                  "xray_flux_wm2", "xray_class", "solar_wind_speed_kms",
                  "solar_wind_density_pcm3", "bz_nt", "imf_bt_nt"):
            if k in d:
                current[k] = d[k]
        current["alerts"] = dedupe_alerts(d.get("alerts") or gw["events"] or [])
        meta = gcur.get("meta") or {}
        current["gateway_stale"] = bool(meta.get("stale", False))
    else:
        current["degraded"] = True
        current["warnings"].append("空间天气实时上游不可达，使用历史/直连降级数据")
        current["alerts"] = dedupe_alerts(gw["events"] or [])
    if noaa_f107 and noaa_f107.get("latest"):
        current["f107_sfu"] = noaa_f107["latest"]["flux"]
        current["f107_observed_at"] = noaa_f107["latest"]["time_tag"]
        d90 = noaa_f107.get("latest_90d") or {}
        current["f107_90d_mean"] = d90.get("value")
    if current.get("f107_sfu") is None and daily:
        last = next((r for r in reversed(daily) if r.get("f107_obs")), None)
        if last:
            current["f107_sfu"] = last["f107_obs"]
            current["f107_observed_at"] = last["date"]
            current["f107_90d_mean"] = last.get("f107_81d")
    current["f107_81d_mean"] = daily[-1].get("f107_81d") if daily else None

    end_d = now.date()
    start_d = end_d - timedelta(days=events_days)
    donki = {"flares": [], "cmes": []}
    for kind, parser, key in (("FLR", parse_donki_flr, "flares"), ("CME", parse_donki_cme, "cmes")):
        try:
            donki_params = {"startDate": start_d.isoformat(), "endDate": end_d.isoformat()}
            api_key = str(cfg.get("donki_api_key") or "").strip()
            if api_key:
                donki_params["api_key"] = api_key
            r = http_get(f"{DONKI_BASE}/{kind}", params=donki_params, timeout=25.0, retries=1)
            items = r.json()
            donki[key] = parser(items if isinstance(items, list) else [])
            provenance.append({"name": f"NASA DONKI {kind}", "status": "ok"})
        except Exception as exc:
            provenance.append({"name": f"NASA DONKI {kind}", "status": "failed", "error": type(exc).__name__})

    tail = [r for r in daily if r["date"] >= (now.date() - timedelta(days=365)).isoformat()]
    daily_chart = daily[-int(cfg.get("daily_chart_days", 120)):]
    history = [{k: p.get(k) for k in ("time", "kp", "dst_nt", "xray_flux_wm2", "xray_class",
                                      "proton_flux_gt10mev_pfu", "solar_wind_speed_kms", "bz_nt")}
               for p in gw["history"]]
    return {
        "generated_at": iso_z(now), "current": current, "daily": daily_chart,
        "daily_all": daily, "history_72h": history,
        "events": {"alerts": current.get("alerts") or [],
                   "flares_goes_7d": goes_flares[:30],
                   "flares_donki_30d": donki["flares"][:30],
                   "cmes_donki_30d": donki["cmes"][:30],
                   "geomagnetic_storms_gfz_1y": derive_storms(tail)[:20]},
        "provenance": provenance,
    }
