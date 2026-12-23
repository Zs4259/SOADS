"""彩云天气适配器：中国区雷达实况降水。"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from urllib.parse import quote

from ..domain.errors import SourceNotConfigured, UpstreamBadData
from ..domain.models import (
    ForecastSeries,
    GeoPoint,
    SourceInfo,
    WeatherNow,
)
from ..domain.types import now_utc
from .http import JsonHttpClient
from .util import safe_float


def _precip_type(skycon: str | None) -> str | None:
    text = (skycon or "").upper()
    if "THUNDER" in text:
        return "thunderstorm"
    if "SNOW" in text:
        return "snow"
    if "RAIN" in text or "STORM" in text:
        return "rain"
    return None


class CaiyunAdapter:
    id = "caiyun"
    # 分钟级 /minutely 实测 429（企业套餐能力），暂不声明 forecast
    capabilities = {
        "current",
        "precip",
        "wind",
        "temperature",
        "humidity",
        "pressure",
    }

    def __init__(self, http: JsonHttpClient, *, token: str) -> None:
        self.http = http
        self.token = token

    async def fetch_current(self, point: GeoPoint) -> WeatherNow:
        now = now_utc()
        token = quote(self.token, safe="")
        url = (
            f"https://api.caiyunapp.com/v2.6/{token}/"
            f"{point.lon:.6f},{point.lat:.6f}/realtime"
        )
        started = time.perf_counter()
        data = await self.http.get_json(
            url,
            params={"unit": "metric:v2", "alert": "true"},
        )
        latency = (time.perf_counter() - started) * 1000.0

        result = data.get("result") if isinstance(data, dict) else None
        realtime = result.get("realtime") if isinstance(result, dict) else None
        if not isinstance(realtime, dict) or realtime.get("status") != "ok":
            raise UpstreamBadData("彩云 realtime 返回异常", source=self.id)

        observed = now
        server_time = safe_float(data.get("server_time"))
        if server_time is not None:
            try:
                observed = datetime.fromtimestamp(server_time, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                observed = now

        precip_block = realtime.get("precipitation") or {}
        local = precip_block.get("local") if isinstance(precip_block, dict) else None
        precip_rate = None
        if isinstance(local, dict) and local.get("status") == "ok":
            # unit=metric:v2 时 intensity 为 mm/h
            precip_rate = safe_float(local.get("intensity"))

        wind = realtime.get("wind") or {}
        wind_kmh = safe_float(wind.get("speed")) if isinstance(wind, dict) else None
        humidity = safe_float(realtime.get("humidity"))
        pressure_pa = safe_float(realtime.get("pressure"))
        cloudrate = safe_float(realtime.get("cloudrate"))

        return WeatherNow(
            location=point,
            observed_at=observed,
            fetched_at=now,
            precip_rate_mm_h=precip_rate,
            precip_type=_precip_type(realtime.get("skycon")),
            wind_speed_ms=(wind_kmh / 3.6) if wind_kmh is not None else None,
            wind_dir_deg=(
                safe_float(wind.get("direction")) if isinstance(wind, dict) else None
            ),
            temperature_c=safe_float(realtime.get("temperature")),
            humidity_pct=(humidity * 100.0) if humidity is not None else None,
            pressure_hpa=(pressure_pa / 100.0) if pressure_pa is not None else None,
            freezing_level_m_asl=None,
            cloud_cover_pct=(cloudrate * 100.0) if cloudrate is not None else None,
            weather_code=None,
            source=SourceInfo(
                id=self.id,
                model_name="caiyun_v2.6_radar",
                status="ok",
                latency_ms=round(latency, 1),
                fetched_at=now,
            ),
        )

    async def fetch_forecast(
        self,
        point: GeoPoint,
        *,
        minutes: int = 360,
        step_minutes: int = 15,
    ) -> ForecastSeries:
        # 当前账号 /minutely 返回 429（企业套餐能力）；不要在这里消耗一次失败请求。
        raise SourceNotConfigured(
            "彩云分钟预报 /minutely 当前账号未开通（实测 429）；"
            "请使用和风 minutely 或 Open-Meteo 预报",
            source=self.id,
        )

    async def aclose(self) -> None:
        await self.http.aclose()
