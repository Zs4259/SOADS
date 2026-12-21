"""主数据契约：站点 / 天线 / 卫星静态编目（不含动态状态）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Station(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    lat_deg: float = Field(ge=-90, le=90)
    lon_deg: float = Field(ge=-180, le=180)
    alt_m: float | None = None
    region: str | None = None


class Antenna(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    station_id: str = Field(min_length=1)
    band: Literal["ka", "s", "x", "other"]
    role: str = Field(min_length=1)
    diameter_m: float | None = Field(default=None, gt=0)
    engineering_limits: dict[str, Any] | None = None


class Satellite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    norad_id: int = Field(ge=0)
    regime: str = "leo"


class Catalog(BaseModel):
    stations: list[Station]
    antennas: list[Antenna]
    satellites: list[Satellite]
