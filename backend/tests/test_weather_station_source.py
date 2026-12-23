"""weather 站点来源与 Open-Meteo 固定源测试（不访问外网、不改模块 B）。"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.module import PlatformContext
from app.main import create_app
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
                        "ka": {"min_elevation_deg": 10.0},
                        "s": None,
                    },
                    {
                        "id": "ant-a-kas",
                        "station_id": "st-a",
                        "enabled": True,
                        "band_mode": "KAS",
                        "ka": {"min_elevation_deg": 10.0},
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

    assert [station.id for station in stations] == ["st-a"]
    station = stations[0]
    assert (len(station.ka_antenna_ids), len(station.s_antenna_ids), len(station.antenna_ids)) == (2, 1, 2)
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

    assert [station["station_id"] for station in body["stations"]] == ["st-a"]
    assert body["stations"][0]["name"] == "站A"
    assert body["stations"][0]["antennas"] == {"ka": 2, "s": 1, "total": 2}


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
