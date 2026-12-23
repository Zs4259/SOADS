from __future__ import annotations

from typing import Protocol

from ..domain.models import SpaceWeatherNow


class SpaceWeatherSource(Protocol):
    id: str
    capabilities: set[str]

    async def fetch_current(self) -> SpaceWeatherNow:
        ...
