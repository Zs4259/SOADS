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
