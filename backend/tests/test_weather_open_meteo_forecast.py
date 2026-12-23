"""天气模块自建 Open-Meteo 逐小时预报链路测试（不访问外网）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import respx

from app.modules.weather import open_meteo_forecast


@respx.mock
def test_fetch_hourly_forecasts_covers_72_hours():
    now = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)
    base = now.replace(minute=0, second=0, microsecond=0)
    times = [(base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(-1, 97)]
    count = len(times)
    payload = {
        "hourly": {
            "time": times,
            "precipitation": [0.0] * count,
            "wind_speed_10m": [1.0] * count,
            "wind_gusts_10m": [2.0] * count,
            "wind_direction_10m": [90.0] * count,
            "temperature_2m": [20.0] * count,
            "freezing_level_height": [4000.0] * count,
            "precipitation_probability": [10] * count,
        }
    }
    route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
        return_value=httpx.Response(200, json=payload)
    )

    forecasts, errors = open_meteo_forecast.fetch_hourly_forecasts(
        [{"id": "st-x", "lat": 20.06, "lon": 110.32, "name": "X"}],
        now=now,
        horizon_hours=72,
        timeout_s=5.0,
    )

    assert errors == [None]
    forecast = forecasts[0]
    assert forecast is not None
    points = forecast["points"]
    assert len(points) == 73
    assert points[0]["valid_at"] == "2026-12-23T10:00:00Z"
    assert points[-1]["valid_at"] == "2026-12-26T10:00:00Z"
    assert forecast["source"]["id"] == "open_meteo"
    assert forecast["step_minutes"] == 60
    assert route.called
    assert int(route.calls.last.request.url.params["forecast_days"]) >= 4
