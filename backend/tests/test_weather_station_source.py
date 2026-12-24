"""weather 站点来源与 Open-Meteo 固定源测试（不访问外网、不改模块 B）。"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.module import PlatformContext
from app.main import create_app
from app.modules.weather import rain_fade
from app.modules.weather import service as weather_service
from app.modules.weather import station_source
from conftest import make_config


def _write_module_b_resources(cfg) -> None:
    path = cfg.data_dir / "schedule" / "resources.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "stations": [
                    {
                        "id": "st-a",
                        "code": "A",
                        "name": "站A",
                        "lat_deg": 39.47,
                        "lon_deg": 75.99,
                        "altitude_m": 1289.0,
                        "enabled": True,
                    },
                    {
                        "id": "st-off",
                        "code": "OFF",
                        "name": "停用站",
                        "lat_deg": 30.0,
                        "lon_deg": 120.0,
                        "altitude_m": 4.0,
                        "enabled": False,
                    },
                ],
                "antennas": [
                    {
                        "id": "ant-a-ka",
                        "station_id": "st-a",
                        "enabled": True,
                        "band_mode": "KA",
                        "ka": {
                            "min_elevation_deg": 10.0,
                            "frequency_ghz": 20.0,
                            "polarization": "H",
                            "clear_sky_margin_db": 8.0,
                            "min_remaining_margin_db": 0.0,
                            "max_data_rate_mbps": 100.0,
                            "rate_profile": [
                                {"margin_db": 5.0, "rate_mbps": 100.0},
                                {"margin_db": 2.0, "rate_mbps": 70.0},
                                {"margin_db": 0.0, "rate_mbps": 40.0},
                            ],
                        },
                        "s": None,
                    },
                    {
                        "id": "ant-a-kas",
                        "station_id": "st-a",
                        "enabled": True,
                        "band_mode": "KAS",
                        "ka": {
                            "min_elevation_deg": 10.0,
                            "frequency_ghz": 20.0,
                            "polarization": "H",
                            "clear_sky_margin_db": 8.0,
                            "min_remaining_margin_db": 0.0,
                            "max_data_rate_mbps": 100.0,
                            "rate_profile": [
                                {"margin_db": 5.0, "rate_mbps": 100.0},
                                {"margin_db": 2.0, "rate_mbps": 70.0},
                                {"margin_db": 0.0, "rate_mbps": 40.0},
                            ],
                        },
                        "s": {"min_elevation_deg": 5.0},
                    },
                    {
                        "id": "ant-a-off",
                        "station_id": "st-a",
                        "enabled": False,
                        "band_mode": "KA",
                        "ka": {"min_elevation_deg": 10.0},
                        "s": None,
                    },
                    {
                        "id": "ant-a-s",
                        "station_id": "st-a",
                        "enabled": True,
                        "band_mode": "S",
                        "ka": None,
                        "s": {"min_elevation_deg": 5.0},
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_station_source_prefers_module_b_runtime_data(tmp_path):
    cfg = make_config(tmp_path)
    _write_module_b_resources(cfg)
    ctx = PlatformContext(
        now_utc=datetime(2026, 12, 21, 1, tzinfo=timezone.utc),
        demo_mode=False,
        config=cfg,
    )

    stations = station_source.list_stations(ctx)

    assert [station.id for station in stations] == ["st-a", "st-off"]
    station = stations[0]
    assert (len(station.ka_antenna_ids), len(station.s_antenna_ids), len(station.antenna_ids)) == (2, 2, 3)
    assert len(station.antennas) == 4
    assert stations[1].enabled is False
    assert station_source.get_station(ctx, "ST-A").id == "st-a"
    assert station_source.get_station(ctx, "st-nope") is None


def test_weather_overview_uses_module_b_station_data(tmp_path):
    cfg = make_config(tmp_path)
    _write_module_b_resources(cfg)
    weather_service.reset_caches()
    try:
        app = create_app(cfg, dist_dir=tmp_path / "no_dist")
        body = TestClient(app).get("/api/v1/weather/overview").json()
    finally:
        weather_service.reset_caches()

    assert [station["station_id"] for station in body["stations"]] == ["st-a", "st-off"]
    assert body["stations"][0]["name"] == "站A"
    assert body["stations"][0]["antennas"] == {"ka": 3, "s": 2, "total": 4}
    assert body["stations"][0]["antennas_total"] == 4
    assert body["stations"][0]["antennas_enabled"] == 3
    assert body["stations"][1]["station_enabled"] is False


def test_open_meteo_bundle_pins_current_and_forecast_sources():
    calls: list[tuple] = []

    class FakeWeather:
        async def get_current(self, point, *, sources=None, fill_missing=True):
            calls.append(("current", point.name, tuple(sources or ()), fill_missing))
            return SimpleNamespace(
                model_dump=lambda mode="json": {
                    "source": {"id": "open_meteo"},
                    "wind_gust_ms": 1.0,
                }
            ), None

        async def get_forecast(self, point, *, minutes, step_minutes, sources=None):
            calls.append(("forecast", point.name, tuple(sources or ()), minutes, step_minutes))
            return SimpleNamespace(
                model_dump=lambda mode="json": {"source": {"id": "open_meteo"}, "points": []}
            ), None

    class FakeEnv:
        _weather = FakeWeather()

        def _gather(self, coros, timeout):
            async def run():
                return await asyncio.gather(*coros)

            return asyncio.run(run())

    bundle = weather_service._open_meteo_bundle(
        FakeEnv(),
        [{"id": "st-a", "lat": 39.47, "lon": 75.99, "name": "A"}],
        minutes=60,
        step_minutes=60,
        current_sources=["open_meteo"],
        forecast_sources=["open_meteo"],
    )

    current = [call for call in calls if call[0] == "current"]
    forecast = [call for call in calls if call[0] == "forecast"]
    assert current and all(call[2] == ("open_meteo",) and call[3] is False for call in current)
    assert forecast and all(call[2] == ("open_meteo",) for call in forecast)
    assert bundle["current"][0]["source"]["id"] == "open_meteo"
    assert bundle["forecast"][0]["source"]["id"] == "open_meteo"


def test_rain_fade_uses_module_b_antenna_config(tmp_path):
    cfg = make_config(tmp_path)
    _write_module_b_resources(cfg)
    ctx = PlatformContext(
        now_utc=datetime(2026, 12, 21, 1, tzinfo=timezone.utc),
        demo_mode=False,
        config=cfg,
    )
    station = station_source.list_stations(ctx)[0]
    result = rain_fade.analyze_station_rain_fade(
        station,
        [
            {
                "valid_at": "2026-12-21T02:00:00Z",
                "precip_rate_mm_h": 4.0,
                "freezing_level_m_asl": 4200.0,
            }
        ],
        elevation_deg=30.0,
        default_frequency_ghz=30.0,
        default_polarization="circular",
        default_clear_sky_margin_db=6.0,
    )
    assert result is not None
    assert result.link.antenna_id == "ant-a-ka"
    assert result.link.frequency_ghz == 20.0
    assert result.link.polarization == "horizontal"
    assert result.link.clear_sky_margin_db == 8.0
    assert [(value, severity) for value, _label, severity in rain_fade.rain_fade_thresholds(result.link)] == [
        (3.0, "watch"),
        (6.0, "warning"),
        (8.0, "critical"),
    ]
    assert rain_fade.fade_severity(result.link, 3.5) == "watch"
    assert rain_fade.fade_severity(result.link, 6.5) == "warning"
    assert rain_fade.fade_severity(result.link, 9.0) == "critical"


def test_rain_fade_series_accepts_selected_antenna_and_elevation(tmp_path):
    cfg = make_config(tmp_path)
    _write_module_b_resources(cfg)
    weather_service.reset_caches()
    try:
        app = create_app(cfg, dist_dir=tmp_path / "no_dist")
        client = TestClient(app)
        resp = client.get(
            "/api/v1/weather/series",
            params={
                "station_id": "st-a",
                "metric": "rain_fade",
                "antenna_id": "ant-a-ka",
                "elevation_deg": 60,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["chart_id"] == "weather.rain_fade"
        assert len(body["series"][0]["points"]) == 72
        assert "ant-a-ka" in body["subtitle"]
        assert "20 GHz" in body["subtitle"]
        assert "水平极化（H）" in body["subtitle"]
        assert "仰角 60°" in body["subtitle"]

        bad_band = client.get(
            "/api/v1/weather/series",
            params={"station_id": "st-a", "metric": "rain_fade", "antenna_id": "ant-a-s"},
        )
        assert bad_band.status_code == 400 and bad_band.json()["code"] == "BAD_REQUEST"
        missing = client.get(
            "/api/v1/weather/series",
            params={"station_id": "st-a", "metric": "rain_fade", "antenna_id": "ant-nope"},
        )
        assert missing.status_code == 404 and missing.json()["code"] == "NOT_FOUND"
        bad_elevation = client.get(
            "/api/v1/weather/series",
            params={"station_id": "st-a", "metric": "rain_fade", "elevation_deg": 91},
        )
        assert bad_elevation.status_code == 422
    finally:
        weather_service.reset_caches()


def test_rain_attenuation_respects_antenna_polarization():
    horizontal = rain_fade.attenuation_db(
        rain_rate_mm_h=10.0,
        frequency_ghz=20.0,
        elevation_deg=30.0,
        polarization="horizontal",
        station_altitude_m_asl=20.0,
        rain_height_m_asl=4200.0,
        latitude=30.0,
    )
    vertical = rain_fade.attenuation_db(
        rain_rate_mm_h=10.0,
        frequency_ghz=20.0,
        elevation_deg=30.0,
        polarization="vertical",
        station_altitude_m_asl=20.0,
        rain_height_m_asl=4200.0,
        latitude=30.0,
    )
    assert horizontal is not None and vertical is not None
    assert horizontal > 0 and vertical > 0 and horizontal != vertical
