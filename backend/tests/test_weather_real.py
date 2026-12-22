"""weather 真实模式测试：用 respx 模拟 ENV Gateway / RainViewer / Esri，不依赖外网与本地服务。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.main import create_app
from app.modules.weather import service as weather_service
from conftest import make_config

GATEWAY = "http://gateway.test:8101"
RAINVIEWER_META = "https://api.rainviewer.com/public/weather-maps.json"
PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-radar"
JPG_BYTES = b"\xff\xd8\xff\xe0fake-base"

STATIONS = [
    ("ST-KSH", 39.47, 75.99, "喀什", 0.0, 3.3, 0.0, 4.0),
    ("ST-HS", 30.8738, 121.8993, "海事", 0.8, 9.0, 1.0, 9.5),
    ("ST-JMS", 46.8, 130.32, "佳木斯", 3.0, 11.0, 5.0, 13.0),
    ("ST-HN", 20.06, 110.32, "海南", 12.5, 18.2, 14.0, 19.5),
]


def _forecast_hours() -> list[str]:
    # 固定 UTC 小时序列（与当前真实时间无关，overview 只取峰值）
    base = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    return [(base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ") for h in range(24)]


def _batch_handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content.decode("utf-8"))
    kind = body.get("kind")
    times = _forecast_hours()
    items = []
    for sid, _lat, _lon, name, rain, gust, fc_rain, fc_gust in STATIONS:
        if kind == "current":
            data = {
                "location": {"lat": _lat, "lon": _lon, "name": name},
                "observed_at": "2026-12-21T09:50:00Z",
                "fetched_at": "2026-12-21T09:51:00Z",
                "precip_rate_mm_h": rain,
                "precip_type": "rain" if rain > 0 else None,
                "wind_speed_ms": gust * 0.6,
                "wind_gust_ms": gust,
                "wind_dir_deg": 120.0,
                "temperature_c": 12.0,
                "freezing_level_m_asl": 4200.0,
                "source": {"id": "caiyun", "model_name": "caiyun_v2.6_radar", "status": "ok"},
                "field_sources": {"wind_gust_ms": "open_meteo"},
            }
        else:
            points = []
            for h, t in enumerate(times):
                peak = max(0.0, 1.0 - abs(h - 3) / 6.0)
                points.append(
                    {
                        "valid_at": t,
                        "precip_rate_mm_h": round(fc_rain * peak, 2),
                        "precip_probability_pct": 30.0,
                        "wind_speed_ms": round(fc_gust * 0.6, 2),
                        "wind_gust_ms": round(fc_gust * peak, 2),
                        "temperature_c": 12.0,
                        "freezing_level_m_asl": 4200.0,
                    }
                )
            data = {
                "location": {"lat": _lat, "lon": _lon, "name": name},
                "issued_at": "2026-12-21T09:00:00Z",
                "fetched_at": "2026-12-21T09:51:00Z",
                "step_minutes": 60,
                "points": points,
                "source": {"id": "open_meteo", "model_name": "best_match", "status": "ok"},
            }
        items.append({"id": sid, "location": {"lat": _lat, "lon": _lon, "name": name}, "kind": kind, "data": data, "error": None})
    return httpx.Response(
        200,
        json={"request_id": "req-test", "data": items, "meta": {"degraded": False, "stale": False, "warnings": []}},
    )


def _rain_forecast_handler(request: httpx.Request) -> httpx.Response:
    base = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    points = []
    for h in range(6):
        points.append(
            {
                "valid_at": (base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "lead_minutes": h * 60,
                "precip_rate_mm_h": 2.0,
                "rain_attenuation": {
                    "bands": [
                        {"frequency_ghz": 20.0, "attenuation_db": 1.1 * (h + 1)},
                        {"frequency_ghz": 30.0, "attenuation_db": 1.5 * (h + 1)},
                    ]
                },
            }
        )
    return httpx.Response(
        200,
        json={"request_id": "req-rf", "data": {"points": points, "source": {"id": "open_meteo"}}, "meta": {}},
    )


@pytest.fixture(autouse=True)
def _reset_weather_caches():
    weather_service.reset_caches()
    yield
    weather_service.reset_caches()


def _real_client(tmp_path):
    cfg = make_config(
        tmp_path,
        demo_mode=False,
        demo_as_of_utc=None,
        modules_enabled=["weather"],
        space_weather_service_url=GATEWAY,
    )
    app = create_app(cfg, dist_dir=tmp_path / "no_dist")
    return cfg, TestClient(app)


def test_real_mode_overview_series_and_platform_alerts(tmp_path):
    _cfg, client = _real_client(tmp_path)
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f"{GATEWAY}/api/v1/weather/batch").mock(side_effect=_batch_handler)
        mock.get(f"{GATEWAY}/api/v1/risk/rain-forecast").mock(side_effect=_rain_forecast_handler)

        resp = client.get("/api/v1/weather/overview")
        assert resp.status_code == 200
        body = resp.json()
        assert body["demo_mode"] is False and body["stale"] is False and body["degraded"] is False
        assert body["radar_available"] is True
        assert [s["station_id"] for s in body["stations"]] == ["ST-KSH", "ST-HS", "ST-JMS", "ST-HN"]
        hn = next(s for s in body["stations"] if s["station_id"] == "ST-HN")
        assert hn["precip_rate_mm_h"] == 12.5 and hn["wind_gust_ms"] == 18.2
        assert hn["source_name"] == "caiyun" and hn["gust_source_name"] == "open_meteo"
        assert hn["source_name"] == "caiyun" and hn["forecast_source_name"] == "open_meteo"
        assert hn["observed_at_utc"] == "2026-12-21T09:50:00Z"
        assert hn["severity"] == "warning"
        assert hn["forecast_max_rain_mm_h"] == 14.0 and hn["forecast_max_gust_ms"] == 19.5
        assert any("ENV Gateway 气象实况（caiyun）" == s["name"] for s in body["sources"])
        assert any("ENV Gateway 24h 预报（open_meteo）" == s["name"] for s in body["sources"])
        assert body["alert_count"] == 4

        series = client.get("/api/v1/weather/series", params={"station_id": "ST-HN", "metric": "rain_rate"}).json()
        assert len(series["series"][0]["points"]) == 24
        assert series["series"][0]["points"][3]["value"] == 14.0
        assert "ENV Gateway 24h 预报（open_meteo）" in series["subtitle"]
        assert series["annotations"][0]["label"].startswith("峰值 14.0")

        fade = client.get("/api/v1/weather/series", params={"station_id": "ST-HN", "metric": "rain_fade"}).json()
        assert [p["value"] for p in fade["series"][0]["points"]] == [1.5, 3.0, 4.5, 6.0, 7.5, 9.0]
        assert "ITU-R P.838/P.618" in fade["subtitle"]
        assert fade["annotations"][0]["label"] == "峰值 9.0 dB"

        # 平台概览：摘要与告警来自同一份快照
        overview = client.get("/api/v1/platform/overview").json()
        mod = overview["modules"][0]
        assert mod["module_id"] == "weather" and mod["summary"]["status"] == "ok"
        assert "海南站降雨达到警告阈值" in mod["summary"]["headline"]
        alert_ids = [a["id"] for a in overview["alerts"]]
        assert "weather:rain-rate:ST-HN" in alert_ids and "weather:wind-gust:ST-HN" in alert_ids
        # 持久化最近结果与产物
        assert (tmp_path / "var" / "weather" / "last_snapshot.json").is_file()
        assert (tmp_path / "var" / "artifacts" / "weather" / "station_risk.json").is_file()


def test_real_mode_falls_back_to_stale_snapshot_on_upstream_failure(tmp_path):
    _cfg, client = _real_client(tmp_path)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(f"{GATEWAY}/api/v1/weather/batch").mock(side_effect=_batch_handler)
        assert client.get("/api/v1/weather/overview").status_code == 200

    # 把落盘快照时间改旧（超过缓存 TTL），清内存缓存，然后让上游失败
    path = tmp_path / "var" / "weather" / "last_snapshot.json"
    snap = json.loads(path.read_text(encoding="utf-8"))
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    snap["generated_at_utc"] = old
    snap["as_of_utc"] = old
    path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    weather_service.reset_caches()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f"{GATEWAY}/api/v1/weather/batch").mock(return_value=httpx.Response(503))
        resp = client.get("/api/v1/weather/overview")
        assert resp.status_code == 200
        body = resp.json()
        assert body["stale"] is True
        assert "陈旧" in (body["notes"] or "")
        assert len(body["stations"]) == 4


def test_radar_proxy_frames_tiles_and_validation(tmp_path):
    _cfg, client = _real_client(tmp_path)
    frame_time = 1797843000
    with respx.mock(assert_all_called=False) as mock:
        mock.get(RAINVIEWER_META).mock(
            return_value=httpx.Response(
                200,
                json={
                    "version": "2.0",
                    "host": "https://tilecache.rainviewer.com",
                    "radar": {"past": [{"time": frame_time, "path": "/v2/radar/abc123"}], "nowcast": []},
                },
            )
        )
        mock.get("https://tilecache.rainviewer.com/v2/radar/abc123/256/4/13/6/4/1_1.png").mock(
            return_value=httpx.Response(200, content=PNG_BYTES, headers={"content-type": "image/png"})
        )
        mock.get("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/4/6/13").mock(
            return_value=httpx.Response(200, content=JPG_BYTES, headers={"content-type": "image/jpeg"})
        )

        frames = client.get("/api/v1/weather/radar/frames")
        assert frames.status_code == 200
        body = frames.json()
        assert body["available"] is True and body["demo_mode"] is False
        assert len(body["frames"]) == 1
        frame = body["frames"][0]
        assert frame["frame_id"] == str(frame_time)
        assert frame["tile_url_template"] == f"/api/v1/weather/radar/tiles/{frame_time}/{{z}}/{{x}}/{{y}}"
        assert body["basemap_url_template"] == "/api/v1/weather/radar/basemap/{z}/{x}/{y}"

        tile_url = frame["tile_url_template"].format(z=4, x=13, y=6)
        tile = client.get(tile_url)
        assert tile.status_code == 200
        assert tile.headers["content-type"] == "image/png"
        assert tile.content == PNG_BYTES
        # 第二次命中内存缓存
        assert client.get(tile_url).content == PNG_BYTES

        base = client.get("/api/v1/weather/radar/basemap/4/13/6")
        assert base.status_code == 200
        assert base.headers["content-type"] == "image/jpeg"
        assert base.content == JPG_BYTES

        bad_zoom = client.get(f"/api/v1/weather/radar/tiles/{frame_time}/99/0/0")
        assert bad_zoom.status_code == 400 and bad_zoom.json()["code"] == "BAD_REQUEST"
        bad_frame = client.get("/api/v1/weather/radar/tiles/123456/4/13/6")
        assert bad_frame.status_code == 404 and bad_frame.json()["code"] == "NOT_FOUND"


def test_radar_frames_degrades_when_meta_unavailable(tmp_path):
    _cfg, client = _real_client(tmp_path)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(RAINVIEWER_META).mock(return_value=httpx.Response(500))
        resp = client.get("/api/v1/weather/radar/frames")
        assert resp.status_code == 200
        body = resp.json()
        assert body["available"] is False and body["frames"] == []
        assert body["note"]
