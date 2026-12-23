from __future__ import annotations

from typing import Protocol

from ..domain.models import ForecastSeries, GeoPoint, WeatherNow


class WeatherSource(Protocol):
    id: str
    capabilities: set[str]

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        ...

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int,
        step_minutes: int,
    ) -> ForecastSeries:
        ...
