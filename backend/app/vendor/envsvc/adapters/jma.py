"""JMA（日本气象厅）AMeDAS 实时观测适配器。

JMA 的公开 JSON 不需要 API Key：
- `amedas/const/amedastable.json`：站点表
- `amedas/data/latest_time.txt`：最新观测时刻
- `amedas/data/map/{YYYYMMDDHHMMSS}.json`：全部站点最新观测

这里只实现 current：AMeDAS 提供 10 分钟降水、风速、温度、湿度、气压；
不提供阵风、0°C 层和数值预报，因此 capabilities 不声明 forecast/gust。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

from ..domain.errors import UpstreamBadData
from ..domain.models import GeoPoint, SourceInfo, WeatherNow
from ..domain.types import now_utc, parse_utc
from .http import JsonHttpClient
from .util import safe_float

JST = timezone(timedelta(hours=9))


def _coord(value: Any) -> float | None:
    """JMA 的经纬度是 [度, 分]，转十进制度。"""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        deg = safe_float(value[0])
        minute = safe_float(value[1])
        if deg is None or minute is None:
            return None
        return deg + minute / 60.0
    return safe_float(value)


def _array_value(row: dict[str, Any], key: str) -> float | None:
    value = row.get(key)
    if isinstance(value, (list, tuple)):
        if not value:
            return None
        return safe_float(value[0])
    return safe_float(value)


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine，足够做最近站筛选。"""
    import math

    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class JmaAdapter:
    id = "jma"
    capabilities = {
        "current",
        "precip",
        "wind",
        "temperature",
        "humidity",
        "pressure",
    }

    def __init__(self, http: JsonHttpClient, *, base_url: str) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")
        self._stations: list[dict[str, Any]] | None = None

    async def _station_table(self) -> list[dict[str, Any]]:
        if self._stations is not None:
            return self._stations
        data = await self.http.get_json(
            f"{self.base_url}/amedas/const/amedastable.json"
        )
        if not isinstance(data, dict):
            raise UpstreamBadData("JMA 站点表不是对象", source=self.id)
        stations = []
        for station_id, row in data.items():
            if not isinstance(row, dict):
                continue
            lat = _coord(row.get("lat"))
            lon = _coord(row.get("lon"))
            if lat is None or lon is None:
                continue
            stations.append(
                {
                    "id": str(station_id),
                    "name": row.get("kjName") or row.get("enName") or str(station_id),
                    "lat": lat,
                    "lon": lon,
                }
            )
        if not stations:
            raise UpstreamBadData("JMA 站点表为空", source=self.id)
        self._stations = stations
        return stations

    async def _nearest_station(self, point: GeoPoint) -> dict[str, Any]:
        stations = await self._station_table()
        best = min(
            stations,
            key=lambda station: _distance_km(
                point.lat, point.lon, station["lat"], station["lon"]
            ),
        )
        distance = _distance_km(point.lat, point.lon, best["lat"], best["lon"])
        if distance > 500:
            raise UpstreamBadData(
                f"JMA AMeDAS 最近站距离 {distance:.0f} km，超出日本覆盖范围",
                source=self.id,
            )
        return best

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        started = time.perf_counter()
        station = await self._nearest_station(point)
        latest_text = await self.http.get_text(
            f"{self.base_url}/amedas/data/latest_time.txt"
        )
        try:
            latest = datetime.fromisoformat(latest_text.strip())
        except ValueError as exc:
            raise UpstreamBadData(
                f"JMA latest_time 格式异常：{latest_text[:80]}",
                source=self.id,
            ) from exc
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=JST)

        row: dict[str, Any] | None = None
        observed_at = latest
        # 最新地图偶尔缺站，向前退 10/20 分钟再试。
        for offset in (0, 10, 20):
            stamp = latest - timedelta(minutes=offset)
            key = stamp.astimezone(JST).strftime("%Y%m%d%H%M%S")
            data = await self.http.get_json(
                f"{self.base_url}/amedas/data/map/{key}.json"
            )
            if isinstance(data, dict):
                candidate = data.get(station["id"])
                if isinstance(candidate, dict):
                    row = candidate
                    observed_at = stamp
                    break
        if row is None:
            raise UpstreamBadData(
                f"JMA AMeDAS 最新地图缺少站点 {station['id']}",
                source=self.id,
            )

        precip_10m = _array_value(row, "precipitation10m")
        precip_1h = _array_value(row, "precipitation1h")
        # precipitation10m 是 10 分钟累计 mm；换算成 mm/h。
        precip_rate = (
            precip_10m * 6.0
            if precip_10m is not None
            else (precip_1h if precip_1h is not None else None)
        )
        latency = (time.perf_counter() - started) * 1000.0
        return WeatherNow(
            location=point,
            observed_at=observed_at.astimezone(timezone.utc),
            fetched_at=now,
            precip_rate_mm_h=precip_rate,
            precip_type=("rain" if precip_rate and precip_rate > 0 else None),
            wind_speed_ms=_array_value(row, "wind"),
            temperature_c=_array_value(row, "temp"),
            humidity_pct=_array_value(row, "humidity"),
            pressure_hpa=_array_value(row, "pressure"),
            source=SourceInfo(
                id=self.id,
                model_name=f"jma_amedas_{station['id']}",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def fetch_forecast(self, point: GeoPoint, *, minutes: int, step_minutes: int):
        raise UpstreamBadData(
            "JMA AMeDAS 适配器当前只提供实时观测，不提供数值预报",
            source=self.id,
        )
