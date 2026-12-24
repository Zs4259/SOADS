from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.contracts.common import TimeWindow
from app.contracts.summary import SituationSummary
from app.core.artifacts import ArtifactStore
from app.core.catalog import load_catalog
from app.core.module import Module
from app.core.registry import ModuleRegistry
from app.main import create_app
from app.platform.service import PlatformService

from conftest import DEMO_AS_OF, make_config

ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
T0 = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)


def assert_problem(resp, status: int, code: str) -> dict:
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert set(body.keys()) == {
        "code",
        "title",
        "status",
        "detail",
        "trace_id",
        "retryable",
        "field_errors",
    }
    assert body["code"] == code
    assert body["status"] == status
    assert body["trace_id"] == resp.headers["x-request-id"]
    assert body["title"]
    return body


def test_config_endpoint_whitelist_and_no_secret(tmp_path):
    cfg = make_config(tmp_path, llm_api_key="sk-secret-xyz", llm_base_url="http://x", llm_model="m")
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)
    resp = client.get("/api/v1/platform/config")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {
        "app",
        "demo_mode",
        "demo_as_of_utc",
        "refresh_seconds",
        "default_module",
        "modules_enabled",
        "features",
    }
    assert body["app"] == {"name": "SOADS 运控辅助决策工作台", "version": "0.1.0"}
    assert body["demo_mode"] is True
    assert body["demo_as_of_utc"] == DEMO_AS_OF
    assert body["refresh_seconds"] == 30
    assert body["default_module"] == "weather"
    assert body["modules_enabled"] == ["weather"]
    assert body["features"] == {"assistant": True}
    assert "secret" not in resp.text.lower()
    assert "llm" not in resp.text.lower()
    assert resp.headers["x-request-id"]


def test_status_endpoint(client):
    resp = client.get("/api/v1/platform/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"] == "0.1.0"
    assert body["api_version"] == "v1"
    assert body["demo_mode"] is True
    assert body["generated_at_utc"] == DEMO_AS_OF
    assert body["failures"] == []
    assert len(body["modules"]) == 1
    mod = body["modules"][0]
    assert mod["module_id"] == "weather"
    assert mod["title"] == "气象态势"
    assert mod["owner"] == "A"
    assert mod["version"] == "0.1.0"
    assert mod["status"] == "ok"
    assert mod["capabilities"] == ["summary", "alerts", "health"]
    assert mod["health"] == {"demo_fixture_ready": True}


def test_catalog_endpoint(client):
    resp = client.get("/api/v1/platform/catalog")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["stations"]) == 4
    assert len(body["antennas"]) == 17
    assert len(body["satellites"]) == 9
    station_ids = {s["id"] for s in body["stations"]}
    assert station_ids == {"ST-KSH", "ST-HS", "ST-JMS", "ST-HN"}
    for antenna in body["antennas"]:
        assert antenna["station_id"] in station_ids
    ksh = next(s for s in body["stations"] if s["id"] == "ST-KSH")
    assert ksh["lat_deg"] == 39.47 and ksh["lon_deg"] == 75.99 and ksh["alt_m"] == 1289
    hn_ka = [a for a in body["antennas"] if a["station_id"] == "ST-HN" and a["band"] == "ka"]
    assert len(hn_ka) == 2
    assert all(isinstance(s["norad_id"], int) for s in body["satellites"])


