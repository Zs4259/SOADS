"""NOAA/NWS api.weather.gov 适配器（美国区域，免 API Key）。

NWS 要求可识别的 User-Agent（建议带联系方式），不要求 Key。
- `/points/{lat},{lon}` 找网格和观测站
- `/stations/{id}/observations/latest` 取实况
- `/gridpoints/.../forecast/hourly` 取逐小时预报
- `quantitativePrecipitation` 是 6 小时 QPF；本适配器按区间平均成 mm/h，
  只能作为粗粒度降水率，不能当成分钟级雷达。

NWS 只覆盖美国；不适合中国/日本/欧洲点。
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from ..domain.errors import UpstreamBadData
from ..domain.models import ForecastPoint, ForecastSeries, GeoPoint, SourceInfo, WeatherNow
from ..domain.types import now_utc, parse_utc
from .http import JsonHttpClient
from .util import safe_float


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _value(obj: Any) -> float | None:
    """NWS 的 quantity 对象：{value, unitCode, qualityControl}。"""
    if not isinstance(obj, dict):
        return None
    if obj.get("qualityControl") == "Z":
        return None
    return safe_float(obj.get("value"))


def _unit(obj: Any) -> str:
    return str(obj.get("unitCode") or "") if isinstance(obj, dict) else ""


def _wind_ms(obj: Any) -> float | None:
    value = _value(obj)
    if value is None:
        return None
    unit = _unit(obj).lower()
    if "km_h" in unit or unit.endswith("km/h"):
        return value / 3.6
    if "mi_h" in unit or "mph" in unit:
        return value * 0.44704
    return value


def _temp_c(obj: Any) -> float | None:
    value = _value(obj)
    if value is None:
        return None
    unit = _unit(obj).lower()
    if "degf" in unit or unit.endswith("f"):
        return (value - 32.0) * 5.0 / 9.0
    return value


def _pressure_hpa(obj: Any) -> float | None:
    value = _value(obj)
    if value is None:
        return None
    unit = _unit(obj).lower()
    if "pa" in unit and "hpa" not in unit:
        return value / 100.0
    return value


def _precip_mm(obj: Any) -> float | None:
    value = _value(obj)
    if value is None:
        return None
    unit = _unit(obj).lower()
    if "in" in unit or "inch" in unit:
        return value * 25.4
    return value


def _speed_text_ms(text: Any) -> float | None:
    """解析 '10 mph' / '10 to 15 mph' / '15 km/h' 的第一个数值。"""
    if not text:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)", str(text))
    if not match:
        return None
    value = float(match.group(1))
    lowered = str(text).lower()
    if "mph" in lowered:
        return value * 0.44704
    if "km/h" in lowered or "kmh" in lowered:
        return value / 3.6
    return value


def _temp_value(value: Any, unit: Any) -> float | None:
    number = safe_float(value)
    if number is None:
        return None
    if str(unit or "").upper().startswith("F"):
        return (number - 32.0) * 5.0 / 9.0
    return number


def _duration_hours(value: str) -> float | None:
    """解析 ISO-8601 duration：PT6H / PT30M / P1D。"""
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", value or "")
    if not match:
        return None
    days = float(match.group(1) or 0)
    hours = float(match.group(2) or 0)
    minutes = float(match.group(3) or 0)
    total = days * 24 + hours + minutes / 60.0
    return total if total > 0 else None


def _precip_type(text: Any) -> str | None:
    value = str(text or "").lower()
    if "thunder" in value:
        return "thunderstorm"
    if "snow" in value or "sleet" in value:
        return "snow"
    if "rain" in value or "drizzle" in value or "shower" in value:
        return "rain"
    return None


class NwsAdapter:
    id = "nws"
    capabilities = {
        "current",
        "forecast",
        "precip",
        "gust",
        "wind",
        "temperature",
        "humidity",
        "pressure",
    }

    def __init__(self, http: JsonHttpClient, *, base_url: str) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")
        self._meta_cache: dict[tuple[float, float], dict[str, Any]] = {}

    async def _meta(self, point: GeoPoint) -> dict[str, Any]:
        key = (round(point.lat, 3), round(point.lon, 3))
        cached = self._meta_cache.get(key)
        if cached is not None:
            return cached
        data = await self.http.get_json(
            f"{self.base_url}/points/{point.lat:.4f},{point.lon:.4f}",
            headers={"Accept": "application/geo+json"},
        )
        props = data.get("properties") if isinstance(data, dict) else None
        if not isinstance(props, dict) or not props.get("forecastHourly"):
            raise UpstreamBadData("NWS points 响应缺少 forecastHourly", source=self.id)
        stations_url = props.get("observationStations")
        stations: list[dict[str, Any]] = []
        if stations_url:
            station_data = await self.http.get_json(
                str(stations_url),
                headers={"Accept": "application/geo+json"},
            )
            features = station_data.get("features") if isinstance(station_data, dict) else None
            for feature in features or []:
                if not isinstance(feature, dict):
                    continue
                geometry = feature.get("geometry") or {}
                coords = geometry.get("coordinates") or []
                if len(coords) < 2:
                    continue
                station_props = feature.get("properties") or {}
                stations.append(
                    {
                        "id": station_props.get("stationIdentifier"),
                        "name": station_props.get("name"),
                        "lon": safe_float(coords[0]),
                        "lat": safe_float(coords[1]),
                    }
                )
        stations = [
            item for item in stations
            if item.get("id") and item.get("lat") is not None and item.get("lon") is not None
        ]
        stations.sort(
            key=lambda item: _distance_km(
                point.lat, point.lon, float(item["lat"]), float(item["lon"])
            )
        )
        meta = {
            "forecast_hourly": props.get("forecastHourly"),
            "forecast_grid": props.get("forecastGridData"),
            "stations": stations[:4],
        }
        self._meta_cache[key] = meta
        return meta

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        started = time.perf_counter()
        meta = await self._meta(point)
        observed: dict[str, Any] | None = None
        station_id: str | None = None
        for station in meta.get("stations") or []:
            try:
                data = await self.http.get_json(
                    f"{self.base_url}/stations/{station['id']}/observations/latest",
                    headers={"Accept": "application/geo+json"},
                )
            except Exception:
                continue
            props = data.get("properties") if isinstance(data, dict) else None
            if not isinstance(props, dict):
                continue
            if any(
                props.get(key) and _value(props.get(key)) is not None
                for key in ("temperature", "windSpeed", "precipitationLastHour")
            ):
                observed = props
                station_id = str(station["id"])
                break
        if observed is None:
            raise UpstreamBadData("NWS 最近 4 个观测站均无有效实况", source=self.id)

        try:
            observed_at = parse_utc(observed.get("timestamp")) or now
        except ValueError:
            observed_at = now
        precip = _precip_mm(observed.get("precipitationLastHour"))
        latency = (time.perf_counter() - started) * 1000.0
        return WeatherNow(
            location=point,
            observed_at=observed_at,
            fetched_at=now,
            precip_rate_mm_h=precip,
            precip_type=_precip_type(observed.get("textDescription")),
            wind_speed_ms=_wind_ms(observed.get("windSpeed")),
            wind_gust_ms=_wind_ms(observed.get("windGust")),
            temperature_c=_temp_c(observed.get("temperature")),
            humidity_pct=_value(observed.get("relativeHumidity")),
            pressure_hpa=_pressure_hpa(observed.get("barometricPressure")),
            source=SourceInfo(
                id=self.id,
                model_name=f"nws_observation_{station_id}",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def _qpf_intervals(self, meta: dict[str, Any]) -> list[dict[str, Any]]:
        grid_url = meta.get("forecast_grid")
        if not grid_url:
            return []
        data = await self.http.get_json(
            str(grid_url),
            headers={"Accept": "application/geo+json"},
        )
        props = data.get("properties") if isinstance(data, dict) else None
        qpf = (props or {}).get("quantitativePrecipitation") or {}
        intervals: list[dict[str, Any]] = []
        for item in qpf.get("values") or []:
            if not isinstance(item, dict):
                continue
            valid = str(item.get("validTime") or "")
            if "/" not in valid:
                continue
            start_text, duration_text = valid.split("/", 1)
            start = parse_utc(start_text)
            hours = _duration_hours(duration_text)
            value = safe_float(item.get("value"))
            if start is None or hours is None or value is None:
                continue
            intervals.append(
                {
                    "start": start,
                    "end": start + timedelta(hours=hours),
                    "hours": hours,
                    "mm": value,
                }
            )
        return intervals

    @staticmethod
    def _rate_for(intervals: list[dict[str, Any]], at: datetime) -> float | None:
        for interval in intervals:
            if interval["start"] <= at < interval["end"]:
                return interval["mm"] / interval["hours"]
        return None

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 60,
    ) -> ForecastSeries:
        if step_minutes < 60:
            raise UpstreamBadData(
                "NWS 逐小时预报只支持 step_minutes >= 60",
                source=self.id,
            )
        now = now_utc()
        started = time.perf_counter()
        meta = await self._meta(point)
        forecast_url = meta.get("forecast_hourly")
        if not forecast_url:
            raise UpstreamBadData("NWS 未返回 forecastHourly", source=self.id)
        data = await self.http.get_json(
            str(forecast_url),
            headers={"Accept": "application/geo+json"},
        )
        props = data.get("properties") if isinstance(data, dict) else None
        periods = (props or {}).get("periods") or []
        qpf = await self._qpf_intervals(meta)
        end = now + timedelta(minutes=max(60, minutes))
        points: list[ForecastPoint] = []
        for index, period in enumerate(periods):
            if not isinstance(period, dict):
                continue
            try:
                valid_at = parse_utc(period.get("startTime"))
            except ValueError:
                continue
            if valid_at is None or valid_at < now - timedelta(minutes=1) or valid_at > end:
                continue
            if step_minutes > 60 and index % max(1, step_minutes // 60) != 0:
                continue
            probability = period.get("probabilityOfPrecipitation") or {}
            points.append(
                ForecastPoint(
                    valid_at=valid_at,
                    precip_rate_mm_h=self._rate_for(qpf, valid_at),
                    precip_probability_pct=safe_float(probability.get("value")),
                    wind_speed_ms=_speed_text_ms(period.get("windSpeed")),
                    wind_gust_ms=_speed_text_ms(period.get("windGust")),
                    temperature_c=_temp_value(
                        period.get("temperature"), period.get("temperatureUnit")
                    ),
                )
            )
        if not points:
            raise UpstreamBadData("NWS 预报窗口内没有可用时次", source=self.id)
        latency = (time.perf_counter() - started) * 1000.0
        try:
            issued_at = parse_utc((props or {}).get("updated")) or now
        except ValueError:
            issued_at = now
        return ForecastSeries(
            location=point,
            issued_at=issued_at,
            fetched_at=now,
            step_minutes=step_minutes,
            points=points,
            source=SourceInfo(
                id=self.id,
                model_name="nws_hourly_qpf",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )
