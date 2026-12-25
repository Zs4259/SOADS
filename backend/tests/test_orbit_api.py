"""orbit 接口测试：演示模式 200/400/404、摘要与告警、真实模式 502/504、契约校验。"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.core import timeutil
from app.core.config import PlatformConfig
from app.core.module import PlatformContext, build_context
from app.main import create_app
from app.modules.orbit import service as orbit_service
from app.modules.orbit.cw.util import UpstreamError, UpstreamTimeout
from test_module_conventions import assert_json_contract

DEMO_AS_OF = "2026-12-21T01:00:00Z"


def make_orbit_client(tmp_path, *, demo: bool = True, as_of: str | None = DEMO_AS_OF):
    cfg = PlatformConfig(
        name="SOADS 运控辅助决策工作台",
        version="0.1.0",
        snapshot_ttl_s=30,
        refresh_seconds=30,
        default_module="weather",
        demo_mode=demo,
        demo_as_of_utc=as_of if demo else None,
        modules_enabled=["weather", "orbit"],
        features={"assistant": True},
        data_dir=tmp_path / "var",
    )
    timeutil.set_demo_clock(cfg.demo_as_of_utc if demo else None)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    return TestClient(app)


def test_overview_demo_contract_and_windows(tmp_path):
    client = make_orbit_client(tmp_path)
    r = client.get("/api/v1/orbit/overview")
    assert r.status_code == 200, r.text
    data = r.json()
    assert_json_contract(data, "/orbit/overview")
    assert data["demo_mode"] is True
    assert data["window"]["start_utc"] == DEMO_AS_OF
    assert data["window"]["end_utc"] == "2026-12-28T01:00:00Z"
    assert data["horizon_days"] == 7
    assert len(data["kpis"]) <= 6
    assert data["selected_satellite_id"] == "59705"
    assert data["alert_event_count"] == 0
    assert data["monitor_event_count"] == 10
    assert abs(data["min_miss_distance_km"] - 7.6339) < 1e-3
    assert data["space_weather"]["demo_mode"] is True
    assert len(data["space_weather"]["indices"]) >= 4
    assert [s["satellite_id"] for s in data["satellites"]][:2] == ["59705", "59706"]
    chart = data["decay_chart"]
    assert chart["y_axis"]["unit"] == "km"
    # 历史实测 + 未来 SGP4 外推两条系列
    assert [s["id"] for s in chart["series"]] == ["history_altitude_km", "forecast_altitude_km"]
    for ser in chart["series"]:
        times = [p["time_utc"] for p in ser["points"]]
        assert len(times) > 1 and times == sorted(times) and len(set(times)) == len(times)
    assert len(chart["series"][1]["points"]) == 7 * 24 + 1  # 1 小时步长
    assert len(chart["annotations"]) >= 1
    assert [k["key"] for k in data["kpis"]] == [
        "alert_events", "monitor_events", "min_miss_distance", "space_weather_alerts", "shell_kept", "primary_epoch_age"
    ]
    sw_kpi = next(k for k in data["kpis"] if k["key"] == "space_weather_alerts")
    assert sw_kpi["value"] == 0  # 演示模式不加载在线官方预警
    assert data["screening_stats"]["shell_kept"] >= 0

    r3 = client.get("/api/v1/orbit/overview?window_days=3")
    r5 = client.get("/api/v1/orbit/overview?window_days=5")
    assert r3.status_code == 200 and r5.status_code == 200
    assert r3.json()["monitor_event_count"] == 2
    assert r5.json()["monitor_event_count"] == 6
    assert r3.json()["window"]["end_utc"] == "2026-12-24T01:00:00Z"
    # 不再局限 3/5/7：1–14 天均可用
    for days in (1, 10, 14):
        rr = client.get(f"/api/v1/orbit/overview?window_days={days}")
        assert rr.status_code == 200 and rr.json()["horizon_days"] == days

    # 切换选中卫星（写回 satellite_id）
    rs = client.get("/api/v1/orbit/overview?satellite_id=25544")
    assert rs.status_code == 200
    assert rs.json()["selected_satellite_id"] == "25544"
    assert "ISS" in rs.json()["decay_chart"]["title"]


def test_overview_and_decay_errors(tmp_path):
    client = make_orbit_client(tmp_path)
    bad = client.get("/api/v1/orbit/overview?window_days=15")
    assert bad.status_code == 400
    assert client.get("/api/v1/orbit/overview?window_days=0").status_code == 400
    body = bad.json()
    assert body["code"] == "BAD_REQUEST" and body["trace_id"]
    assert set(body) >= {"code", "title", "status", "detail", "trace_id", "retryable", "field_errors"}

    nf = client.get("/api/v1/orbit/overview?satellite_id=99999")
    assert nf.status_code == 404 and nf.json()["code"] == "NOT_FOUND"

    nf2 = client.get("/api/v1/orbit/decay?satellite_id=99999")
    assert nf2.status_code == 404

    decay = client.get("/api/v1/orbit/decay?satellite_id=59705")
    assert decay.status_code == 200
    spec = decay.json()
    assert_json_contract(spec, "/orbit/decay")
    assert spec["chart_id"] == "orbit.decay.59705"
    assert spec["y_axis"]["unit"] == "km"

    nf3 = client.get("/api/v1/orbit/decay?satellite_id=123")
    assert nf3.status_code == 404


def test_conjunctions_list_filter_and_detail(tmp_path):
    client = make_orbit_client(tmp_path)
    r = client.get("/api/v1/orbit/conjunctions?window_days=7")
    assert r.status_code == 200
    data = r.json()
    assert_json_contract(data, "/orbit/conjunctions")
    for key in ("items", "total", "generated_at_utc", "as_of_utc", "window", "demo_mode", "threshold_km"):
        assert key in data
    assert data["total"] == len(data["items"]) == 10
    item = data["items"][0]
    assert item["satellite_id"] == "59705"
    assert item["primary"]["role"] == "primary" and item["secondary"]["role"] == "secondary"
    assert item["severity"] == "info" and item["level"] == "blue"
    assert "relative_speed_km_s" in item and "relative_speed_kms" not in item
    assert item["data_source"] == "示例数据"
    assert item["tca_utc"].endswith("Z")

    # 3 天窗口与按主星过滤
    r3 = client.get("/api/v1/orbit/conjunctions?window_days=3")
    assert r3.status_code == 200 and r3.json()["total"] == 2
    r06 = client.get("/api/v1/orbit/conjunctions?window_days=7&satellite_id=59706")
    assert r06.status_code == 200 and r06.json()["total"] == 0
    r05 = client.get("/api/v1/orbit/conjunctions?window_days=7&satellite_id=59705")
    assert r05.json()["total"] == 10
    # 过滤未知卫星 / 非法窗口
    assert client.get("/api/v1/orbit/conjunctions?satellite_id=99999").status_code == 404
    assert client.get("/api/v1/orbit/conjunctions?window_days=15").status_code == 400
    r10 = client.get("/api/v1/orbit/conjunctions?window_days=10")
    assert r10.status_code == 200 and r10.json()["total"] == 10
    assert r10.json()["stats"]["events_total"] == 10

    # 事件详情（抽屉）
    event_id = item["event_id"]
    rd = client.get(f"/api/v1/orbit/conjunctions/{event_id}")
    assert rd.status_code == 200
    detail = rd.json()
    assert_json_contract(detail, "/orbit/conjunctions/{event_id}")
    assert detail["event_id"] == event_id
    for key in ("tca_utc", "primary", "secondary", "miss_distance_km", "relative_speed_km_s",
                "filter_stage", "data_source", "data_as_of_utc", "pc_disclaimer", "briefing_markdown"):
        assert detail[key] is not None, key
    assert "示例数据" in detail["briefing_markdown"]
    assert "NASA CARA" in detail["pc_disclaimer"]

    nf = client.get("/api/v1/orbit/conjunctions/NOPE-000")
    assert nf.status_code == 404 and nf.json()["code"] == "NOT_FOUND"
    assert_json_contract(nf.json(), "/orbit/conjunctions/NOPE")


def test_summary_and_alerts_consistent_with_page(tmp_path):
    client = make_orbit_client(tmp_path)
    overview = client.get("/api/v1/platform/overview")
    assert overview.status_code == 200
    ov = overview.json()
    assert_json_contract(ov, "/platform/overview")
    mod = next(m for m in ov["modules"] if m["module_id"] == "orbit")
    summary = mod["summary"]
    assert mod["status"] == "ok" and summary["status"] == "ok"
    assert "示例数据" in summary["headline"] and len(summary["headline"]) <= 80
    assert summary["window"]["start_utc"] == DEMO_AS_OF
    assert len(summary["kpis"]) <= 6 and len(summary["findings"]) <= 5
    assert summary["sources"][0]["name"] == "示例数据"

    page = client.get("/api/v1/orbit/overview").json()
    sk = {k["key"]: k for k in summary["kpis"]}
    pk = {k["key"]: k for k in page["kpis"]}
    assert sk["alert_events"]["value"] == page["alert_event_count"] == pk["alert_events"]["value"]
    assert sk["monitor_events"]["value"] == page["monitor_event_count"] == 10
    assert sk["min_miss_distance"]["value"] == pk["min_miss_distance"]["value"]
    assert set(sk) == set(pk)

    alerts_resp = client.get("/api/v1/platform/alerts?module_id=orbit")
    assert alerts_resp.status_code == 200
    a = alerts_resp.json()
    assert_json_contract(a, "/platform/alerts?module_id=orbit")
    # 10 起监测级（蓝）事件按主星汇总为 1 条 info 提示，避免告警中心刷屏
    assert a["total"] == 1
    alert = a["items"][0]
    assert alert["module_id"] == "orbit"
    assert alert["id"] == "orbit:monitoring:59705"
    assert alert["severity"] == "info"
    assert alert["deep_link"].startswith("/m/orbit/conjunctions?")
    assert "satellite_id=59705" in alert["deep_link"]
    assert alert["valid_to_utc"] > alert["valid_from_utc"]
    assert alert["sources"][0]["name"] == "示例数据"
    assert all(isinstance(v, (int, float)) for v in alert["metrics"].values())
    assert alert["metrics"]["events"] == 10


def test_real_mode_without_cache_is_unavailable_and_fast(tmp_path):
    client = make_orbit_client(tmp_path, demo=False, as_of=None)
    ov = client.get("/api/v1/platform/overview").json()
    mod = next(m for m in ov["modules"] if m["module_id"] == "orbit")
    assert mod["summary"]["status"] == "unavailable"
    assert [a for a in ov["alerts"] if a["module_id"] == "orbit"] == []
    assert client.get("/api/v1/platform/alerts?module_id=orbit").json()["total"] == 0


def test_real_mode_upstream_errors_map_to_problem_details(tmp_path, monkeypatch):
    client = make_orbit_client(tmp_path, demo=False, as_of=None)
    orbit_service.reset_snapshot_cache()

    def _timeout(ctx):
        raise UpstreamTimeout("timeout")

    monkeypatch.setattr(orbit_service, "compute_real_snapshot", _timeout)
    r = client.get("/api/v1/orbit/overview")
    assert r.status_code == 504
    body = r.json()
    assert body["code"] == "UPSTREAM_TIMEOUT" and body["retryable"] is True and body["trace_id"]
    assert_json_contract(body, "/orbit/overview 504")

    def _bad(ctx):
        raise UpstreamError("bad upstream")

    monkeypatch.setattr(orbit_service, "compute_real_snapshot", _bad)
    r = client.get("/api/v1/orbit/overview")
    assert r.status_code == 502
    assert r.json()["code"] == "UPSTREAM_ERROR"

    def _boom(ctx):
        raise RuntimeError("unexpected failure with secret-url http://internal")

    monkeypatch.setattr(orbit_service, "compute_real_snapshot", _boom)
    r = client.get("/api/v1/orbit/conjunctions")
    assert r.status_code == 502
    assert "internal" not in r.text
    # summary/alerts 仍只读缓存：无缓存时 unavailable/空
    ov = client.get("/api/v1/platform/overview").json()
    assert next(m for m in ov["modules"] if m["module_id"] == "orbit")["summary"]["status"] == "unavailable"


def test_prediction_chart_for_primary_without_decay_series(tmp_path):
    client = make_orbit_client(tmp_path, demo=False, as_of=None)
    orbit_cfg = orbit_service.load_orbit_config()
    ctx = build_context(client.app.state.config)
    sat = next(s for s in orbit_service._satellites(orbit_cfg) if s["satellite_id"] == "59705")
    snapshot = {"demo_mode": False, "decay": {"series": []}, "space_weather": {"events": {}}}

    chart = orbit_service._decay_chart(orbit_cfg, snapshot, sat, ctx, days=7)
    assert "SGP4" in chart.title and "7" in chart.title
    assert chart.y_axis.unit == "km"
    pts = chart.series[0].points
    assert len(pts) == 7 * 24 + 1  # 0..168h，每 1h 一点（FR-C4 默认 1 小时）
    assert all(p.time_utc == ctx.now_utc + timedelta(hours=i) for i, p in enumerate(pts))
    vals = [p.value for p in pts if p.value is not None]
    # 密切半长轴高度（a−RE），比地心距高度稳定
    assert len(vals) >= 160 and all(19900 < v < 20400 for v in vals)

    # 切换卫星：01B 也能出外推曲线；3d 窗口点数为 73
    sat_b = next(s for s in orbit_service._satellites(orbit_cfg) if s["satellite_id"] == "59706")
    chart_b = orbit_service._decay_chart(orbit_cfg, snapshot, sat_b, ctx, days=3)
    assert "01B" in chart_b.title and len(chart_b.series[0].points) == 3 * 24 + 1
    assert chart_b.series[0].points[0].value is not None


def test_stale_snapshot_returns_fast_and_refreshes_in_background(tmp_path, monkeypatch):
    client = make_orbit_client(tmp_path, demo=False, as_of=None)
    orbit_service.reset_snapshot_cache()
    var_dir = tmp_path / "var" / "orbit"
    var_dir.mkdir(parents=True, exist_ok=True)
    demo_ctx = PlatformContext(
        now_utc=datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc),
        demo_mode=True,
        config=client.app.state.config,
    )
    stale_snap = json.loads(
        json.dumps(orbit_service.build_demo_snapshot(demo_ctx), ensure_ascii=False, default=str)
    )
    stale_snap["demo_mode"] = False
    stale_snap["generated_at_utc"] = "2026-12-21T01:00:00Z"
    stale_snap["as_of_utc"] = "2026-12-21T01:00:00Z"
    (var_dir / "last_snapshot.json").write_text(json.dumps(stale_snap, ensure_ascii=False), encoding="utf-8")

    calls: list[int] = []
    done = threading.Event()

    def fake_compute(ctx):
        calls.append(1)
        done.set()
        return stale_snap

    monkeypatch.setattr(orbit_service, "compute_real_snapshot", fake_compute)
    t0 = time.monotonic()
    r = client.get("/api/v1/orbit/overview")
    elapsed = time.monotonic() - t0
    assert r.status_code == 200, r.text
    assert elapsed < 2.0  # 过期快照立即返回，不等待全量计算
    assert done.wait(3.0) and calls == [1]  # 后台触发了单飞刷新
    deadline = time.time() + 2
    while "orbit" in orbit_service._recomputing and time.time() < deadline:
        time.sleep(0.02)
    # 后台刷新完成后再次请求仍正常
    r2 = client.get("/api/v1/orbit/overview")
    assert r2.status_code == 200
    orbit_service.reset_snapshot_cache()


def test_decay_analysis_and_globe_demo_contract(tmp_path):
    client = make_orbit_client(tmp_path)
    ra = client.get("/api/v1/orbit/decay/analysis")
    assert ra.status_code == 200, ra.text
    data = ra.json()
    assert_json_contract(data, "/orbit/decay/analysis")
    assert data["demo_mode"] is True
    assert data["available"] is False  # 演示 fixture 无逐日 gp_history 分析
    assert len(data["interval_targets"]) >= 4
    assert len(data["interval_storm_cases"]) >= 1
    assert any(c["scale"] == "G5" for c in data["interval_storm_cases"])
    assert data["method"] and data["caveats"]
    assert data["sources"][0]["name"] == "示例数据"

    rg = client.get("/api/v1/orbit/globe?window_days=7")
    assert rg.status_code == 200, rg.text
    g = rg.json()
    assert_json_contract(g, "/orbit/globe")
    assert g["demo_mode"] is True and g["earth_radius_km"] == 6378.137
    assert g["primary"]["role"] == "primary" and g["primary"]["norad_id"] == 59705
    assert g["frame"] == "TEME" and 0.0 <= g["earth_gmst_rad"] <= 6.2832
    assert len(g["primary"]["track_teme"]) >= 60
    assert len(g["secondaries"]) == len(g["events"]) == 10
    sec = g["secondaries"][0]
    assert sec["role"] == "secondary" and sec["event_id"] and len(sec["track_teme"]) >= 30
    ev = g["events"][0]
    assert ev["secondary_target_id"] == sec["id"]
    assert ev["tca_utc"].endswith("Z")
    assert -90 <= sec["lat_deg"] <= 90 and -180 <= sec["lon_deg"] <= 180
    # 非法参数
    assert client.get("/api/v1/orbit/globe?window_days=15").status_code == 400
    assert client.get("/api/v1/orbit/globe?satellite_id=99999").status_code == 404
    # 任意窗口天数（不局限 3/5/7）
    assert client.get("/api/v1/orbit/globe?window_days=10").status_code == 200
    assert client.get("/api/v1/orbit/decay/analysis?window_days=2").status_code in (200, 422)


def test_orbit_artifacts_are_compact_and_rich(tmp_path):
    client = make_orbit_client(tmp_path)
    ov = client.get("/api/v1/platform/overview")
    assert ov.status_code == 200
    names = ["orbit_snapshot", "orbit_conjunctions", "orbit_decay_analysis"]
    for name in names:
        r = client.get(f"/api/v1/platform/artifacts/orbit/{name}")
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        assert len(blob) <= 2048, (name, len(blob))
    snap = client.get("/api/v1/platform/artifacts/orbit/orbit_snapshot").json()["data"]
    assert snap["events"]["total"] == 10 and snap["events"]["monitor"] == 10
    assert snap["events"]["alert_threshold_km"] == 5.0
    assert len(snap["primaries"]) == 2 and "space_weather" in snap
    conj = client.get("/api/v1/platform/artifacts/orbit/orbit_conjunctions").json()["data"]
    assert len(conj["events"]) == 10
    assert all("miss_km" in e and e["object_type"] for e in conj["events"])
    dec = client.get("/api/v1/platform/artifacts/orbit/orbit_decay_analysis").json()["data"]
    assert dec["available"] is False  # 演示 fixture 无逐日 gp_history


def test_advisories_demo_contract(tmp_path):
    client = make_orbit_client(tmp_path)
    r = client.get("/api/v1/orbit/advisories")
    assert r.status_code == 200, r.text
    data = r.json()
    assert_json_contract(data, "/orbit/advisories")
    assert data["demo_mode"] is True
    assert data["sources"][0]["name"] == "示例数据"
    assert len(data["items"]) >= 1
    assert all(it["category_label"] and it["orbit_impact"] for it in data["items"])
    assert data["notes"] and "示例数据" in data["notes"]


def test_advisories_real_mapping_and_error(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    client = make_orbit_client(tmp_path, demo=False, as_of=None)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def fake_run(cfg, cache_dir, run_now, donki_api_key=None, force=False):
        return {
            "scales": [{
                "day_utc": run_now.replace(hour=0, minute=0, second=0), "kind": "current",
                "r_scale": 0, "r_text": "none", "r_severity": "info",
                "s_scale": 0, "s_text": "none", "s_severity": "info",
                "g_scale": 2, "g_text": "moderate", "g_severity": "warning",
                "r_minor_prob_pct": 5, "r_major_prob_pct": 1, "s_prob_pct": 1,
            }],
            "items": [{
                "id": "swpc:K06A:x", "source_key": "noaa_swpc", "source_name": "NOAA SWPC",
                "category": "geomagnetic", "category_label": "地磁暴（G 级）", "action_label": "警报",
                "title": "Geomagnetic K-index of 6", "summary": "Noaa Scale: G2",
                "severity": "warning", "issued_at_utc": run_now, "valid_to_utc": run_now,
                "noaa_scale": "G2", "orbit_impact": "地磁扰动加热热层", "source_url": "https://www.swpc.noaa.gov/",
                "is_active": True,
            }],
            "polar": {"aurora_observed_at_utc": run_now, "north_max_prob_pct": 25,
                      "drap_valid_at_utc": run_now, "drap_max_haf_mhz": 0.1},
            "kp_forecast": [
                {"time_utc": run_now - timedelta(hours=3), "kp": 4.0, "status": "observed"},
                {"time_utc": run_now + timedelta(hours=3), "kp": 5.0, "status": "predicted"},
            ],
            "forecast_text": ":Product: 3-Day Forecast", "forecast_issued_at_utc": run_now,
            "source_statuses": [
                {"key": "swpc_alerts", "name": "NOAA SWPC 警报", "status": "ok", "fetched_at_utc": run_now, "note": None},
                {"key": "donki_cme", "name": "NASA DONKI CME", "status": "failed", "fetched_at_utc": None,
                 "note": "上游不可达且无旧缓存"},
            ],
        }

    monkeypatch.setattr(orbit_service.cw_advisories, "run", fake_run)
    r = client.get("/api/v1/orbit/advisories")
    assert r.status_code == 200, r.text
    data = r.json()
    assert_json_contract(data, "/orbit/advisories")
    assert data["demo_mode"] is False and data["degraded"] is True
    assert data["scales"][0]["g_scale"] == 2
    assert data["items"][0]["category"] == "geomagnetic"
    assert data["polar"]["north_max_prob_pct"] == 25 and data["polar"]["drap_max_haf_mhz"] == 0.1
    assert data["kp_forecast_chart"] is not None and len(data["kp_forecast_chart"]["series"][0]["points"]) == 2
    assert data["forecast_text"].startswith(":Product:")
    assert "NASA DONKI CME" in (data["notes"] or "")
    assert data["source_statuses"][1]["status"] == "failed"

    def _timeout(*a, **k):
        raise UpstreamTimeout("timeout")

    monkeypatch.setattr(orbit_service.cw_advisories, "run", _timeout)
    rt = client.get("/api/v1/orbit/advisories")
    assert rt.status_code == 504 and rt.json()["code"] == "UPSTREAM_TIMEOUT"

    def _bad(*a, **k):
        raise UpstreamError("down")

    monkeypatch.setattr(orbit_service.cw_advisories, "run", _bad)
    rb = client.get("/api/v1/orbit/advisories")
    assert rb.status_code == 502 and rb.json()["code"] == "UPSTREAM_ERROR"


def test_refresh_endpoints_demo_and_force(tmp_path, monkeypatch):
    # 演示模式：刷新端点仍返回合法资源
    client = make_orbit_client(tmp_path / "demo")
    r = client.post("/api/v1/orbit/refresh")
    assert r.status_code == 200, r.text
    assert_json_contract(r.json(), "/orbit/refresh")
    ra = client.post("/api/v1/orbit/advisories/refresh")
    assert ra.status_code == 200, ra.text
    assert ra.json()["demo_mode"] is True

    # 真实模式：/refresh 必须以 force=True 重算（跳过快照 TTL）并落盘，返回 overview
    client2 = make_orbit_client(tmp_path / "real", demo=False, as_of=None)
    orbit_service.reset_snapshot_cache()
    calls: list[bool] = []

    def fake_compute(ctx, force=False):
        calls.append(bool(force))
        demo_ctx = PlatformContext(now_utc=ctx.now_utc, demo_mode=True, config=ctx.config)
        snap = json.loads(json.dumps(orbit_service.build_demo_snapshot(demo_ctx), ensure_ascii=False, default=str))
        snap["demo_mode"] = False
        return snap

    monkeypatch.setattr(orbit_service, "compute_real_snapshot", fake_compute)
    rr = client2.post("/api/v1/orbit/refresh?window_days=3")
    assert rr.status_code == 200, rr.text
    assert calls == [True]
    body = rr.json()
    assert_json_contract(body, "/orbit/refresh")
    from datetime import datetime as _dt
    t0 = _dt.strptime(body["window"]["start_utc"], "%Y-%m-%dT%H:%M:%SZ")
    t1 = _dt.strptime(body["window"]["end_utc"], "%Y-%m-%dT%H:%M:%SZ")
    assert (t1 - t0).days == 3
    assert (tmp_path / "real" / "var" / "orbit" / "last_snapshot.json").exists()
    # 错误映射
    def _timeout(ctx, force=False):
        raise UpstreamTimeout("timeout")

    monkeypatch.setattr(orbit_service, "compute_real_snapshot", _timeout)
    rt = client2.post("/api/v1/orbit/refresh")
    assert rt.status_code == 504 and rt.json()["code"] == "UPSTREAM_TIMEOUT"
    orbit_service.reset_snapshot_cache()


def test_advisories_refresh_forces_upstream_refetch(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    client = make_orbit_client(tmp_path, demo=False, as_of=None)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    seen: list[bool] = []

    def fake_run(cfg, cache_dir, run_now, donki_api_key=None, force=False):
        seen.append(bool(force))
        return {
            "scales": [], "items": [],
            "polar": {"aurora_observed_at_utc": run_now, "north_max_prob_pct": 5,
                      "drap_valid_at_utc": run_now, "drap_max_haf_mhz": 0.1},
            "kp_forecast": [], "forecast_text": ":Product: 3-Day Forecast",
            "forecast_issued_at_utc": run_now,
            "source_statuses": [
                {"key": "swpc_alerts", "name": "NOAA SWPC 警报", "status": "ok",
                 "fetched_at_utc": run_now, "note": None},
            ],
        }

    monkeypatch.setattr(orbit_service.cw_advisories, "run", fake_run)
    r = client.post("/api/v1/orbit/advisories/refresh")
    assert r.status_code == 200, r.text
    assert seen == [True]


def test_space_weather_alerts_only_official_advisories(tmp_path, monkeypatch):
    """告警中心只收录官方 SWPC 通报，不得由 Dst/Kp/质子/X 射线观测值自行派生。"""
    from datetime import datetime, timezone

    client = make_orbit_client(tmp_path, demo=False, as_of=None)
    ctx = build_context(client.app.state.config)
    cfg = orbit_service.load_orbit_config()
    demo_ctx = PlatformContext(now_utc=ctx.now_utc, demo_mode=True, config=ctx.config)
    snap = json.loads(json.dumps(orbit_service.build_demo_snapshot(demo_ctx), ensure_ascii=False, default=str))
    snap["demo_mode"] = False
    snap["screening"]["events"] = []
    snap["screening"]["primary_prediction"] = {"satellites": [], "mutual_approaches": []}
    snap["space_weather"] = {"current": {"kp": 8.0, "dst_nt": -120.0, "proton_flux_gt10mev_pfu": 50.0,
                                          "xray_class": "X2.0", "xray_flux_wm2": 2e-4}}
    monkeypatch.setattr(orbit_service, "get_cached_snapshot", lambda _ctx: (snap, False))
    now = ctx.now_utc
    monkeypatch.setattr(orbit_service.cw_advisories, "load_cached", lambda *_a, **_k: {
        "items": [{
            "id": "swpc:K06A:2026-12-24T20:46:40Z", "source_key": "noaa_swpc", "source_name": "NOAA SWPC",
            "category": "geomagnetic", "category_label": "地磁暴（G 级）", "action_label": "警报",
            "title": "Geomagnetic K-index of 6", "summary": "Threshold Reached: 2026 Dec 24 2040 UTC",
            "severity": "warning", "issued_at_utc": now - timedelta(minutes=10), "valid_to_utc": None,
            "noaa_scale": "G2", "orbit_impact": "地磁扰动加热热层", "source_url": "https://www.swpc.noaa.gov/",
            "is_active": True,
        }],
    })
    alerts = orbit_service.build_alerts_for_ctx(ctx)
    assert [a.id for a in alerts] == ["orbit:advisory:swpc:K06A:2026-12-24T20:46:40Z"]
    assert len(orbit_service._official_swpc_alerts(ctx, cfg, False)) == 1
    kpi = orbit_service._space_weather_alert_kpi(cfg, snap, ctx)
    assert kpi.key == "space_weather_alerts" and kpi.value == 1 and kpi.severity == "warning"
    assert alerts[0].severity == "warning"
    assert "【系统整理的影响提示】" in alerts[0].description
    assert not any(a.id.startswith("orbit:space-weather:") for a in alerts)
    assert cfg["space_weather"]["thresholds"]  # 阈值配置仅用于面板展示


def test_space_weather_panel_extra_indices(tmp_path):
    client = make_orbit_client(tmp_path)
    cfg = orbit_service.load_orbit_config()
    ctx = build_context(client.app.state.config)
    snap = {
        "demo_mode": False, "as_of_utc": "2026-12-25T05:00:00Z",
        "space_weather": {"current": {
            "observed_at": "2026-12-25T05:00:00Z", "kp": 3.3, "dst_nt": -20.0,
            "proton_flux_gt10mev_pfu": 0.3, "proton_flux_gt100mev_pfu": 2.0,
            "electron_flux_gt2mev_pfu": 1500.0, "xray_class": "B2.6", "xray_flux_wm2": 3e-7,
            "solar_wind_speed_kms": 620.0, "solar_wind_density_pcm3": 7.4,
            "bz_nt": -12.0, "imf_bt_nt": 10.5,
        }},
    }
    panel = orbit_service._space_weather_panel(cfg, snap, ctx)
    ix = {i.key: i for i in panel.indices}
    assert {"proton_100", "electron", "solar_wind", "bz"} <= set(ix)
    assert ix["electron"].value == 1500.0 and ix["electron"].severity == "watch"
    assert ix["proton_100"].value == 2.0 and ix["proton_100"].severity == "watch"
    assert ix["bz"].value == -12.0 and ix["bz"].severity == "watch"
    assert "密度" in (ix["solar_wind"].hint or "") and "7.4" in (ix["solar_wind"].hint or "")
    assert "Bt" in (ix["bz"].hint or "") and "10.5" in (ix["bz"].hint or "")