def test_overview_endpoint_and_artifacts_written(client, demo_config):
    resp = client.get("/api/v1/platform/overview")
    assert resp.status_code == 200
    body = resp.json()
    assert body["as_of_utc"] == DEMO_AS_OF
    assert body["generated_at_utc"] == DEMO_AS_OF
    assert len(body["modules"]) == 1
    mod = body["modules"][0]
    assert mod["module_id"] == "weather"
    assert mod["module_title"] == "气象态势"
    assert mod["status"] == "ok"
    assert mod["error"] is None
    summary = mod["summary"]
    assert summary["status"] == "ok"
    assert summary["window"]["start_utc"] == DEMO_AS_OF
    assert summary["headline"]
    assert len(summary["kpis"]) <= 6
    # 告警：critical 在前，随后 warning、watch
    assert [a["severity"] for a in body["alerts"]] == [
        "critical",
        "critical",
        "critical",
        "warning",
        "watch",
        "watch",
    ]
    assert body["alert_counts"] == {"info": 0, "watch": 2, "warning": 1, "critical": 3}
    for alert in body["alerts"]:
        assert alert["deep_link"].startswith("/m/weather")
        assert ISO_Z.match(alert["valid_from_utc"]) and ISO_Z.match(alert["valid_to_utc"])
    # summary.json 与天气示例产物已写入
    summary_file = demo_config.artifacts_dir / "weather" / "summary.json"
    assert summary_file.is_file()
    saved = json.loads(summary_file.read_text(encoding="utf-8"))
    assert saved["module_id"] == "weather"
    assert saved["headline"] == summary["headline"]
    assert (demo_config.artifacts_dir / "weather" / "station_risk.json").is_file()
    # 第二次走缓存
    again = client.get("/api/v1/platform/overview").json()
    assert again == body


def test_alerts_endpoint_filters_and_validation(client):
    resp = client.get("/api/v1/platform/alerts")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"items", "total", "generated_at_utc", "as_of_utc", "counts"}
    assert body["total"] == 6
    assert [a["severity"] for a in body["items"]] == [
        "critical",
        "critical",
        "critical",
        "warning",
        "watch",
        "watch",
    ]
    assert body["counts"] == {"info": 0, "watch": 2, "warning": 1, "critical": 3}

    critical = client.get("/api/v1/platform/alerts", params={"severity": "critical"}).json()
    assert critical["total"] == 3
    assert critical["items"][0]["severity"] == "critical"
    # counts 是过滤前的全局计数
    assert critical["counts"] == {"info": 0, "watch": 2, "warning": 1, "critical": 3}

    by_module = client.get("/api/v1/platform/alerts", params={"module_id": "weather"}).json()
    assert by_module["total"] == 6
    unknown = client.get("/api/v1/platform/alerts", params={"module_id": "orbit"}).json()
    assert unknown["total"] == 0 and unknown["items"] == []
    assert unknown["counts"] == {"info": 0, "watch": 2, "warning": 1, "critical": 3}

    limited = client.get("/api/v1/platform/alerts", params={"limit": 1}).json()
    assert limited["total"] == 6 and len(limited["items"]) == 1
    assert limited["items"][0]["severity"] == "critical"
    offset = client.get("/api/v1/platform/alerts", params={"limit": 1, "offset": 3}).json()
    assert offset["items"][0]["severity"] == "warning"

    bad_sev = client.get("/api/v1/platform/alerts", params={"severity": "fatal"})
    body = assert_problem(bad_sev, 422, "VALIDATION_ERROR")
    assert body["field_errors"]
    assert_problem(client.get("/api/v1/platform/alerts", params={"limit": 501}), 422, "VALIDATION_ERROR")
    assert_problem(client.get("/api/v1/platform/alerts", params={"limit": 0}), 422, "VALIDATION_ERROR")
    assert_problem(client.get("/api/v1/platform/alerts", params={"offset": -1}), 422, "VALIDATION_ERROR")


def test_artifacts_endpoint_and_path_safety(client):
    # 摘要产物在聚合 overview 时由底座写入
    assert client.get("/api/v1/platform/overview").status_code == 200
    resp = client.get("/api/v1/platform/artifacts/weather/summary")
    assert resp.status_code == 200
    assert resp.json()["module_id"] == "weather"
    assert resp.json()["headline"]

    resp = client.get("/api/v1/platform/artifacts/weather/station_risk")
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "station_risk"
    assert body["module_id"] == "weather"
    assert ISO_Z.match(body["generated_at_utc"])
    assert body["data"]["items"]

    assert_problem(client.get("/api/v1/platform/artifacts/orbit/risk"), 404, "NOT_FOUND")
    assert_problem(client.get("/api/v1/platform/artifacts/weather/missing"), 404, "NOT_FOUND")
    assert_problem(client.get("/api/v1/platform/artifacts/weather/Bad-Name"), 400, "BAD_REQUEST")
    assert_problem(client.get("/api/v1/platform/artifacts/weather/summary2x"), 404, "NOT_FOUND")

    # 路径穿越尝试：必须被拒绝（400/404），不能读出目录外文件
    for path in [
        "/api/v1/platform/artifacts/weather/..%2Fsummary",
        "/api/v1/platform/artifacts/weather/%2e%2e",
        "/api/v1/platform/artifacts/weather/..%5Csummary",
    ]:
        r = client.get(path)
        assert r.status_code in (400, 404), (path, r.status_code, r.text)
        assert r.headers["content-type"].startswith("application/problem+json")


def test_weather_overview_endpoint_demo(client):
    resp = client.get("/api/v1/weather/overview")
    assert resp.status_code == 200
    body = resp.json()
    assert body["demo_mode"] is True and body["stale"] is False
    assert body["radar_available"] is False
    assert body["window"] == {"start_utc": DEMO_AS_OF, "end_utc": "2026-12-22T01:00:00Z"}
    assert len(body["stations"]) == 4
    assert len(body["kpis"]) <= 6
    hn = next(s for s in body["stations"] if s["station_id"] == "ST-HN")
    assert hn["name"] == "海南"
    assert hn["precip_rate_mm_h"] == 26.0 and hn["wind_gust_ms"] == 18.6
    assert hn["severity"] == "critical"
    assert hn["antennas"] == {"ka": 2, "s": 2, "total": 4}
    ksh = next(s for s in body["stations"] if s["station_id"] == "ST-KSH")
    assert ksh["antennas"]["s"] == 3
    assert ksh["observed_at_utc"] == DEMO_AS_OF
    assert body["map"]["map_id"] == "weather.station_status"
    assert len(body["map"]["markers"]) == 4
    assert body["alert_count"] == 6
    assert body["sources"][0]["name"] == "示例数据"
    assert "示例数据" in (body["notes"] or "")


def test_weather_refresh_endpoint_demo(client):
    resp = client.post("/api/v1/weather/refresh")
    assert resp.status_code == 200
    body = resp.json()
    assert body["demo_mode"] is True
    assert len(body["stations"]) == 4


def test_weather_series_endpoint(client):
    for metric, unit, count in (("rain_rate", "mm/h", 72), ("wind_gust", "m/s", 72), ("rain_fade", "dB", 72)):
        resp = client.get("/api/v1/weather/series", params={"station_id": "ST-HN", "metric": metric})
        assert resp.status_code == 200, metric
        body = resp.json()
        assert body["y_axis"]["unit"] == unit
        points = body["series"][0]["points"]
        assert len(points) == count
        times = [p["time_utc"] for p in points]
        assert all(ISO_Z.match(t) for t in times)
        assert times == sorted(times) and len(set(times)) == len(times)
        assert "示例数据" in body["subtitle"]
        assert body["thresholds"]
    fade = client.get("/api/v1/weather/series", params={"station_id": "ST-HN", "metric": "rain_fade"}).json()
    assert fade["thresholds"] == [{"value": 6.0, "label": "Ka 余量耗尽", "severity": "critical"}]
    assert fade["annotations"][0]["label"] == "峰值 31.5 dB"
    default = client.get("/api/v1/weather/series").json()
    assert "喀什" in default["subtitle"]

    assert_problem(client.get("/api/v1/weather/series", params={"station_id": "ST-NOPE"}), 404, "NOT_FOUND")
    assert_problem(client.get("/api/v1/weather/series", params={"metric": "bogus"}), 422, "VALIDATION_ERROR")


def test_weather_radar_frames_demo_unavailable(client):
    resp = client.get("/api/v1/weather/radar/frames")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is False and body["demo_mode"] is True and body["frames"] == []
    assert_problem(client.get("/api/v1/weather/radar/tiles/1/4/13/6"), 404, "NOT_FOUND")
    assert_problem(client.get("/api/v1/weather/radar/basemap/4/13/6"), 404, "NOT_FOUND")


