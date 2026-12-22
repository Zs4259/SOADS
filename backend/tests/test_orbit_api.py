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
    assert len(chart["series"]) == 1
    times = [p["time_utc"] for p in chart["series"][0]["points"]]
    assert times == sorted(times) and len(set(times)) == len(times)
    assert len(chart["annotations"]) >= 1

    r3 = client.get("/api/v1/orbit/overview?window_days=3")
    r5 = client.get("/api/v1/orbit/overview?window_days=5")
    assert r3.status_code == 200 and r5.status_code == 200
    assert r3.json()["monitor_event_count"] == 2
    assert r5.json()["monitor_event_count"] == 6
    assert r3.json()["window"]["end_utc"] == "2026-12-24T01:00:00Z"

    # 切换选中卫星（写回 satellite_id）
    rs = client.get("/api/v1/orbit/overview?satellite_id=25544")
    assert rs.status_code == 200
    assert rs.json()["selected_satellite_id"] == "25544"
    assert "ISS" in rs.json()["decay_chart"]["title"]


def test_overview_and_decay_errors(tmp_path):
    client = make_orbit_client(tmp_path)
    bad = client.get("/api/v1/orbit/overview?window_days=4")
    assert bad.status_code == 400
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
    assert client.get("/api/v1/orbit/conjunctions?window_days=10").status_code == 400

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

    alerts_resp = client.get("/api/v1/platform/alerts?module_id=orbit")
    assert alerts_resp.status_code == 200
    a = alerts_resp.json()
    assert_json_contract(a, "/platform/alerts?module_id=orbit")
    assert a["total"] == 10
    for alert in a["items"]:
        assert alert["module_id"] == "orbit"
        assert alert["id"].startswith("orbit:conjunction:")
        assert alert["severity"] == "info"
        assert alert["deep_link"].startswith("/m/orbit?")
        assert "satellite_id=59705" in alert["deep_link"] and "event_id=" in alert["deep_link"]
        assert alert["valid_to_utc"] > alert["valid_from_utc"]
        assert alert["sources"][0]["name"] == "示例数据"
        assert all(isinstance(v, (int, float)) for v in alert["metrics"].values())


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
    assert len(pts) == 29  # 0..168h，每 6h 一点
    assert all(p.time_utc == ctx.now_utc + timedelta(hours=6 * i) for i, p in enumerate(pts))
    vals = [p.value for p in pts if p.value is not None]
    assert len(vals) >= 24 and all(19900 < v < 20400 for v in vals)

    # 切换卫星：01B 也能出外推曲线；3d 窗口点数为 13
    sat_b = next(s for s in orbit_service._satellites(orbit_cfg) if s["satellite_id"] == "59706")
    chart_b = orbit_service._decay_chart(orbit_cfg, snapshot, sat_b, ctx, days=3)
    assert "01B" in chart_b.title and len(chart_b.series[0].points) == 13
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
