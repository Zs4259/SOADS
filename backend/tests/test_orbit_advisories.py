"""空间天气预警播报：SWPC / DONKI / D-RAP / OVATION 解析与缓存回退测试（不联网）。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.modules.orbit.cw import advisories as adv

NOW = datetime(2026, 12, 24, 21, 0, tzinfo=timezone.utc)


def _msg(*lines: str) -> str:
    return "\r\n".join(lines)


def test_swpc_alerts_classify_scale_severity_and_filter():
    raw = [
        {"product_id": "K06A", "issue_datetime": "2026-12-24 20:46:40.557", "message": _msg(
            "Space Weather Message Code: ALTK06", "Serial Number: 731",
            "Issue Time: 2026 Dec 24 2046 UTC", "ALERT: Geomagnetic K-index of 6 ",
            "Threshold Reached: 2026 Dec 24 2040 UTC", "Synoptic Period: 1800-2100",
            "Active Warning: YES", "Noaa Scale: G2 - Moderate")},
        {"product_id": "K06W", "issue_datetime": "2026-12-24 17:47:41.247", "message": _msg(
            "Space Weather Message Code: WARK06", "WARNING: Geomagnetic K-index of 6 expected ",
            "Valid From: 2026 Dec 24 1746 UTC", "Valid To: 2026 Dec 24 2359 UTC",
            "Noaa Scale: G2 - Moderate")},
        {"product_id": "A20F", "issue_datetime": "2026-12-24 17:35:16.893", "message": _msg(
            "Space Weather Message Code: WATA20",
            "WATCH: Geomagnetic Storm Category G1 Predicted ",
            "Highest Storm Level Predicted by Day:", "Dec 25:  G1 (Minor)   Dec 26:  None (Below G1)",
            "Noaa Scale: G1 - Minor")},
        {"product_id": "EF3A", "issue_datetime": "2026-12-24 18:36:52.813", "message": _msg(
            "Space Weather Message Code: ALTEF3",
            "ALERT: Electron 2MeV Integral Flux exceeded 1,000pfu ",
            "Threshold Reached: 2026 Dec 24 1830 UTC", "Station: GOES-19")},
        {"product_id": "PCA1", "issue_datetime": "2026-12-24 15:00:00.000", "message": _msg(
            "ALERT: Polar Cap Absorption in progress ", "Noaa Scale: S1 - Minor")},
        {"product_id": "K05A", "issue_datetime": "2026-12-24 10:00:00.000", "message": _msg(
            "ALERT: Geomagnetic K-index of 5 ", "Noaa Scale: G1 - Minor")},
        {"product_id": "K05A", "issue_datetime": "2026-12-24 09:00:00.000", "message": _msg(
            "CANCEL WARNING: Geomagnetic K-index of 5 expected ")},
        {"product_id": "K05A", "issue_datetime": "2026-12-10 09:00:00.000", "message": _msg(
            "ALERT: Geomagnetic K-index of 5 ", "Noaa Scale: G1 - Minor")},  # 超过 days=7 被过滤
    ]
    items = adv.parse_swpc_alerts(raw, NOW, days=7)
    by_id = {it["id"]: it for it in items}
    assert len(items) == 7  # 8 条中过滤掉 12-10 的旧条目
    k06a = next(it for it in items if it["id"].startswith("swpc:K06A:"))
    assert k06a["category"] == "geomagnetic" and k06a["noaa_scale"] == "G2"
    assert k06a["severity"] == "warning" and k06a["action_label"] == "警报" and k06a["is_active"] is True
    assert "阈值" not in k06a["summary"] and "Threshold Reached" in k06a["summary"]
    k06w = next(it for it in items if it["id"].startswith("swpc:K06W:"))
    assert k06w["valid_to_utc"].isoformat().startswith("2026-12-24T23:59")
    assert k06w["is_active"] is True  # valid_to 23:59 >= 21:00
    a20f = next(it for it in items if it["id"].startswith("swpc:A20F:"))
    assert a20f["action_label"] == "关注" and a20f["severity"] == "watch" and a20f["noaa_scale"] == "G1"
    ef3a = next(it for it in items if it["id"].startswith("swpc:EF3A:"))
    assert ef3a["category"] == "radiation_belt" and ef3a["severity"] == "watch"
    pca = next(it for it in items if it["id"].startswith("swpc:PCA1:"))
    assert pca["category"] == "polar" and "极区" in pca["orbit_impact"]
    k05a = [it for it in items if it["id"].startswith("swpc:K05A:") and "Cancel" not in it["title"]]
    assert any(it["severity"] == "watch" for it in k05a)
    cancel = next(it for it in items if it["action_label"] == "取消预警")
    assert cancel["severity"] == "info" and cancel["is_active"] is False
    # 最近条目在前
    assert items[0]["issued_at_utc"] >= items[-1]["issued_at_utc"]
    assert all("orbit_impact" in it and it["category_label"] for it in items)
    assert by_id  # 非空


def test_swpc_scales_kp_and_forecast_text():
    raw = {
        "-1": {"DateStamp": "2026-12-24", "TimeStamp": "00:57:00",
               "R": {"Scale": "0", "Text": "none"}, "S": {"Scale": "0", "Text": "none"},
               "G": {"Scale": "2", "Text": "moderate"}},
        "0": {"DateStamp": "2026-12-25", "TimeStamp": "00:57:00",
              "R": {"Scale": "0", "Text": "none"}, "S": {"Scale": "0", "Text": "none"},
              "G": {"Scale": "0", "Text": "none"}},
        "1": {"DateStamp": "2026-12-25", "TimeStamp": "00:57:00",
              "R": {"Scale": None, "Text": None, "MinorProb": "5", "MajorProb": "1"},
              "S": {"Scale": None, "Text": None, "Prob": "1"}, "G": {"Scale": "1", "Text": "minor"}},
    }
    scales = adv.parse_swpc_scales(raw, NOW)
    assert [s["kind"] for s in scales] == ["observed", "current", "forecast"]
    obs, cur, fc = scales
    assert obs["g_scale"] == 2 and obs["g_severity"] == "warning"
    assert cur["day_utc"].isoformat().startswith("2026-12-25T00:00")
    assert fc["g_scale"] == 1 and fc["g_severity"] == "watch" and fc["g_text"] == "minor"
    assert fc["r_minor_prob_pct"] == 5 and fc["r_major_prob_pct"] == 1 and fc["s_prob_pct"] == 1
    assert fc["r_scale"] is None and fc["r_severity"] == "info"

    kp = adv.parse_swpc_kp_forecast([
        {"time_tag": "2026-12-24T03:00:00", "kp": 4.67, "observed": "observed"},
        {"time_tag": "2026-12-25T00:00:00", "kp": 2.33, "observed": "predicted"},
        {"time_tag": "bad", "kp": 1.0, "observed": "predicted"},
    ])
    assert len(kp) == 2 and kp[0]["status"] == "observed" and kp[1]["status"] == "predicted"

    issued, body = adv.parse_forecast_text(
        ":Product: 3-Day Forecast\n:Issued: 2026 Dec 25 0035 UTC\n\nA. NOAA Geomagnetic Activity")
    assert issued == datetime(2026, 12, 25, 0, 35, tzinfo=timezone.utc)
    assert "3-Day Forecast" in body


def test_parse_drap_and_ovation_polar():
    drap_text = "\n".join([
        "# DRAP Tabular Values",
        "# Product Valid At : 2026-12-25 00:58 UTC",
        "# Estimated Recovery Time : No Estimate",
        "#  X-RAY Message : Normal X-ray Background",
        "#  Proton Message : Normal Proton Background",
        " 89 |  0.0  0.0",
        " 65 |  1.5  2.5",
        " -65 |  0.5  3.5",
        " -89 |  0.1  0.1",
    ])
    p = adv.parse_drap(drap_text)
    assert p["drap_valid_at_utc"] == datetime(2026, 12, 25, 0, 58, tzinfo=timezone.utc)
    assert p["drap_xray_message"] == "Normal X-ray Background"
    assert p["drap_proton_message"] == "Normal Proton Background"
    assert p["drap_recovery_time"] == "No Estimate"
    assert p["drap_max_haf_mhz"] == 3.5
    assert p["drap_north_polar_max_haf_mhz"] == 2.5
    assert p["drap_south_polar_max_haf_mhz"] == 3.5

    ov = adv.parse_ovation({
        "Observation Time": "2026-12-25T00:53:00Z", "Forecast Time": "2026-12-25T01:34:00Z",
        "coordinates": [[0, 70, 20], [10, 65, 5], [0, 55, 12], [0, -70, 30], [0, -60, 40], [0, -50, 2], [0, 0, 1]],
    })
    assert ov["aurora_observed_at_utc"] == datetime(2026, 12, 25, 0, 53, tzinfo=timezone.utc)
    assert ov["aurora_forecast_at_utc"] == datetime(2026, 12, 25, 1, 34, tzinfo=timezone.utc)
    assert ov["north_max_prob_pct"] == 20 and ov["south_max_prob_pct"] == 40
    assert ov["north_equatorward_lat_deg"] == 55.0 and ov["south_equatorward_lat_deg"] == -60.0
    assert ov["polar_ge10_cell_pct"] == 75.0  # 4 个 |lat|>=60 格点中 3 个 >=10%

    polar = {**ov, **p}
    for key in ("aurora_observed_at_utc", "north_max_prob_pct", "drap_valid_at_utc", "drap_max_haf_mhz"):
        assert key in polar


def test_donki_kind_parsing():
    flr = adv.parse_donki_kind("FLR", [{
        "flrID": "2026-12-20T01:02:00-FLR-001", "beginTime": "2026-12-20T01:00Z",
        "peakTime": "2026-12-20T01:05Z", "classType": "M2.1", "sourceLocation": "N10E20",
        "activeRegionNum": 14584, "instruments": [{"displayName": "GOES-P: EXIS 1.0-8.0"}],
        "link": "https://ccmc.gsfc.nasa.gov/DONKI/view/FLR/1/-1",
    }])
    assert len(flr) == 1 and flr[0]["category"] == "solar_flare" and flr[0]["severity"] == "warning"
    assert "M2.1" in flr[0]["title"] and flr[0]["issued_at_utc"] == datetime(2026, 12, 20, 1, 5, tzinfo=timezone.utc)
    assert flr[0]["source_url"].startswith("https://ccmc.gsfc.nasa.gov/")

    gst = adv.parse_donki_kind("GST", [{
        "gstID": "2026-12-24T03:00:00-GST-001", "startTime": "2026-12-24T03:00Z",
        "allKpIndex": [{"kpIndex": 5.67, "observedTime": "2026-12-24T06:00Z"},
                       {"kpIndex": 6.33, "observedTime": "2026-12-24T09:00Z"}],
        "link": "https://ccmc.gsfc.nasa.gov/DONKI/view/GST/1/-1",
    }])
    assert gst[0]["category"] == "geomagnetic" and gst[0]["severity"] == "warning"
    assert gst[0]["noaa_scale"] == "G2" and "6.33" in gst[0]["title"]
    assert "地磁" in gst[0]["orbit_impact"]

    cme = adv.parse_donki_kind("CME", [{
        "activityID": "2026-12-24T19:24:00-CME-001", "startTime": "2026-12-24T19:24Z",
        "sourceLocation": "N20W10",
        "cmeAnalyses": [{"isMostAccurate": True, "speed": 1600.0, "halfAngle": 40.0, "type": "C"}],
        "link": "https://ccmc.gsfc.nasa.gov/DONKI/view/CME/1/-1",
    }])
    assert cme[0]["category"] == "cme" and cme[0]["severity"] == "warning"
    assert "1600 km/s" in cme[0]["title"]

    hss = adv.parse_donki_kind("HSS", [{"hssID": "H1", "eventTime": "2026-12-20T00:00Z",
                                       "instruments": [{"displayName": "ACE: SWEPAM"}]}])
    rbe = adv.parse_donki_kind("RBE", [{"rbeID": "R1", "eventTime": "2026-12-21T00:00Z"}])
    assert hss[0]["category"] == "high_speed_stream" and rbe[0]["category"] == "radiation_belt"


def test_cached_uses_fresh_then_falls_back_to_stale(tmp_path):
    calls = {"n": 0}

    def good():
        calls["n"] += 1
        return {"v": 1}

    data, status, fetched = adv._cached(tmp_path, "demo", 60, good)
    assert data == {"v": 1} and status == "ok" and fetched
    data2, status2, _ = adv._cached(tmp_path, "demo", 60, good)
    assert data2 == {"v": 1} and status2 == "cache" and calls["n"] == 1

    # 让缓存过期并模拟上游失败 → 回退旧缓存
    path = tmp_path / "advisories" / "demo.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["fetched_at"] = 1.0
    path.write_text(json.dumps(payload), encoding="utf-8")

    def boom():
        raise RuntimeError("network down")

    data3, status3, _ = adv._cached(tmp_path, "demo", 60, boom)
    assert data3 == {"v": 1} and status3 == "stale_cache"

    with pytest.raises(adv.UpstreamError):
        adv._cached(tmp_path, "missing", 60, boom)


def test_priority_orders_active_high_impact_first():
    base = NOW
    items = [
        {"id": "old-warning", "is_active": False, "severity": "warning", "category": "geomagnetic",
         "action_label": "警报", "noaa_scale": "G2", "issued_at_utc": base - timedelta(hours=2)},
        {"id": "info-active", "is_active": True, "severity": "info", "category": "geomagnetic",
         "action_label": "延长预警", "noaa_scale": None, "issued_at_utc": base},
        {"id": "watch-g1", "is_active": True, "severity": "watch", "category": "geomagnetic",
         "action_label": "警报", "noaa_scale": "G1", "issued_at_utc": base - timedelta(hours=1)},
        {"id": "watch-electron", "is_active": True, "severity": "watch", "category": "radiation_belt",
         "action_label": "警报", "noaa_scale": None, "issued_at_utc": base - timedelta(minutes=30)},
        {"id": "warning-g2", "is_active": True, "severity": "warning", "category": "geomagnetic",
         "action_label": "警报", "noaa_scale": "G2", "issued_at_utc": base - timedelta(hours=2)},
        {"id": "critical-g4", "is_active": True, "severity": "critical", "category": "geomagnetic",
         "action_label": "警报", "noaa_scale": "G4", "issued_at_utc": base - timedelta(hours=3)},
    ]
    out = adv.prioritize_items(items)
    assert [it["id"] for it in out] == [
        "critical-g4", "warning-g2", "watch-g1", "watch-electron", "info-active", "old-warning",
    ]
    labels = {it["id"]: it["priority_label"] for it in out}
    assert labels["critical-g4"] == "最高优先" and labels["warning-g2"] == "重点"
    assert labels["watch-g1"] == "关注" and labels["info-active"] == "提示"
    assert labels["old-warning"] == "历史"
    assert all(isinstance(it["priority_score"], float) for it in out)
    assert out[0]["priority_score"] > out[1]["priority_score"] > out[2]["priority_score"]

    # 生效中同源/类别/尺度/标题重复通报只保留最新一条；历史保留
    dup = [
        {"id": "k5-old", "source_key": "noaa_swpc", "is_active": True, "severity": "watch",
         "category": "geomagnetic", "action_label": "警报", "noaa_scale": "G1", "title": "Geomagnetic K-index of 5",
         "issued_at_utc": base - timedelta(hours=2)},
        {"id": "k5-new", "source_key": "noaa_swpc", "is_active": True, "severity": "watch",
         "category": "geomagnetic", "action_label": "警报", "noaa_scale": "G1", "title": "Geomagnetic K-index of 5",
         "issued_at_utc": base - timedelta(minutes=10)},
        {"id": "hist-old", "source_key": "noaa_swpc", "is_active": False, "severity": "warning",
         "category": "geomagnetic", "action_label": "警报", "noaa_scale": "G2", "title": "Geomagnetic K-index of 6",
         "issued_at_utc": base - timedelta(hours=5)},
        {"id": "hist-old2", "source_key": "noaa_swpc", "is_active": False, "severity": "warning",
         "category": "geomagnetic", "action_label": "警报", "noaa_scale": "G2", "title": "Geomagnetic K-index of 6",
         "issued_at_utc": base - timedelta(hours=6)},
    ]
    kept = adv.prioritize_items(dup)
    assert [it["id"] for it in kept] == ["k5-new", "hist-old", "hist-old2"]