def test_platform_logs_and_endpoints(client):
    assert client.get("/api/v1/platform/overview").status_code == 200
    logs = client.get("/api/v1/platform/logs", params={"limit": 50})
    assert logs.status_code == 200
    body = logs.json()
    assert set(body.keys()) == {"items", "total", "generated_at_utc", "as_of_utc"}
    assert body["total"] == len(body["items"]) and 1 <= body["total"] <= 50
    assert any(e["logger"].startswith("soads.") for e in body["items"])
    times = [e["time_utc"] for e in body["items"]]
    assert all(ISO_Z.match(t) for t in times)
    assert times == sorted(times)
    warnings = client.get("/api/v1/platform/logs", params={"level": "WARNING", "limit": 10}).json()
    assert all(e["level"] in {"WARNING", "ERROR", "CRITICAL"} for e in warnings["items"])
    assert_problem(client.get("/api/v1/platform/logs", params={"level": "NOPE"}), 422, "VALIDATION_ERROR")

    eps = client.get("/api/v1/platform/endpoints")
    assert eps.status_code == 200
    body = eps.json()
    assert body["total"] == len(body["items"]) and body["total"] >= 8
    paths = {(e["method"], e["path"]) for e in body["items"]}
    assert ("GET", "/api/v1/weather/overview") in paths
    assert ("GET", "/api/v1/platform/logs") in paths
    assert all(e["method"] in {"GET", "POST", "PUT", "PATCH", "DELETE"} for e in body["items"])


def test_assistant_endpoints_rules_only(client):
    caps = client.get("/api/v1/platform/assistant/capabilities")
    assert caps.status_code == 200
    body = caps.json()
    assert body["brief_available"] is True
    assert body["llm_configured"] is False
    assert body["suggested_prompts"]
    assert body["limitations"]

    brief = client.post("/api/v1/platform/assistant/brief")
    assert brief.status_code == 200
    b = brief.json()
    assert b["mode"] == "rules"
    assert b["markdown"].startswith("# 卫星运控态势简报（示例数据）")
    assert "气象态势" in b["markdown"]
    assert "数据截至 2026-12-21 01:00 UTC" in b["markdown"]
    assert "未使用大模型" in b["markdown"]
    assert b["generated_at_utc"] == DEMO_AS_OF
    assert b["as_of_utc"] == DEMO_AS_OF
    assert b["sources"] and b["sources"][0]["name"] == "示例数据"


def test_error_format_request_id_and_unhandled_exception(demo_config, tmp_path):
    app = create_app(demo_config, dist_dir=tmp_path / "no_dist")

    @app.get("/api/v1/boom")
    def boom():
        raise RuntimeError("secret internal detail")

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/api/v1/nope")
    assert_problem(resp, 404, "NOT_FOUND")
    assert resp.headers["x-request-id"] == resp.json()["trace_id"]

    echoed = client.get("/api/v1/nope", headers={"X-Request-ID": "my-trace-001"})
    assert echoed.headers["x-request-id"] == "my-trace-001"
    assert echoed.json()["trace_id"] == "my-trace-001"

    bad_header = client.get("/api/v1/nope", headers={"X-Request-ID": "bad header with spaces"})
    assert bad_header.headers["x-request-id"] != "bad header with spaces"
    assert re.match(r"^[A-Za-z0-9_-]{1,64}$", bad_header.headers["x-request-id"])

    boom_resp = client.get("/api/v1/boom")
    body = assert_problem(boom_resp, 500, "INTERNAL_ERROR")
    assert "secret internal detail" not in boom_resp.text
    assert "Traceback" not in boom_resp.text
    assert body["retryable"] is False

    # /api/docs 与 /api/openapi.json 可用
    assert client.get("/api/docs").status_code == 200
    spec = client.get("/api/openapi.json").json()
    assert "/api/v1/platform/overview" in spec["paths"]
    assert "GanttSpec" in spec["components"]["schemas"]
    assert "ArtifactEnvelope" in spec["components"]["schemas"]
    assert "ProblemDetails" in spec["components"]["schemas"]


