"""orbit 算法核心离线测试（不依赖网络）。"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

from app.modules.orbit.cw import decay, ephemeris, pc, propagate as pg, screening, space_weather

TLE_01A = {
    "name": "ZHIHUI TIANWANG-1 01A",
    "l1": "1 59705U 24087A   26350.60865442  .00000113  00000+0  00000+0 0  9991",
    "l2": "2 59705  53.1342 163.0621 0031828 200.8961 158.9913  2.00560407 18967",
}


def test_pc_matches_nasa_cara_official_cases():
    val = pc.validate_against_cara(rel_tol=0.001)
    assert val["all_pass"] is True, val
    assert len(val["cases"]) == 3
    for c in val["cases"]:
        assert c["rel_error"] <= 0.001


def test_assumed_covariance_is_psd():
    r = np.array([26560.0, 0.0, 0.0])
    v = np.array([0.0, 3.87, 0.0])
    cov = pc.assumed_covariance(r, v, 0.3, 1.5, 0.5)
    assert np.allclose(cov, cov.T)
    w = np.linalg.eigvalsh(cov)
    assert np.allclose(sorted(w), [0.09, 0.25, 2.25], rtol=1e-9)


def test_tle_to_omm_and_mean_elements():
    o = ephemeris.tle_to_omm(TLE_01A["l1"], TLE_01A["l2"], TLE_01A["name"])
    assert o["NORAD_CAT_ID"] == 59705
    assert o["OBJECT_ID"] == "24087A"
    assert o["OBJECT_NAME"] == "ZHIHUI TIANWANG-1 01A"
    assert abs(o["MEAN_MOTION"] - 2.00560407) < 1e-9
    assert abs(o["ECCENTRICITY"] - 0.0031828) < 1e-9
    assert abs(o["INCLINATION"] - 53.1342) < 1e-6
    assert o["BSTAR"] == 0.0
    ep = pg.parse_epoch(o["EPOCH"])
    assert (ep.year, ep.month, ep.day) == (2026, 12, 16)
    me = pg.mean_elements(o)
    assert 26500 < me["a_km"] < 26600
    assert 20000 < me["perigee_alt_km"] < 20200
    assert 20200 < me["apogee_alt_km"] < 20400


def test_omm_to_satrec_propagation_sane():
    o = ephemeris.tle_to_omm(TLE_01A["l1"], TLE_01A["l2"], TLE_01A["name"])
    sat, epoch_jd = pg.omm_to_satrec(o)
    err, r, v = sat.sgp4(epoch_jd, 0.0)
    assert err == 0
    alt = float(np.linalg.norm(np.asarray(r)) - pg.RE)
    assert 19800 < alt < 20500
    assert 3.0 < float(np.linalg.norm(np.asarray(v))) < 5.0


def test_classify_level_boundaries():
    levels = {"red": 1.0, "orange": 3.0, "yellow": 5.0}
    assert screening.classify(0.5, levels) == "red"
    assert screening.classify(1.0, levels) == "orange"
    assert screening.classify(2.999, levels) == "orange"
    assert screening.classify(3.0, levels) == "yellow"
    assert screening.classify(5.0, levels) == "yellow"
    assert screening.classify(5.0001, levels) == "blue"


def test_space_weather_parsers():
    text = "\n".join([
        "# header",
        "2024 05 11  10  10.5 1234  1  9.000  9.000  8.667  8.000  7.333  6.000  5.000  4.000  400  400  300  250  200  150  100   80  271 150 213.7 210.5 2",
        "2026 12 16  20  20.5 1234  1  1.333  2.000  1.667  2.000  1.000  2.000  1.667  0.667    5    7    6    7    4    7    6    3     6  26   88.5   85.8 2",
    ])
    rows = space_weather.parse_gfz(text)
    assert len(rows) == 2
    assert rows[0]["date"] == "2024-05-11"
    assert rows[0]["kp_max"] == 9.0 and rows[0]["storm_scale"] == "G5"
    assert rows[1]["storm_scale"] == "G0"
    assert space_weather.storm_level(5.667) == "G1"
    assert space_weather.storm_level(6.0) == "G2"
    assert space_weather.storm_level(7.333) == "G3"
    assert space_weather.storm_level(8.667) == "G4"
    assert space_weather.xray_class(5.173e-7) == "B5.2"
    assert space_weather.xray_class(None) is None


def test_noaa_f107_and_dedupe_alerts():
    data = [
        {"time_tag": "2026-12-15T17:00:00", "flux": 93.0, "reporting_schedule": "Morning", "ninety_day_mean": None},
        {"time_tag": "2026-12-15T20:00:00", "flux": 93.0, "reporting_schedule": "Noon", "ninety_day_mean": 109.0},
        {"time_tag": "2026-12-16T22:00:00", "flux": 88.0, "reporting_schedule": "Afternoon", "ninety_day_mean": None},
    ]
    res = space_weather.parse_noaa_f107(data)
    assert res["latest"]["flux"] == 88.0
    assert res["latest_90d"]["value"] == 109.0
    alerts = [
        {"product_id": "A20F", "summary": "WATCH: G1", "issued_at": "2026-12-17T08:37:00Z"},
        {"product_id": "A20F", "summary": "WATCH: G1", "issued_at": "2026-12-17T08:36:00Z"},
        {"product_id": "A30F", "summary": "WARNING: G3", "issued_at": "2026-12-17T09:00:00Z"},
    ]
    assert len(space_weather.dedupe_alerts(alerts)) == 2


def test_decay_correlation_helper():
    res = decay._safe_corr([1, 2, 3, 4, 5], [2, 4, 5, 4, 5])
    assert res["n"] == 5
    assert res["pearson_r"] is not None and res["pearson_r"] > 0.7
    assert 0 <= res["pearson_p"] <= 1
    short = decay._safe_corr([1, 2], [3, 4])
    assert short["pearson_r"] is None


def test_screening_requires_platform_time():
    import pytest
    with pytest.raises(ValueError):
        screening.run({}, [], [], now=datetime(2026, 12, 21))  # naive datetime 拒绝
    with pytest.raises(ValueError):
        screening.run({}, [], [], now="2026-12-21T01:00:00Z")
    # 带时区的 now 通过时间校验，随后因缺少 screening 配置报 KeyError（说明不是时间校验错误）
    with pytest.raises(KeyError):
        screening.run({}, [], [], now=datetime(2026, 12, 21, tzinfo=timezone.utc))


def test_classify_speed_escalation_and_rtn_components():
    levels = {"red": 1.0, "orange": 3.0, "yellow": 5.0}
    speed_cfg = {"enabled": True, "min_rel_speed_km_s": 10.0, "max_miss_distance_km": 10.0}
    assert screening.classify(8.0, levels) == "blue"
    assert screening.classify(8.0, levels, 12.0, speed_cfg) == "yellow"  # 高速接近升级
    assert screening.classify(8.0, levels, 8.0, speed_cfg) == "blue"
    assert screening.classify(12.0, levels, 14.0, speed_cfg) == "blue"   # 超出升级距离
    comp = screening._rtn_components(np.array([7000.0, 0.0, 0.0]), np.array([0.0, 7.5, 0.0]),
                                     np.array([1.0, 2.0, 3.0]))
    assert comp == {"radial": 1.0, "in_track": 2.0, "cross_track": 3.0}


def test_teme_to_ecef_gmst_and_geodetic():
    # J2000.0 时刻 GMST = 280.46061837°
    assert abs(np.degrees(pg.gmst_rad(2451545.0)) - 280.46061837) < 1e-6
    # 惯性系中位于格林尼治子午面上方的点，旋转后经度应为 0
    theta = pg.gmst_rad(2460000.5, 0.25)
    r_teme = np.array([7000.0 * np.cos(theta), 7000.0 * np.sin(theta), 0.0])
    r_ecef = pg.teme_to_ecef(r_teme, 2460000.5, 0.25)
    assert abs(r_ecef[1]) < 1e-6 and abs(r_ecef[0] - 7000.0) < 1e-6
    lat, lon, alt = pg.ecef_to_geodetic(np.array([6378.137, 0.0, 0.0]))
    assert abs(lat) < 1e-9 and abs(lon) < 1e-9 and abs(alt) < 1e-3
    b_pole = 6378.137 * (1.0 - 1.0 / 298.257223563)
    lat2, lon2, alt2 = pg.ecef_to_geodetic(np.array([0.0, 0.0, b_pole + 500.0]))
    assert abs(lat2 - 90.0) < 1e-6 and abs(alt2 - 500.0) < 1e-2


def test_daily_decay_maneuver_and_stats():
    from datetime import timedelta
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    recs = []
    # 正常衰减 0.05 km/day，持续 5 天
    for i in range(6):
        recs.append({"epoch": t0 + timedelta(days=i), "a_km": 6800.0 - 0.05 * i, "bstar": 1e-4})
    # 第 6–7 天轨道保持（半长轴正向突增 0.6 km）
    recs.append({"epoch": t0 + timedelta(days=7), "a_km": recs[-1]["a_km"] + 0.6, "bstar": 1e-4})
    recs.append({"epoch": t0 + timedelta(days=8), "a_km": recs[-1]["a_km"] - 0.05, "bstar": 1e-4})
    weather = {"2026-01-0%d" % d: {"date": "2026-01-0%d" % d, "Ap": 10, "kp_max": 2.0,
                                    "f107_adj": 90.0, "f107_81d": 95.0, "SN": 60}
               for d in range(1, 9)}
    rows = decay._build_daily(recs, weather, {"min_interval_hours": 6.0, "max_interval_days": 5.0,
                                              "maneuver_threshold_km_per_day": -0.2,
                                              "maneuver_positive_da_km": 0.05})
    assert len(rows) == 7
    rates = [r["decay_rate_km_per_day"] for r in rows[:5]]
    assert all(abs(x - 0.05) < 1e-6 for x in rates)
    mane = [r for r in rows if r["maneuver_suspected"]]
    assert len(mane) == 1 and abs(mane[0]["maneuver_da_km"] - 0.6) < 1e-6
    assert rows[-1]["decay_rate_km_per_day"] == 0.05
    corr = decay._corr_daily(rows)
    assert corr["n_days_used"] >= 5
    assert corr["vs_f107_adj"]["n"] >= 5


def test_lag_scan_and_superposed_epoch_synthetic():
    from datetime import date, timedelta
    base = date(2026, 1, 1)
    weather = {}
    for i in range(20):
        d = (base + timedelta(days=i)).isoformat()
        kp = 7.0 if i == 10 else 2.0
        weather[d] = {"date": d, "kp_max": kp, "Ap": 90 if kp >= 5 else 5,
                      "f107_adj": 80 + i, "f107_81d": 85.0, "SN": 50 + i}
    # 衰减率随前一天 Kp 变化（滞后 1 天）
    rows = []
    for i in range(20):
        d = (base + timedelta(days=i)).isoformat()
        prev_kp = weather[(base + timedelta(days=i - 1)).isoformat()]["kp_max"] if i > 0 else 2.0
        rows.append({"day_utc": f"{d}T00:00:00Z", "decay_rate_km_per_day": 0.05 + 0.05 * (prev_kp - 2.0),
                     "maneuver_suspected": False})
    pts, best, per_best = decay._lag_scan({"X": rows}, weather, ("kp_max",), 3)
    assert best["kp_max"]["lag_days"] == 1 and best["kp_max"]["pearson_r"] > 0.95
    assert len(pts["kp_max"]) == 4
    assert per_best["X"]["kp_max"]["lag_days"] == 1
    storms = decay._daily_storms([weather[(base + timedelta(days=i)).isoformat()] for i in range(20)])
    assert len(storms) == 1 and storms[0]["peak_kp"] == 7.0
    se, used = decay._superposed_epoch({"X": rows}, storms, range(-1, 3))
    assert len(used) == 1 and len(se) == 4
    by_off = {p["offset_days"]: p for p in se}
    assert by_off[1]["mean_decay_rate_km_per_day"] > by_off[0]["mean_decay_rate_km_per_day"]


def test_omm_to_satrec_matches_twoline2rv_and_epoch():
    """闭环校验：OMM->Satrec(WGS-72) 与 python-sgp4 官方 TLE 解析在 0–168h 位置一致（<1e-3 km）。"""
    from sgp4.api import Satrec, WGS72
    o = ephemeris.tle_to_omm(TLE_01A["l1"], TLE_01A["l2"], TLE_01A["name"])
    sat_omm, epoch_jd = pg.omm_to_satrec(o)
    sat_tle = Satrec.twoline2rv(TLE_01A["l1"], TLE_01A["l2"], WGS72)
    assert abs((sat_tle.jdsatepoch + sat_tle.jdsatepochF) - epoch_jd) < 1e-8
    jd0, fr0 = pg.utc_to_jd(pg.parse_epoch(o["EPOCH"]))
    max_err = 0.0
    for hours in (0, 6, 24, 72, 120, 168):
        ft = fr0 + hours / 24.0
        carry = int(np.floor(ft))
        e1, r1, _ = sat_omm.sgp4(jd0 + carry, ft - carry)
        e2, r2, _ = sat_tle.sgp4(jd0 + carry, ft - carry)
        assert e1 == 0 and e2 == 0
        max_err = max(max_err, float(np.linalg.norm(np.asarray(r1) - np.asarray(r2))))
    assert max_err < 1e-3, max_err


def test_screening_report_is_self_consistent_with_sgp4_at_reported_tca():
    """闭环校验：报告的最小距离/相对速度/RTN/位置必须能用同一 SGP4 在报告 TCA 整秒复现。"""
    from datetime import timedelta
    o1 = ephemeris.tle_to_omm(TLE_01A["l1"], TLE_01A["l2"], TLE_01A["name"])
    o2 = dict(o1)
    o2.update({"NORAD_CAT_ID": 99999, "OBJECT_NAME": "SYNTHETIC DEBRIS", "OBJECT_TYPE": "DEBRIS",
               "MEAN_MOTION": float(o1["MEAN_MOTION"]) - 5e-7,
               "MEAN_ANOMALY": (float(o1["MEAN_ANOMALY"]) + 0.0008) % 360.0})
    ep = pg.parse_epoch(o1["EPOCH"])
    now = ep.replace(second=0, microsecond=0) + timedelta(minutes=1)
    cfg = {
        "screening": {
            "horizon_days": 7, "step_seconds": 60, "threshold_km": 5.0, "watch_radius_km": 25.0,
            "merge_window_minutes": 10, "max_rel_speed_km_s": 16.0, "epoch_stale_days": 7.0,
            "levels_km": {"red": 1.0, "orange": 3.0, "yellow": 5.0},
            "speed_escalation": {"enabled": True, "min_rel_speed_km_s": 10.0, "max_miss_distance_km": 10.0},
        },
        "catalog": {"max_epoch_age_days": 30.0, "shell_margin_km": 80.0},
        "pc_demo": {"enabled": False},
    }
    res = screening.run(cfg, [o1], [o2], now=now)
    events = res["events"]
    assert events, res["catalog"]["stats"]
    s1, _ = pg.omm_to_satrec(o1)
    s2, _ = pg.omm_to_satrec(o2)
    for ev in events:
        tca = pg.parse_epoch(ev["tca_utc"])
        jd, fr = pg.utc_to_jd(tca)
        e1, r1, v1 = s1.sgp4(jd, fr)
        e2, r2, v2 = s2.sgp4(jd, fr)
        assert e1 == 0 and e2 == 0
        r1, r2, v1, v2 = (np.asarray(x, float) for x in (r1, r2, v1, v2))
        drel = r1 - r2
        assert abs(float(np.linalg.norm(drel)) - ev["miss_distance_km"]) < 1e-2
        assert abs(float(np.linalg.norm(v1 - v2)) - ev["relative_speed_kms"]) < 1e-3
        comp = screening._rtn_components(r1, v1, drel)
        for k in ("radial", "in_track", "cross_track"):
            assert abs(comp[k] - ev["components_rtn_km"][k]) < 1e-2
        assert np.allclose(r1, ev["primary_position_teme_km"], atol=0.02)
