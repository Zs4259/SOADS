from __future__ import annotations

import uuid
from typing import Any

from .models import (
    AntennaOut,
    KaConfig,
    PersistedData,
    RatePoint,
    SConfig,
    StationOut,
    utc_now,
)

_STATION_SPECS: list[dict[str, Any]] = [
    {
        "id": "st-ksh",
        "code": "KSH",
        "name": "喀什",
        "lat_deg": 39.47,
        "lon_deg": 75.99,
        "altitude_m": 1289.0,
        "tags": ["西部"],
        "notes": "仿真站址：喀什（城市级近似，可按需要调整）。",
    },
    {
        "id": "st-hs",
        "code": "HS",
        "name": "海事",
        "lat_deg": 30.8738,
        "lon_deg": 121.8993,
        "altitude_m": 4.0,
        "tags": ["华东", "临港"],
        "notes": "临港仿真站址：按上海海事大学临港校区附近坐标，不要求真实精确站址。",
    },
    {
        "id": "st-jms",
        "code": "JMS",
        "name": "佳木斯",
        "lat_deg": 46.80,
        "lon_deg": 130.32,
        "altitude_m": 80.0,
        "tags": ["东北"],
        "notes": "仿真站址：佳木斯（城市级近似，可按需要调整）。",
    },
    {
        "id": "st-hn",
        "code": "HN",
        "name": "海南",
        "lat_deg": 20.06,
        "lon_deg": 110.32,
        "altitude_m": 20.0,
        "tags": ["华南", "海南"],
        "notes": "仿真站址：暂按海口附近，可按需要在文昌、三亚等位置调整。",
    },
]


def make_default_antennas(station: StationOut, timestamp: str | None = None) -> list[AntennaOut]:
    created = timestamp or utc_now()
    key = station.id.removeprefix("st-")
    station_code = station.code

    def antenna(
        suffix: str,
        band_mode: str,
        name: str,
        ka: KaConfig | None,
        s: SConfig | None,
    ) -> AntennaOut:
        return AntennaOut(
            id=f"ant-{key}-{suffix.lower()}",
            station_id=station.id,
            code=f"{station_code}-{suffix}",
            name=name,
            enabled=True,
            band_mode=band_mode,
            ka=ka,
            s=s,
            prep_time_s=120.0,
            settle_time_s=5.0,
            azimuth_min_deg=0.0,
            azimuth_max_deg=360.0,
            max_elevation_deg=90.0,
            gust_stow_ms=17.2,
            gust_restore_ms=14.0,
            stow_lead_s=60.0,
            restore_delay_s=300.0,
            safe_wind_window_s=300.0,
            allowed_satellite_ids=[],
            unavailable_intervals=[],
            created_at=created,
            updated_at=created,
        )

    ka = KaConfig(
        min_elevation_deg=10.0,
        max_data_rate_mbps=100.0,
        frequency_ghz=20.0,
        polarization="H",
        clear_sky_margin_db=8.0,
        min_remaining_margin_db=0.0,
        rate_profile=[
            RatePoint(margin_db=5.0, rate_mbps=100.0),
            RatePoint(margin_db=2.0, rate_mbps=70.0),
            RatePoint(margin_db=0.0, rate_mbps=40.0),
        ],
    )
    s = SConfig(
        min_elevation_deg=5.0,
        max_data_rate_mbps=0.0,
    )

    return [
        antenna(
            suffix="KA1",
            band_mode="KA",
            name="Ka 数传天线 1",
            ka=ka.model_copy(deep=True),
            s=None,
        ),
        antenna(
            suffix="S1",
            band_mode="S",
            name="S 测控天线 1",
            ka=None,
            s=s.model_copy(deep=True),
        ),
        antenna(
            suffix="KAS1",
            band_mode="KAS",
            name="Ka+S 复合天线 1",
            ka=ka.model_copy(deep=True),
            s=s.model_copy(deep=True),
        ),
    ]


def new_station_id() -> str:
    return f"st-{uuid.uuid4().hex[:8]}"


def new_antenna_id() -> str:
    return f"ant-{uuid.uuid4().hex[:10]}"


def build_seed_data() -> PersistedData:
    timestamp = utc_now()
    stations: list[StationOut] = []
    antennas: list[AntennaOut] = []
    for spec in _STATION_SPECS:
        station = StationOut(
            id=spec["id"],
            code=spec["code"],
            name=spec["name"],
            lat_deg=spec["lat_deg"],
            lon_deg=spec["lon_deg"],
            altitude_m=spec["altitude_m"],
            enabled=True,
            timezone="Asia/Shanghai",
            tags=spec["tags"],
            notes=spec["notes"],
            horizon_mask=[],
            outage_intervals=[],
            created_at=timestamp,
            updated_at=timestamp,
        )
        stations.append(station)
        antennas.extend(make_default_antennas(station, timestamp))
    return PersistedData(
        version=1,
        stations=stations,
        antennas=antennas,
        updated_at=timestamp,
    )