def test_non_demo_mode_degrades_gracefully(tmp_path, monkeypatch):
    # 真实模式下上游全部不可用：应给出 502 且平台概览降级（不触网）
    from app.core import env_data
    from app.core.errors import AppError

    class _DownEnv:
        def weather_bundle(self, *args, **kwargs):
            raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "环境数据上游获取失败，请稍后重试", retryable=True)

        def rain_forecast(self, *args, **kwargs):
            raise AppError("UPSTREAM_ERROR", 502, "上游数据源不可用", "环境数据上游获取失败，请稍后重试", retryable=True)

    monkeypatch.setattr(env_data, "get_env_service", lambda config: _DownEnv())
    cfg = make_config(tmp_path, demo_mode=False, demo_as_of_utc=None)
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    client = TestClient(app)

    config = client.get("/api/v1/platform/config").json()
    assert config["demo_mode"] is False
    assert config["demo_as_of_utc"] is None

    resp = client.get("/api/v1/weather/overview")
    body = assert_problem(resp, 502, "UPSTREAM_ERROR")
    assert body["retryable"] is True
    assert "上游" in body["detail"]
    assert_problem(client.get("/api/v1/weather/series"), 502, "UPSTREAM_ERROR")

    overview = client.get("/api/v1/platform/overview").json()
    assert overview["modules"][0]["status"] == "unavailable"
    assert overview["modules"][0]["summary"]["status"] == "unavailable"
    assert overview["alerts"] == []
    assert overview["alert_counts"] == {"info": 0, "watch": 0, "warning": 0, "critical": 0}

    brief = client.post("/api/v1/platform/assistant/brief")
    assert brief.status_code == 200
    assert brief.json()["markdown"].startswith("# 卫星运控态势简报\n")
    assert "模块暂不可用" in brief.json()["markdown"]


def test_spa_fallback_with_built_frontend(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")

    cfg = make_config(tmp_path)
    app = create_app(cfg, dist_dir=dist)
    client = TestClient(app)

    index = client.get("/")
    assert index.status_code == 200
    assert "id=root" in index.text
    assert "no-cache" in index.headers.get("cache-control", "")

    deep = client.get("/m/schedule/compare")
    assert deep.status_code == 200
    assert "id=root" in deep.text

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert "immutable" in asset.headers.get("cache-control", "")

    favicon = client.get("/favicon.svg")
    assert favicon.status_code == 200

    api_404 = client.get("/api/v1/does-not-exist")
    assert_problem(api_404, 404, "NOT_FOUND")
    assert "id=root" not in api_404.text


def test_platform_service_snapshot_cache_ttl(tmp_path):
    calls = {"n": 0}

    def summary(ctx):
        calls["n"] += 1
        return SituationSummary(
            module_id="weather",
            module_title="天气",
            status="ok",
            generated_at_utc=ctx.now_utc,
            as_of_utc=ctx.now_utc,
            window=TimeWindow(start_utc=ctx.now_utc, end_utc=ctx.now_utc + timedelta(hours=1)),
            headline="缓存测试",
        )

    registry = ModuleRegistry()
    registry.modules["weather"] = Module(
        id="weather",
        title="天气",
        owner="T",
        version="0.1.0",
        router=APIRouter(),
        summary=summary,
        alerts=lambda ctx: [],
    )
    cfg = make_config(tmp_path, snapshot_ttl_s=60)
    store = ArtifactStore(cfg.artifacts_dir, registry.is_registered)
    service = PlatformService(cfg, registry, load_catalog(), store)

    first = service.overview()
    second = service.overview()
    assert calls["n"] == 1
    assert first == second
    service.snapshot(force=True)
    assert calls["n"] == 2


def test_openapi_export_matches_committed_file(tmp_path):
    import importlib.util

    root = Path(__file__).resolve().parents[2]
    spec_path = root / "scripts" / "export_openapi.py"
    module_spec = importlib.util.spec_from_file_location("export_openapi", spec_path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)

    out = tmp_path / "openapi.json"
    module.export(out)
    committed = root / "openapi.json"
    assert committed.is_file(), "缺少 openapi.json，请运行 python scripts/export_openapi.py"
    assert json.loads(out.read_text(encoding="utf-8")) == json.loads(
        committed.read_text(encoding="utf-8")
    ), "openapi.json 与后端契约漂移，请重新运行 python scripts/export_openapi.py"
